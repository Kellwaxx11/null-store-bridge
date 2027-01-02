"""Official PS4 game names by title ID, as NULL_store-PS4 resolves them.

NULL_store-PS4 (official:: in ui/OfficialArt.h) reads a title's name from
orbispatches.com: the page https://orbispatches.com/<TITLEID> has a
<title> of "CUSA02010: Dying Light | ORBISPatches.com". When that site
does not name the title, it asks Sony's store API
(titlecontainer/<country>/<lang>/999/<TITLEID>_00, whose outer JSON
object carries the product "name"). The bridge mirrors that here so
cards it serves to the PS4 (and browsers) already carry the clean
official name instead of the release-title brackets.

Names are cached per title ID under COVER_DIR/official/<TITLEID>.txt
(an empty file means "asked, no Latin name known"). A name is only
cached as missing when a source actually answered; when every fetch
fails, nothing is cached and the next enrichment retries.
"""

import html as html_mod
import json
import os
import re
import threading
import unicodedata

from config import COVER_DIR
from core import LOG, UPSTREAM

ORBIS_BASE = "https://orbispatches.com/"
SONY_API = (
    "https://store.playstation.com/store/api/chihiro/00_09_000/"
    "titlecontainer/"
)
# A title ID belongs to one region; ask the European store first, then
# the others (NULL_store-PS4 tries its regions in a similar order).
SONY_REGIONS = ["GB/en", "US/en", "BR/pt", "HK/en", "JP/ja"]
OFFICIAL_DIR = os.path.join(COVER_DIR, "official")
CUSA_RE = re.compile(r"^CUSA\d{5}$")
LOCK = threading.Lock()

_TRADEMARKS = ("®", "™", "©")
_PLATFORM_TAILS = (
    " - PS4&PS5", " - PS4 & PS5", " PS4&PS5", " PS4 & PS5",
    " (PS4 & PS5)", " (PS4&PS5)", " - PS4", " (PS4)", " PS4",
)


def enabled():
    return os.environ.get("OFFICIAL_NAMES", "1") != "0"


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
    return name if latin_name(name) else ""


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


def resolve_name(title_id, fetch_text=None):
    """Official name for a title ID, asking orbispatches.com first and
    then Sony's store API. "" when unknown (or when nothing answered,
    in which case an earlier cached answer is still honoured)."""
    if not enabled() or not CUSA_RE.match(title_id or ""):
        return ""
    known, name = cached_name(title_id)
    if known:
        return name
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
