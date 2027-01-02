"""Official PS4 game names by title ID, as NULL_store-PS4 resolves them.

NULL_store-PS4 (official:: in ui/OfficialArt.h) reads a title's name from
orbispatches.com: the page https://orbispatches.com/<TITLEID> has a
<title> of "CUSA02010: Dying Light | ORBISPatches.com". When that site
does not name the title, it asks Sony's store API
(titlecontainer/<country>/<lang>/999/<TITLEID>_00, whose outer JSON
object carries the product "name"). The bridge mirrors that here so
cards it serves to the PS4 (and browsers) already carry the clean
official name instead of the release-title brackets. As a last resort
it also consults the andshrew/PlayStation-Titles list on GitHub
(PS4_Titles.tsv), cached on disk and refetched weekly.

Names are cached per title ID under DATA_DIR/official/<TITLEID>.txt
(an empty file means "asked, no Latin name known"; a later GitHub-list
hit can still supersede it). A name is only cached as missing when a
source actually answered; when every fetch fails, nothing is cached
and the next enrichment retries.
"""

import html as html_mod
import json
import os
import re
import threading
import time
import unicodedata

from .config import DATA_DIR
from .core import LOG, UPSTREAM
from . import runtime_settings
from .titles import deshout_words

ORBIS_BASE = "https://orbispatches.com/"
SONY_API = (
    "https://store.playstation.com/store/api/chihiro/00_09_000/"
    "titlecontainer/"
)
# A title ID belongs to one region; ask the European store first, then
# the others (NULL_store-PS4 tries its regions in a similar order).
SONY_REGIONS = ["GB/en", "US/en", "BR/pt", "HK/en", "JP/ja"]
# Last-resort name list, consulted only when orbispatches and the Sony
# store both have no Latin name: andshrew/PlayStation-Titles (MIT),
# PS4_Titles.tsv with columns titleId (CUSAxxxxx_00), conceptId,
# name, contentId, region, ...
GITHUB_TSV_URL = (
    "https://raw.githubusercontent.com/andshrew/"
    "PlayStation-Titles/main/PS4_Titles.tsv"
)
GITHUB_CACHE_NAME = "github-PS4_Titles.tsv"
OFFICIAL_DIR = os.path.join(DATA_DIR, "official")
CUSA_RE = re.compile(r"^CUSA\d{5}$")
LOCK = threading.Lock()

_TRADEMARKS = ("®", "™", "©")
_PLATFORM_TAILS = (
    " - PS4&PS5", " - PS4 & PS5", " PS4&PS5", " PS4 & PS5",
    " (PS4 & PS5)", " (PS4&PS5)", " - PS4", " (PS4)", " PS4",
)


def enabled():
    return runtime_settings.get_bool("OFFICIAL_NAMES", True)


def clean_name(name):
    """An official name as screens show it: no trade marks, no platform
    tails the store appends ("Romancing SaGa 2 ... - PS4&PS5")."""
    for mark in _TRADEMARKS:
        name = name.replace(mark, "")
    for tail in _PLATFORM_TAILS:
        if len(name) > len(tail) + 2 and name.endswith(tail):
            name = name[: -len(tail)]
            break
    return re.sub(r"\s+", " ", name).strip()


def latin_name(name):
    """True when every letter belongs to the Latin script (the store
    font has no other scripts; Cyrillic/CJK names are not used)."""
    if not name:
        return False
    for ch in name:
        if ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN"):
            return False
    return True


def _usable(name):
    name = clean_name(name or "")
    return deshout_words(name) if latin_name(name) else ""


def name_from_orbis_page(page, title_id):
    """The title's name on its orbispatches page:
    <title>CUSA02010: Dying Light | ORBISPatches.com</title>."""
    start = f"<title>{title_id}: "
    at = (page or "").find(start)
    if at < 0:
        return ""
    frm = at + len(start)
    end = page.find("</title>", frm)
    if end < 0 or end - frm > 300:
        return ""
    name = page[frm:end]
    site = name.rfind(" | ")
    if site >= 0:
        name = name[:site]
    return _usable(html_mod.unescape(name))


