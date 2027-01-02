"""Cover downloads, torrent cache and magnet link building."""

import glob
import hashlib
import html as html_lib
import os
import re
import threading
import time
from urllib.parse import quote
from urllib.parse import urljoin
from urllib.parse import urlparse
from bs4 import BeautifulSoup
from . import magnet as magnet_lib
from .upstream import UpstreamError
from .config import COVER_DIR, DATA_DIR
from .core import LOG
from .core import UPSTREAM
from .core import store
from .core import fetch
from .core import topic_page
from .core import SITES
from .core import ID_OK
from .official_names import ORBIS_BASE, SONY_API, SONY_REGIONS
from . import runtime_settings

MAX_IMG_BYTES = 5 * 1024 * 1024
COVER_MAX_AGE = runtime_settings.get_float("COVER_MAX_AGE_DAYS", 30) * 86400
NONE_RETRY = runtime_settings.get_float("NONE_RETRY_DAYS", 7) * 86400
EXT_BY_MIME = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}
IMG_HEADERS = {
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "Sec-Fetch-Dest": "image",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "cross-site",
}
TORRENT_DIR = os.path.join(DATA_DIR, "torrents")
TORRENT_CACHE_SECONDS = runtime_settings.get_float("TORRENT_CACHE_DAYS", 30) * 86400
MAGNET_MISS = {}
MAGNET_TTL = 3600
MAGNET_CACHE = {}
MAGNET_CACHE_LOCK = threading.Lock()
RESOLVE_LOCKS = {}
RESOLVE_LOCKS_GUARD = threading.Lock()


def torrent_path(name, iid):
    if name not in SITES or not ID_OK.fullmatch(iid):
        return None
    return os.path.join(TORRENT_DIR, f"{name}_{iid}.torrent")


def torrent_cached(name, iid):
    path = torrent_path(name, iid)
    if path and os.path.exists(path) and time.time() - os.path.getmtime(path) < TORRENT_CACHE_SECONDS:
        with open(path, "rb") as handle:
            return handle.read()
    return None


def torrent_store(name, iid, data):
    path = torrent_path(name, iid)
    if not path or not data.startswith(b"d"):
        return
    os.makedirs(TORRENT_DIR, exist_ok=True)
    with open(path + ".part", "wb") as handle:
        handle.write(data)
    os.replace(path + ".part", path)


def _bskip(b, i):
    c = b[i:i + 1]
    if c == b"i":
        return b.index(b"e", i) + 1
    if c in (b"l", b"d"):
        i += 1
        while b[i:i + 1] != b"e":
            i = _bskip(b, i)
        return i + 1
    colon = b.index(b":", i)
    return colon + 1 + int(b[i:colon])


def torrent_info_bytes(data):
    i = 1
    while data[i:i + 1] != b"e":
        colon = data.index(b":", i)
        n = int(data[i:colon])
        key = data[colon + 1:colon + 1 + n]
        i = colon + 1 + n
        end = _bskip(data, i)
        if key == b"info":
            return data[i:end]
        i = end
    return None


MAGNET_RE = re.compile(r"magnet:\?[^\s\"'<>]+", re.I)


def _magnet_value(value):
    href = html_lib.unescape((value or "").strip())
    if href[:8].lower() == "magnet:?":
        return "magnet:?" + href[8:]
    return ""


def topic_magnet(site, iid, refresh=False):
    """Read the guest-visible magnet link from a topic page."""
    cfg = site.get("topic") or {}
    if not cfg:
        return ""
    url = cfg["url"].format(base=site["base"], id=iid)
    raw = topic_page(site, url, refresh=refresh)
    soup = BeautifulSoup(raw, "html.parser")
    selectors = [cfg.get("magnet") or 'a[href^="magnet:"]', 'a[href^="magnet:"]']
    for selector in dict.fromkeys(selectors):
        try:
            node = soup.select_one(selector)
        except Exception:
            continue
        if node:
            href = _magnet_value(node.get("href"))
            if href:
                return href
    # Markup drift: any element mentioning magnet in its class, magnet in any
    # data attribute, and finally a plain regex over the unescaped source.
    for node in soup.find_all(True):
        classes = node.get("class") or []
        if not any("magnet" in str(cls).lower() for cls in classes):
            continue
        for attr in ("href", "data-magnet", "data-href", "data-url", "onclick"):
            href = _magnet_value(node.get(attr))
            if href:
                return href
    match = MAGNET_RE.search(html_lib.unescape(raw))
    if match:
        candidate = _magnet_value(match.group(0))
        try:
            magnet_lib.parse_magnet(candidate)
            return candidate
        except magnet_lib.MagnetError:
            pass
    LOG.info(
        "no magnet link found on topic page %s (page %d bytes, magnet-link class: %s)",
        urlparse(url).netloc, len(raw), "magnet-link" in raw,
    )
    return ""


