"""Catalogue listing, live search and release grouping."""

import re
import time
import threading
from urllib.parse import quote
from werkzeug.exceptions import HTTPException
from bs4 import BeautifulSoup
from .titles import alias_groups
from .titles import apply_patterns
from .titles import build_groups
from .titles import unknown_tokens
from .core import LOG
from .core import store
from .core import cache
from .core import fetch
from .core import load_index
from .core import load_meta
from .media import cover_base
from .media import cover_file
from .media import official_cover_state
from . import runtime_settings

TTL = 600
LIVE_SEARCH = runtime_settings.get_bool("LIVE_SEARCH", False)
LIVE_MIN_INTERVAL = runtime_settings.get_float("LIVE_MIN_INTERVAL", 6)
LIVE_TTL = 3600
SIZE_RE = re.compile(r"(\d[\d.,]*\s*[KMGT]?B)", re.I)
patterns_lock = threading.Lock()
group_lock = threading.Lock()
live_lock = threading.Lock()
LIVE_STATE = {"last": 0.0}
GROUP_CACHE = {}
LAST_UNKNOWN = {}


def refresh_parser():
    with patterns_lock:
        with group_lock:
            apply_patterns()
            GROUP_CACHE.clear()
            LAST_UNKNOWN.clear()


def invalidate_group_cache():
    """Drop cached release groups (titles cache maintenance)."""
    with group_lock:
        GROUP_CACHE.clear()
        LAST_UNKNOWN.clear()


def parse_listing_detailed(site, upstream_page):
    """Parse one upstream listing page into (items, excluded_ids).

    Forum listings (RuTracker viewforum) show rules, announcements and
    pinned topics above the regular topics section, and some pinned rows
    carry a torrent size, so ``require_size`` alone cannot keep them out
    of a games catalogue. When the site configures ``topics_section``
    (e.g. "Темы") and such a section row is present, only rows at or
    after it are eligible (absent marker fails open to icon exclusion);
    rows whose icon src contains any ``exclude_icons`` token (e.g.
    folder_sticky/folder_announce/folder_lock) are always excluded.
    Excluded topic ids are returned so callers can purge any that were
    indexed by older versions.
    """
    per_page = site.get("per_page", 0)
    offset = (upstream_page - 1) * per_page
    url = site["listing_url"].format(
        base=site["base"], page=upstream_page, offset=offset
    )
    soup = BeautifulSoup(fetch(site, url).text, "html.parser")
    id_re = re.compile(site["id_regex"])
    section = str(site.get("topics_section") or "").strip()
    exclude_icons = [str(tok) for tok in (site.get("exclude_icons") or []) if tok]
    items, excluded = [], []
    row_ids = {id(row) for row in soup.select(site["item"])}
    all_rows = soup.find_all("tr")
    # Fail open when the section row is absent (markup/localisation
    # change): fall back to icon exclusion only instead of excluding —
    # and purging — every topic on the page.
    has_section = bool(section) and any(
        tr.get_text(" ", strip=True) == section for tr in all_rows
    )
    in_section = not has_section
    for tr in all_rows:
        if has_section and not in_section and tr.get_text(" ", strip=True) == section:
            in_section = True
            continue
        if id(tr) not in row_ids:
            continue
        a = tr.select_one(site["title"])
        if not a:
            continue
        m = id_re.search(a.get("href", ""))
        if not m:
            continue
        iid = m.group(1)
        icon_excluded = any(
            tok in (img.get("src") or "") for img in tr.find_all("img") for tok in exclude_icons
        )
        if icon_excluded or not in_section:
            excluded.append(iid)
            continue
        size = ""
        if site.get("size"):
            size_el = tr.select_one(site["size"])
            if size_el:
                size = size_el.get_text(" ", strip=True).replace("↓", "").strip()
            elif site.get("require_size"):
                continue
        items.append((iid, a.get_text(" ", strip=True), size))
    if section and not has_section:
        LOG.warning(
            "listing section %r not found for %s page %s; icon exclusion only",
            section, site.get("id") or site.get("label"), upstream_page,
        )
    return items, excluded


def parse_listing(site, upstream_page):
    items, _excluded = parse_listing_detailed(site, upstream_page)
    return items


def purge_excluded(name, excluded_ids, keep_ids=()):
    """Remove previously indexed excluded rows (index, metadata, jobs)."""
    keep = {str(i) for i in keep_ids}
    ids = [i for i in dict.fromkeys(str(x) for x in excluded_ids) if i not in keep]
    if ids:
        deleted = store.delete_entries(name, ids)
        if deleted:
            LOG.info("purged %d excluded listing entr%s for %s: %s",
                     deleted, "y" if deleted == 1 else "ies", name, ", ".join(ids[:20]))


def search_page(site, q, offset):
    cfg = site["search"]
    with live_lock:
        wait = LIVE_MIN_INTERVAL - (time.time() - LIVE_STATE["last"])
        if wait > 0:
            time.sleep(wait)
        url = cfg["url"].format(base=site["base"], q=quote(q), offset=offset)
        try:
            html = fetch(site, url).text
        finally:
            LIVE_STATE["last"] = time.time()
    soup = BeautifulSoup(html, "html.parser")
    id_re = re.compile(site["id_regex"])
    items = []
    for row in soup.select(cfg["item"]):
        a = row.select_one(cfg["title"])
        if not a:
            continue
        m = id_re.search(a.get("href", ""))
        if not m:
            continue
        size = ""
        el = row.select_one(cfg.get("size", "")) if cfg.get("size") else None
        text = el.get_text(" ", strip=True) if el else ""
        if not text:
            cell = row.select_one("td.tor-size")
            text = cell.get_text(" ", strip=True) if cell else ""
        sm = SIZE_RE.search(text.replace("↓", " "))
        if sm:
            size = sm.group(1).strip()
        items.append((m.group(1), a.get_text(" ", strip=True), size))
    if not items:
        page_text = soup.get_text(" ")
        if re.search(r"поиск", page_text, re.I) and re.search(
            r"секунд|подожд", page_text, re.I
        ):
            raise RuntimeError(f"{site.get('label', 'Source')} search cooldown, try again shortly")
    return items