def name_from_sony_container(text):
    """The product's own "name": the outer JSON object's key, not the
    "name" of nested entries (content descriptors...)."""
    try:
        doc = json.loads(text or "")
    except (ValueError, TypeError):
        return ""
    if not isinstance(doc, dict):
        return ""
    value = doc.get("name")
    return _usable(value if isinstance(value, str) else "")


def _fetch_text(url):
    """Response text, or None when the fetch itself failed."""
    try:
        return UPSTREAM.fetch({}, url).text
    except Exception as exc:
        LOG.debug("official name fetch %s failed: %s", url, exc)
        return None


def cache_path(title_id):
    return os.path.join(OFFICIAL_DIR, f"{title_id}.txt")


def cached_name(title_id):
    """(known, name): known is True when this title ID was asked about
    before; name is "" when no Latin official name is known."""
    if not CUSA_RE.match(title_id or ""):
        return True, ""
    try:
        with open(cache_path(title_id), encoding="utf-8") as fh:
            return True, fh.read().strip()
    except OSError:
        return False, ""


def _store_name(title_id, name):
    with LOCK:
        try:
            os.makedirs(OFFICIAL_DIR, exist_ok=True)
            tmp = cache_path(title_id) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(name)
            os.replace(tmp, cache_path(title_id))
        except OSError as exc:
            LOG.debug("official name cache write for %s failed: %s", title_id, exc)


_KEEP_UPPER = {
    "NBA", "NHL", "MLB", "NFL", "FIFA", "UFC", "PES", "VR", "TV", "HD", "3D",
    "PS4", "PS5", "RPG", "FPS", "DLC", "GOTY",
    "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "XIII",
}


def _fix_shouting(name):
    """Title-case an ALL-CAPS fallback name ("THE PLAYROOM" -> "The
    Playroom"), keeping known acronyms upper-case ("NBA 2K14")."""
    if not name or name != name.upper():
        return name
    out = []
    for tok in name.split(" "):
        if not tok or tok in _KEEP_UPPER or tok[0].isdigit():
            out.append(tok)
        else:
            out.append(tok[:1].upper() + tok[1:].lower())
    return " ".join(out)


def parse_github_tsv(text):
    """{CUSAxxxxx: name} from andshrew's PS4_Titles.tsv content."""
    names = {}
    lines = (text or "").splitlines()
    id_col, name_col = 0, 2
    if lines:
        header = [c.strip().lower() for c in lines[0].split("\t")]
        if "titleid" in header and "name" in header:
            id_col, name_col = header.index("titleid"), header.index("name")
            lines = lines[1:]
    for line in lines:
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) <= max(id_col, name_col):
            continue
        m = re.match(r"^(CUSA\d{5})(?:_\d+)?$", parts[id_col].strip())
        if not m or m.group(1) in names:
            continue
        usable = _usable(parts[name_col].strip())
        if usable:
            names[m.group(1)] = _fix_shouting(usable)
    return names


def _github_ttl():
    return runtime_settings.get_float("OFFICIAL_GITHUB_TTL_DAYS", 7) * 86400


def _github_cache_path():
    return os.path.join(OFFICIAL_DIR, GITHUB_CACHE_NAME)


_GH_MEMO = {}