def _cached_topic_magnet(name, site, iid, fetch_missing=True):
    key = (name, iid)
    now = time.time()
    with MAGNET_CACHE_LOCK:
        hit = MAGNET_CACHE.get(key)
        if hit and now - hit[0] < MAGNET_TTL:
            if hit[1] or not fetch_missing:
                return hit[1]
        if len(MAGNET_CACHE) > 1024:
            for old_key, (ts, _uri) in list(MAGNET_CACHE.items()):
                if now - ts >= MAGNET_TTL:
                    MAGNET_CACHE.pop(old_key, None)
    if not fetch_missing:
        return ""
    try:
        uri = topic_magnet(site, iid)
    except Exception as exc:
        LOG.warning("topic magnet fetch failed for %s/%s: %s", name, iid, exc)
        uri = ""
    if uri:  # never negative-cache: a transient upstream failure must not stick
        with MAGNET_CACHE_LOCK:
            MAGNET_CACHE[key] = (time.time(), uri)
    return uri


def remember_magnet(name, iid, uri):
    """Seed the topic-magnet cache from a page that was already parsed."""
    if uri and uri.startswith("magnet:"):
        with MAGNET_CACHE_LOCK:
            MAGNET_CACHE[(name, iid)] = (time.time(), uri)


def _resolve_key_lock(key):
    with RESOLVE_LOCKS_GUARD:
        lock = RESOLVE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            RESOLVE_LOCKS[key] = lock
        return lock


def resolve_torrent(name, site, iid):
    """Build a real .torrent from the topic's magnet link, cached on disk."""
    data = torrent_cached(name, iid)
    if data is not None:
        return data
    with _resolve_key_lock((name, iid)):
        data = torrent_cached(name, iid)
        if data is not None:
            return data
        uri = _cached_topic_magnet(name, site, iid)
        if not uri:
            raise RuntimeError("no magnet link found on topic page")
        timeout = float(site.get("magnet_timeout") or runtime_settings.get_float("MAGNET_RESOLVE_TIMEOUT", 15))
        data = magnet_lib.resolve_magnet(uri, timeout=timeout)
        if not data.startswith(b"d"):
            raise RuntimeError("magnet resolved to invalid torrent metadata")
        torrent_store(name, iid, data)
        return data


def cached_magnet(name, site, iid, fetch_missing=True):
    try:
        data = torrent_cached(name, iid)
        if data is None and (site.get("magnet_only") or (site.get("topic") or {}).get("magnet")):
            return _cached_topic_magnet(name, site, iid, fetch_missing=fetch_missing) or None
        if data is None:
            if not fetch_missing:
                return None
            now = time.time()
            if now - MAGNET_MISS.get((name, iid), 0) < 600:
                return None
            if len(MAGNET_MISS) > 512:
                expired = [k for k, ts in MAGNET_MISS.items() if now - ts >= 600]
                for k in expired:
                    MAGNET_MISS.pop(k, None)
            MAGNET_MISS[(name, iid)] = now
            url = site["download_url"].format(base=site["base"], id=iid)
            ref = (site.get("referer_url") or "").format(base=site["base"], id=iid) or None
            data = fetch(site, url, ref).content
            if not data.startswith(site.get("torrent_magic", "d").encode()):
                return None
            torrent_store(name, iid, data)
        info = torrent_info_bytes(data)
        if not info:
            return None
        indexed = get_index_entry(name, iid)
        title = indexed[0] if isinstance(indexed, list) and indexed else iid
        return "magnet:?xt=urn:btih:" + hashlib.sha1(info).hexdigest() + "&dn=" + quote(title)
    except Exception:
        return None


