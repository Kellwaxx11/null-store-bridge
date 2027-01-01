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
import magnet as magnet_lib
from upstream import UpstreamError
from config import COVER_DIR
from core import LOG
from core import UPSTREAM
from core import store
from core import fetch
from core import topic_page
from core import SITES
from core import ID_OK

MAX_IMG_BYTES = 5 * 1024 * 1024
COVER_MAX_AGE = float(os.environ.get("COVER_MAX_AGE_DAYS", "30")) * 86400
NONE_RETRY = float(os.environ.get("NONE_RETRY_DAYS", "7")) * 86400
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
TORRENT_DIR = os.path.join(COVER_DIR, "torrents")
TORRENT_CACHE_SECONDS = float(os.environ.get("TORRENT_CACHE_DAYS", "30")) * 86400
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
        timeout = float(site.get("magnet_timeout") or os.environ.get("MAGNET_RESOLVE_TIMEOUT", "15"))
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


def get_cover(name, site, iid):
    base = cover_base(name, iid)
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