def _github_names(fetch_text=None, network=True):
    """Parsed GitHub TSV {cusa: name}, or None when unavailable.

    The raw TSV is cached on disk and refetched once it is older than
    OFFICIAL_GITHUB_TTL_DAYS (default 7); a failed refetch falls back
    to the stale file. With network=False only the disk copy is used.
    """
    path = _github_cache_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    if mtime is not None and _GH_MEMO.get("mtime") == mtime \
            and _GH_MEMO.get("names") is not None:
        return _GH_MEMO["names"]
    fresh = mtime is not None and time.time() - mtime <= _github_ttl()
    if mtime is not None and (fresh or not network):
        try:
            with open(path, encoding="utf-8") as fh:
                names = parse_github_tsv(fh.read())
        except OSError:
            names = None
        if names is not None:
            _GH_MEMO.update(mtime=mtime, names=names)
            return names
        if not network:
            return None
    if not network:
        return None
    text = (fetch_text or _fetch_text)(GITHUB_TSV_URL)
    if text:
        with LOCK:
            try:
                os.makedirs(OFFICIAL_DIR, exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    fh.write(text)
                os.replace(tmp, path)
            except OSError as exc:
                LOG.debug("github titles cache write failed: %s", exc)
        names = parse_github_tsv(text)
        try:
            _GH_MEMO.update(mtime=os.path.getmtime(path), names=names)
        except OSError:
            _GH_MEMO.update(mtime=None, names=names)
        return names
    if mtime is not None:  # refetch failed: keep using the stale copy
        try:
            with open(path, encoding="utf-8") as fh:
                names = parse_github_tsv(fh.read())
            _GH_MEMO.update(mtime=mtime, names=names)
            return names
        except OSError:
            pass
    return None


def _github_enabled():
    return runtime_settings.get_bool("OFFICIAL_GITHUB_NAMES", True)


def github_name_for(title_id, fetch_text=None):
    """Name from the GitHub list (network allowed), "" when absent."""
    if not _github_enabled():
        return ""
    names = _github_names(fetch_text=fetch_text)
    return (names or {}).get(title_id, "")


def github_cached_name(title_id):
    """Name from the on-disk GitHub copy only (no network)."""
    if not _github_enabled():
        return ""
    names = _github_names(network=False)
    return (names or {}).get(title_id, "")


def resolve_name(title_id, fetch_text=None):
    """Official name for a title ID, asking orbispatches.com first and
    then Sony's store API. "" when unknown (or when nothing answered,
    in which case an earlier cached answer is still honoured)."""
    if not enabled() or not CUSA_RE.match(title_id or ""):
        return ""
    known, name = cached_name(title_id)
    if known and name:
        return name
    if known:
        # Asked before with no name: the GitHub list may still have it.
        found = github_cached_name(title_id)
        if found:
            _store_name(title_id, found)
        return found
    fetch_text = fetch_text or _fetch_text
    answered = False
    page = fetch_text(ORBIS_BASE + title_id)
    if page is not None:
        answered = True
        name = name_from_orbis_page(page, title_id)
        if name:
            _store_name(title_id, name)
            return name
    for region in SONY_REGIONS:
        text = fetch_text(f"{SONY_API}{region}/999/{title_id}_00")
        if text is None:
            continue
        answered = True
        name = name_from_sony_container(text)
        if name:
            _store_name(title_id, name)
            return name
    # Fallback: the GitHub title list (andshrew/PlayStation-Titles).
    found = github_name_for(title_id, fetch_text=fetch_text)
    if found:
        _store_name(title_id, found)
        return found
    if answered:
        _store_name(title_id, "")
    return ""


def resolve_for(cusas, fetch_text=None):
    """First official name among a topic's title IDs (cached answers
    included, so backfill after a sibling resolved is network-free)."""
    for title_id in cusas or []:
        name = resolve_name(str(title_id), fetch_text=fetch_text)
        if name:
            return name
    return ""


def cached_for(cusas):
    """First already-known official name among title IDs, no network."""
    for title_id in cusas or []:
        known, name = cached_name(str(title_id))
        if name:
            return name
    return ""


def clear_name_cache():
    """Delete every cached official name: per-CUSA files (including
    known-none empties) and the cached GitHub title list, plus the
    in-memory parsed list. Returns the number of files removed."""
    removed = 0
    with LOCK:
        _GH_MEMO.clear()
        try:
            entries = sorted(os.listdir(OFFICIAL_DIR))
        except OSError:
            entries = []
        for entry in entries:
            if re.match(r"^CUSA\d{5}\.txt(?:\.tmp)?$", entry) or entry in (
                    GITHUB_CACHE_NAME, GITHUB_CACHE_NAME + ".tmp"):
                try:
                    os.remove(os.path.join(OFFICIAL_DIR, entry))
                    removed += 1
                except OSError:
                    pass
    return removed