def get_index_entry(name, iid):
    return store.get_index_entry(name, iid)


def cover_base(name, iid):
    return os.path.join(COVER_DIR, f"{name}_{iid}")


def cover_file(base):
    for path in glob.glob(glob.escape(base) + ".*"):
        if path.endswith((".none", ".part", ".log")):
            continue
        return path
    return None


def _remove_files(paths):
    removed = 0
    for path in paths:
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


def clear_official_cover_cache():
    """Delete cached per-CUSA official icons and their none/retry marks,
    keeping the topic slots (website images stay on screen). Returns the
    number of files removed."""
    directory = _official_covers_dir()
    removed = 0
    if os.path.isdir(directory):
        for entry in sorted(os.listdir(directory)):
            removed += _remove_files([os.path.join(directory, entry)])
    return removed


def clear_cover_cache():
    """Delete every cached cover: per-topic slots (images and .none
    marks) for all configured sources plus the per-CUSA official icon
    cache. Returns (topic_files_removed, official_files_removed)."""
    topic_removed = 0
    for name in list(SITES):
        pattern = os.path.join(COVER_DIR, f"{name}_*")
        for path in sorted(glob.glob(pattern)):
            topic_removed += _remove_files([path])
    return topic_removed, clear_official_cover_cache()


def mime_of(r):
    return (r.headers.get("content-type") or "").split(";")[0].strip().lower()


def download_image(url, referer, site):
    last = None
    for ref in (referer, None):
        try:
            r = UPSTREAM.fetch(site, url, ref, IMG_HEADERS)
        except UpstreamError as exc:
            last = exc
            continue
        last = r
        if r.status_code == 200 and mime_of(r) in EXT_BY_MIME:
            return r
    if isinstance(last, Exception):
        raise RuntimeError(f"cover host unreachable: {urlparse(url).netloc}") from last
    return last


def download_cover(name, site, iid, base):
    cfg = site["cover"]
    topic_url = cfg["topic_url"].format(base=site["base"], id=iid)
    soup = BeautifulSoup(topic_page(site, topic_url), "html.parser")
    el = soup.select_one(cfg["selector"])
    img_url = None
    if el:
        for attr in cfg.get("attrs", ["title", "src"]):
            v = (el.get(attr) or "").strip()
            if v.startswith("//"):
                v = "https:" + v
            if v.startswith("http"):
                img_url = v
                break
    if not img_url:
        return None

    r = download_image(img_url, topic_url, site)
    ctype = mime_of(r)

    if r.status_code == 200 and ctype in ("text/html", "application/xhtml+xml"):
        page = BeautifulSoup(r.text, "html.parser")
        meta = page.select_one(
            'meta[property="og:image"], meta[name="twitter:image"], '
            'link[rel="image_src"]'
        )
        cand = ""
        if meta:
            cand = (meta.get("content") or meta.get("href") or "").strip()
        if cand:
            r = download_image(urljoin(img_url, cand), img_url, site)
            ctype = mime_of(r)

    ext = EXT_BY_MIME.get(ctype)
    host = urlparse(img_url).netloc
    if r.status_code != 200 or not ext:
        raise RuntimeError(
            f"cover fetch failed ({r.status_code}, {ctype}) from {host}"
        )
    if len(r.content) > MAX_IMG_BYTES:
        raise RuntimeError(f"cover too large from {host}")
    final = f"{base}.{ext}"
    with open(base + ".part", "wb") as f:
        f.write(r.content)
    os.replace(base + ".part", final)
    return final


def age(path):
    return time.time() - os.path.getmtime(path)


def postpone(path):
    t = time.time() - max(0.0, COVER_MAX_AGE - 86400)
    try:
        os.utime(path, (t, t))
    except OSError:
        pass


def official_covers_enabled():
    return runtime_settings.get_bool("OFFICIAL_COVERS", True)


def _official_covers_dir():
    return os.path.join(COVER_DIR, "official-covers")