def live_search(name, site, q):
    cfg = site.get("search")
    if not LIVE_SEARCH or not cfg or not q:
        return 0, ""
    key = ("live", name, q.lower())
    hit = cache.get(key)
    if hit and time.time() - hit[0] < LIVE_TTL:
        return hit[1]
    idx = load_index(name)
    before = set(idx)
    per_page = int(cfg.get("per_page", 50))
    items = []
    try:
        for p in range(int(cfg.get("pages", 2))):
            got = search_page(site, q, p * per_page)
            items.extend(got)
            if len(got) < per_page:
                break
        update_index(name, items)
        added = len({i[0] for i in items if i[0] not in before})
        result = (added, "")
        cache[key] = (time.time(), result)
        return result
    except Exception as exc:
        LOG.warning("live search %r failed: %s", q, exc)
        return 0, f"{site.get('label', 'Source')} search failed: {exc}"


def update_index(name, items, activity_at=None):
    store.update_index(name, items, activity_at=activity_at)


def activity_of(value):
    """Last-activity timestamp stored as the third index element (0 = legacy)."""
    if isinstance(value, (list, tuple)) and len(value) > 2:
        try:
            return float(value[2])
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _iid_num(iid):
    return int(iid) if str(iid).isdigit() else 0


CATALOG_ONLY = runtime_settings.get_bool("CATALOG_ONLY", True)


def from_index(name, site, page):
    idx = load_index(name)
    rows = [(i, v[0], v[1], activity_of(v)) for i, v in idx.items()
            if isinstance(v, list) and len(v) >= 2 and v[0]]
    # Latest upstream activity first (bumped topics included); legacy rows
    # with activity 0 fall back to topic-id order.
    rows.sort(key=lambda r: (r[3], _iid_num(r[0])), reverse=True)
    size = max(1, int(site.get("per_page", 50))) * max(1, int(site.get("merge_pages", 1)))
    return [(i, title, size) for i, title, size, _act in rows[(page - 1) * size: page * size]]


def listing(name, site, page, force=False, cache_fallback=True):
    if CATALOG_ONLY and not force and load_index(name):
        return from_index(name, site, page)
    key = (name, page)
    hit = cache.get(key)
    if not force and hit and time.time() - hit[0] < TTL:
        return hit[1]
    merge = max(1, int(site.get("merge_pages", 1)))
    first = (page - 1) * merge + 1
    items, seen, excluded = [], set(), []
    try:
        for up in range(first, first + merge):
            got, skip = parse_listing_detailed(site, up)
            excluded.extend(skip)
            if not got:
                break
            for it in got:
                if it[0] not in seen:
                    seen.add(it[0])
                    items.append(it)
    except HTTPException as exc:
        index = load_index(name)
        if exc.code == 502:
            store.update_state(name, latest_error=str(exc.description)[:500])
        if not cache_fallback or exc.code != 502 or not index:
            raise
        cached = [
            (iid, value[0], value[1], activity_of(value))
            for iid, value in index.items()
            if isinstance(value, list) and len(value) >= 2 and value[0]
        ]
        cached.sort(key=lambda item: (item[3], _iid_num(item[0])), reverse=True)
        page_size = max(1, int(site.get("per_page", 50))) * merge
        start = (page - 1) * page_size
        items = [(i, t, s) for i, t, s, _act in cached[start:start + page_size]]
        LOG.warning("upstream listing failed (%s); serving saved index page %s for %s",
                           exc.description, page, name)
        cache[key] = (time.time(), items)
        return items
    cache[key] = (time.time(), items)
    update_index(name, items)
    purge_excluded(name, excluded, [iid for iid, _t, _s in items])
    store.update_state(name, latest_error="")
    return items


def get_groups(name):
    idx = load_index(name)
    meta = load_meta(name)
    manual, mtime = alias_groups()
    sig = (len(idx), len(meta), mtime, store.revision(name), store.activity_revision(name))
    with group_lock:
        hit = GROUP_CACHE.get(name)
        if hit and hit[0] == sig:
            return hit[1]
        entries = {i: tuple(v[:3]) for i, v in idx.items()
                   if isinstance(v, (list, tuple)) and v}
        result = build_groups(entries, meta, manual)
        GROUP_CACHE[name] = (sig, result)
        counts, _ex = unknown_tokens(result[1])
        current = set(counts)
        new = current - LAST_UNKNOWN.get(name, set())
        if new:
            top = ", ".join(f"{t}({counts[t]})" for t in sorted(new)[:12])
            LOG.warning("parser: new unrecognised tokens: %s", top)
        LAST_UNKNOWN[name] = current
        return result


def pick_cover_member(name, g):
    # Prefer a member whose official icon is ready (the /img/ route
    # materialises it into that member's slot on view); any cached
    # website cover beats none.
    for i in g["members"]:
        if official_cover_state(name, i)[0] == "ready":
            return i
    for i in g["members"]:
        if cover_file(cover_base(name, i)):
            return i
    return g["members"][0]