def _official_cover_path(cusa):
    for path in sorted(glob.glob(glob.escape(os.path.join(_official_covers_dir(), str(cusa))) + ".*")):
        if not path.endswith((".none", ".part", ".retry")):
            return path
    return None


def _official_mark(cusa, kind):
    """kind is "none" (answered, no icon) or "retry" (all fetches failed)."""
    try:
        os.makedirs(_official_covers_dir(), exist_ok=True)
        open(os.path.join(_official_covers_dir(), f"{cusa}.{kind}"), "w").close()
    except OSError:
        pass


def _official_mark_recent(cusa, kind):
    path = os.path.join(_official_covers_dir(), f"{cusa}.{kind}")
    return os.path.exists(path) and age(path) < NONE_RETRY


def official_cover_state(name, iid):
    """("ready", path) | ("unknown", None) | ("none", None) for a topic:
    ready = official icon cached, unknown = not attempted (or retry due),
    none = no icon known / retry recent / no title ID."""
    if not official_covers_enabled():
        return "none", None
    meta = store.get_meta(name, iid) or {}
    cusas = [str(c) for c in (meta.get("cusa") or []) if re.match(r"^CUSA\d{5}$", str(c))]
    if not cusas:
        return "none", None
    for cusa in cusas:
        path = _official_cover_path(cusa)
        if path:
            return "ready", path
    if all(_official_mark_recent(c, "none") or _official_mark_recent(c, "retry")
           for c in cusas):
        return "none", None
    return "unknown", None


def same_cover_file(a, b):
    if not a or not b:
        return False
    try:
        return (a.rsplit(".", 1)[-1].lower() == b.rsplit(".", 1)[-1].lower()
                and os.path.getsize(a) == os.path.getsize(b))
    except OSError:
        return False


def _is_picture(data):
    return bool(data) and (
        (data[:4] == b"RIFF" and len(data) > 12 and data[8:12] == b"WEBP")
        or data[:4] == b"\x89PNG" or data[:2] == b"\xff\xd8"
    )


def _sniff_ext(data):
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] == b"\x89PNG":
        return "png"
    return "jpg"


def _orbis_icon_url(page, title_id):
    pattern = (re.escape(f"https://cdn.orbispatches.com/titles/{title_id}_")
               + r"[A-Za-z0-9/._:\-]*?/icon0\.webp")
    for m in re.finditer(pattern, page or ""):
        url = m.group(0)
        if len(url) < 300 and ".." not in url:
            return url
    return ""


def _sony_icon_url(text):
    start = (text or "").find('"images":[')
    if start < 0:
        return ""
    seg = text[start:start + 8192]
    closing = seg.find("]")
    if closing >= 0:
        seg = seg[:closing]
    fallback = ""
    for m in re.finditer(r'\{"type":(\d+)[^}]*?"url":"([^"]+)"', seg):
        url = m.group(2).replace("\\/", "/")
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        if urlparse(url).netloc not in (
                "vulcan.dl.playstation.net", "apollo2.dl.playstation.net",
                "image.api.playstation.net"):
            continue
        if int(m.group(1)) == 10:
            return url
        if int(m.group(1)) == 0 and not fallback:
            fallback = url
    return fallback


def _official_fetch_text(url):
    try:
        return UPSTREAM.fetch({}, url).text
    except Exception:
        return None


def _official_fetch_bytes(url, referer=None):
    try:
        data = UPSTREAM.fetch({}, url, referer).content or b""
    except Exception:
        return None
    if len(data) > MAX_IMG_BYTES or not _is_picture(data):
        return None
    return data


def _fetch_official_icon(cusa):
    """(status, ext, bytes): status is "ok", "none" (a source answered
    and named no icon) or "fail" (every fetch failed)."""
    answered = False
    page = _official_fetch_text(ORBIS_BASE + cusa)
    if page is not None:
        answered = True
        url = _orbis_icon_url(page, cusa)
        if url:
            data = _official_fetch_bytes(url, ORBIS_BASE)
            if data:
                return "ok", _sniff_ext(data), data
    for region in SONY_REGIONS:
        text = _official_fetch_text(f"{SONY_API}{region}/999/{cusa}_00")
        if text is None:
            continue
        answered = True
        url = _sony_icon_url(text)
        if url:
            data = _official_fetch_bytes(url, SONY_API)
            if data:
                return "ok", _sniff_ext(data), data
    return ("none" if answered else "fail"), None, None


def _store_official_cover(cusa, ext, data):
    os.makedirs(_official_covers_dir(), exist_ok=True)
    for path in glob.glob(glob.escape(os.path.join(_official_covers_dir(), cusa)) + ".*"):
        if not path.endswith((".none", ".part", ".retry")):
            try:
                os.remove(path)
            except OSError:
                pass
    final = os.path.join(_official_covers_dir(), f"{cusa}.{ext}")
    with open(final + ".part", "wb") as fh:
        fh.write(data)
    os.replace(final + ".part", final)
    for kind in ("none", "retry"):
        try:
            os.remove(os.path.join(_official_covers_dir(), f"{cusa}.{kind}"))
        except OSError:
            pass
    return final


def _materialize_official(src_path, base):
    """Copy a cached official icon into the topic's cover slot (the slot
    is what the /img/ route and the scheduler look at), replacing any
    website cover held there."""
    ext = src_path.rsplit(".", 1)[-1].lower()
    final = f"{base}.{ext}"
    existing = cover_file(base)
    if same_cover_file(existing, src_path) and existing == final:
        return final
    for path in glob.glob(glob.escape(base) + ".*"):
        if path.endswith((".none", ".part", ".log")) or path == final:
            continue
        try:
            os.remove(path)
        except OSError:
            pass
    if not same_cover_file(final, src_path):
        with open(src_path, "rb") as fh:
            data = fh.read()
        with open(base + ".part", "wb") as fh:
            fh.write(data)
        os.replace(base + ".part", final)
    try:
        os.remove(base + ".none")
    except OSError:
        pass
    return final


def _official_cover(name, iid, base):
    """Official cover (orbispatches icon, then Sony store icon) for the
    topic's title IDs, materialised into its slot; None when unavailable
    right now (the website cover chain then applies)."""
    if not official_covers_enabled():
        return None
    meta = store.get_meta(name, iid) or {}
    cusas = [str(c) for c in (meta.get("cusa") or []) if re.match(r"^CUSA\d{5}$", str(c))]
    if not cusas:
        return None
    for cusa in cusas:
        path = _official_cover_path(cusa)
        if path:
            return _materialize_official(path, base)
    for cusa in cusas:
        if _official_mark_recent(cusa, "none") or _official_mark_recent(cusa, "retry"):
            continue
        status, ext, data = _fetch_official_icon(cusa)
        if status == "ok":
            return _materialize_official(_store_official_cover(cusa, ext, data), base)
        _official_mark(cusa, "none" if status == "none" else "retry")
    return None


def materialize_official(name, iid):
    """If an official icon is already cached for this topic's title ID,
    copy it into the topic's cover slot and return the slot path.
    Returns None otherwise; never touches the network."""
    state, _path = official_cover_state(name, iid)
    if state != "ready":
        return None
    return _official_cover(name, iid, cover_base(name, iid))


def get_cover(name, site, iid):
    base = cover_base(name, iid)
    # Official covers first (orbispatches icon, then Sony store icon);
    # the website topic image below is the last resort.
    try:
        official = _official_cover(name, iid, base)
    except Exception as exc:
        LOG.warning("official cover for %s/%s failed: %s", name, iid, exc)
        official = None
    if official:
        return official
    none = base + ".none"
    if os.path.exists(none):
        if age(none) < NONE_RETRY:
            return None
        try:
            os.remove(none)
        except OSError:
            return None
    existing = cover_file(base)
    if existing and age(existing) < COVER_MAX_AGE:
        return existing
    try:
        path = download_cover(name, site, iid, base)
    except Exception:
        if existing:
            postpone(existing)
            return existing
        raise
    if path is None:
        if existing:
            postpone(existing)
            return existing
        open(none, "w").close()
        return None
    if existing and existing != path:
        try:
            os.remove(existing)
        except OSError:
            pass
    return path

