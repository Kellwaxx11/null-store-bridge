"""Runtime-editable bridge settings.

The settings page stores browser overrides in
``DATA_DIR/runtime-settings.json`` (in the shared data volume, so they
survive container rebuilds). Effective value precedence is:

1. browser override (runtime-settings.json)
2. process environment (``.env`` / compose ``environment:``)
3. built-in default used by the code

Most values are read through the getters here (or synced into module
constants by :func:`apply_constants`), so changing a value in the browser
applies to the web app immediately and to the refresh worker on its next
poll. A few settings are bootstrap/restart-only and say so on the page:
``DATA_DIR``/``COVER_DIR`` select the data volume itself, and ``GUNICORN_CMD_ARGS``
is consumed by gunicorn when the container starts.
"""

import json
import logging
import os
import re
import sys
import threading

from . import config as _config

LOCK = threading.RLock()
_BASE_ENV = dict(os.environ)
_SYNCED_KEYS = set()
_CACHE = {"sig": None, "overrides": {}}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}

# Registry of every editable environment variable: name, kind
# (bool/int/float/text/password/select), built-in default, description and
# the group it is shown under. ``default_label`` overrides the shown
# default for dynamic defaults; ``restart`` marks values that only take
# effect on a container restart; ``editable`` False renders read-only.
SPECS = [
    # --- Upstream access -------------------------------------------------
    {"name": "RT_CF_CLEARANCE", "group": "Upstream access (RuTracker)", "kind": "password",
     "default": "", "restart": False,
     "description": "Optional Cloudflare cf_clearance cookie (not a login; no RuTracker account). Copy it from a real browser on this network only if the log shows upstream 403 responses."},
    {"name": "RT_UA", "group": "Upstream access (RuTracker)", "kind": "text",
     "default": "", "restart": False,
     "description": "Exact User-Agent string of that same browser session. Must match the browser that produced the cf_clearance cookie."},
    {"name": "RT_IMPERSONATE", "group": "Upstream access (RuTracker)", "kind": "text",
     "default": "", "restart": False,
     "description": "Optional curl_cffi impersonation target (for example chrome131 or firefox153). Empty = client default. Debugging aid for 403 responses."},
    {"name": "UPSTREAM_CONCURRENCY", "group": "Upstream access (RuTracker)", "kind": "int",
     "default": "2", "min": 1, "max": 32, "restart": False,
     "description": "Maximum simultaneous upstream requests. Keep this low (1-2): high values are the quickest way to trigger Cloudflare challenges."},
    {"name": "MAGNET_RESOLVE_TIMEOUT", "group": "Upstream access (RuTracker)", "kind": "float",
     "default": "15", "min": 0.1, "max": 600, "restart": False,
     "description": "Seconds allowed for one magnet -> .torrent resolution on /dl/ requests."},
    # --- Catalogue --------------------------------------------------------
    {"name": "CATALOG_ONLY", "group": "Catalogue & search", "kind": "bool",
     "default": "1", "restart": False,
     "description": "1 = browse pages are served only from the saved catalogue (no upstream request when you open a page). 0 = pages may fetch upstream live, falling back to the saved catalogue on errors."},
    {"name": "LIVE_SEARCH", "group": "Catalogue & search", "kind": "bool",
     "default": "0", "restart": False,
     "description": "1 = the search box also searches the upstream site and adds new results to the catalogue. 0 = search only the saved catalogue."},
    {"name": "LIVE_MIN_INTERVAL", "group": "Catalogue & search", "kind": "float",
     "default": "6", "min": 0, "max": 3600, "restart": False,
     "description": "Minimum seconds between two live upstream searches."},
    {"name": "SEARCH_PER_PAGE", "group": "Catalogue & search", "kind": "int",
     "default": "60", "min": 1, "max": 1000, "restart": False,
     "description": "Items per page on /games/ (all sources) and on browse/search results."},
    # --- Refresh worker ---------------------------------------------------
    {"name": "AUTO_FETCH_ENABLED", "group": "Refresh worker", "kind": "bool",
     "default": "1", "restart": False,
     "description": "Master switch for the background refresh worker (all sources). Per-source switches live in sites.json (auto_fetch.enabled)."},
    {"name": "AUTO_FETCH_POLL_SECONDS", "group": "Refresh worker", "kind": "int",
     "default": "15", "min": 5, "max": 3600, "restart": False,
     "description": "How often the worker looks for due work, in seconds (minimum 5)."},
    {"name": "AUTO_FETCH_JOBS_PER_POLL", "group": "Refresh worker", "kind": "int",
     "default": "4", "min": 1, "max": 100, "restart": False,
     "description": "Maximum topic/cover jobs started per worker poll."},
    {"name": "TOPIC_REFRESH_DAYS", "group": "Refresh worker", "kind": "float",
     "default": "7", "min": 0, "max": 3650, "restart": False,
     "description": "Default age (days) before cached topic metadata is refreshed. A site's auto_fetch.topic_refresh_days in sites.json takes priority."},
    # --- Official names & covers ------------------------------------------
    {"name": "OFFICIAL_NAMES", "group": "Official names & covers", "kind": "bool",
     "default": "1", "restart": False,
     "description": "Resolve clean official PS4 names (orbispatches.com by title ID, PlayStation Store API fallback -- the same source NULL_store-PS4 uses) and show them on cards instead of parsed release titles. 0 = parsed release titles only."},
    {"name": "OFFICIAL_GITHUB_NAMES", "group": "Official names & covers", "kind": "bool",
     "default": "1", "restart": False,
     "description": "Last-resort official-name fallback after orbispatches/Sony: the andshrew/PlayStation-Titles list on GitHub (PS4_Titles.tsv), cached on disk. 0 = do not consult the GitHub list."},
    {"name": "OFFICIAL_GITHUB_TTL_DAYS", "group": "Official names & covers", "kind": "float",
     "default": "7", "min": 0, "max": 3650, "restart": False,
     "description": "Days before the cached GitHub title list is re-downloaded."},
    {"name": "OFFICIAL_COVERS", "group": "Official names & covers", "kind": "bool",
     "default": "1", "restart": False,
     "description": "Cover order on game tiles: official icon first (orbispatches icon0, then Sony store product art, by title ID), website topic image last. 0 = website topic images only."},
    # --- Caches & limits ----------------------------------------------------
    {"name": "COVER_MAX_AGE_DAYS", "group": "Caches & rate limits", "kind": "float",
     "default": "30", "min": 0, "max": 3650, "restart": False,
     "description": "Re-download a cover after this many days."},
    {"name": "NONE_RETRY_DAYS", "group": "Caches & rate limits", "kind": "float",
     "default": "7", "min": 0, "max": 3650, "restart": False,
     "description": "Do not retry a game that has no cover (or no official icon) for this many days."},
    {"name": "TORRENT_CACHE_DAYS", "group": "Caches & rate limits", "kind": "float",
     "default": "30", "min": 0, "max": 3650, "restart": False,
     "description": "Keep cached .torrent files for this many days."},
    {"name": "LIST_PER_IP_MIN", "group": "Caches & rate limits", "kind": "int",
     "default": "60", "min": 0, "max": 1000000, "restart": False,
     "description": "Page/catalogue requests allowed per client IP per minute. 0 = unlimited."},
    {"name": "IMG_PER_IP_MIN", "group": "Caches & rate limits", "kind": "int",
     "default": "300", "min": 0, "max": 1000000, "restart": False,
     "description": "Cover image requests allowed per client IP per minute. 0 = unlimited."},
    {"name": "DL_PER_IP_HOUR", "group": "Caches & rate limits", "kind": "int",
     "default": "20", "min": 0, "max": 1000000, "restart": False,
     "description": "Torrent downloads allowed per client IP per hour. 0 = unlimited."},
    {"name": "DL_GLOBAL_HOUR", "group": "Caches & rate limits", "kind": "int",
     "default": "60", "min": 0, "max": 1000000, "restart": False,
     "description": "Torrent downloads allowed across all clients per hour. 0 = unlimited."},
    {"name": "REFRESH_NOW_COOLDOWN_SECONDS", "group": "Caches & rate limits", "kind": "int",
     "default": "3600", "min": 0, "max": 604800, "restart": False,
     "description": "Minimum seconds between manual Refresh Now presses per source. 0 = unlimited. The worker still does the actual upstream fetch within one poll cycle."},
    # --- Translation -------------------------------------------------------
    {"name": "TRANSLATE_URL", "group": "Translation & descriptions", "kind": "text",
     "default": "", "restart": False,
     "description": "LibreTranslate server URL (compose sets http://libretranslate:5000). Leave empty to disable translation."},
    {"name": "TRANSLATE_KEY", "group": "Translation & descriptions", "kind": "password",
     "default": "", "restart": False,
     "description": "API key for a keyed LibreTranslate server. Leave empty for the local unkeyed container."},
    {"name": "TRANSLATE_WAIT_SECONDS", "group": "Translation & descriptions", "kind": "float",
     "default": "6", "min": 0, "max": 600, "restart": False,
     "description": "Seconds a game page may wait for a fresh translation before showing the cached/Russian text (a background thread continues)."},
    {"name": "DESC_MAX_CHARS", "group": "Translation & descriptions", "kind": "int",
     "default": "2900", "min": 0, "max": 100000, "restart": False,
     "description": "Maximum description length handed to NULL_store (the app caps this at 2900)."},
    {"name": "DESC_FOOTER_SEPARATOR", "group": "Translation & descriptions", "kind": "text",
     "default": "  |  ", "restart": False, "preserve_spaces": True,
     "description": "Separator put before the appended 'Original torrent name: ...' footer in descriptions sent to NULL_store. Spaces matter; write \\n for a newline."},
    # --- Server & paths -----------------------------------------------------
    {"name": "TRUST_PROXY", "group": "Server & paths", "kind": "bool",
     "default": "0", "restart": False,
     "description": "1 = trust X-Forwarded-For for rate limiting (only behind your own reverse proxy). 0 = use the direct peer address."},
    {"name": "ADMIN_TOKEN", "group": "Server & paths", "kind": "password",
     "default": "", "restart": False,
     "description": "Optional token protecting the admin pages (/settings/ and /sites/). Empty = admin pages are open (trusted LAN only). When set, requests need HTTP Basic Auth (any user name, this token as password), a Bearer token, an X-Admin-Token header, or an admin_token form/query field. Catalogue, cover, download and health routes stay open for the PS4."},
    {"name": "LOG_LEVEL", "group": "Server & paths", "kind": "select",
     "default": "INFO", "choices": ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
     "restart": False,
     "description": "Python log level for the web app and the refresh worker."},
    {"name": "GUNICORN_CMD_ARGS", "group": "Server & paths", "kind": "text",
     "default": "", "restart": True,
     "description": "Extra gunicorn command-line arguments (for example --access-logfile -). Saved here for reference; the container's fixed startup command does not read it, so it only applies if you also change the container command. Use .env + a changed compose command for real effect."},
    {"name": "SITES_FILE", "group": "Server & paths", "kind": "text",
     "default": "sites.json", "restart": False,
     "description": "Path to the built-in sources file, relative to the app directory unless absolute. Reloaded when saved here; the worker picks it up on its next poll."},
    {"name": "CUSTOM_SITES_FILE", "group": "Server & paths", "kind": "text",
     "default": "", "default_label": "<DATA_DIR>/_sites.json", "restart": False,
     "description": "Where sites added on the Sites page are stored. Reloaded when saved here; the worker picks it up on its next poll."},
    {"name": "DATA_DIR", "group": "Server & paths", "kind": "text",
     "default": "/data", "restart": True, "editable": False,
     "description": "Persistent volume root (catalogue database, runtime-settings.json, torrents/, caches). Compose mounts the volume at /data. Read once at container start -- change it in .env together with the compose volume mapping, then recreate the containers. Shown here read-only because moving it from the browser would orphan the catalogue."},
    {"name": "COVER_DIR", "group": "Server & paths", "kind": "text",
     "default": "/data/covers", "restart": True, "editable": False,
     "description": "Cover image directory (default <DATA_DIR>/covers). Explicitly setting COVER_DIR in .env selects the legacy single-root layout (DATA_DIR=COVER_DIR, e.g. COVER_DIR=/data/covers on an older volume). Read once at container start; shown here read-only."},
]
SPEC_BY_NAME = {spec["name"]: spec for spec in SPECS}
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


def settings_path():
    return os.path.join(_config.DATA_DIR, "runtime-settings.json")


def _sig(path):
    try:
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path, None, None)


def load_overrides(force=False):
    """Browser overrides {KEY: str} from runtime-settings.json (cached by
    file stamp so the worker can poll cheaply)."""
    path = settings_path()
    sig = _sig(path)
    with LOCK:
        if not force and _CACHE["sig"] == sig:
            return dict(_CACHE["overrides"])
        overrides = {}
        if sig[1] is not None:
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                data = {}
            if isinstance(data, dict):
                for key, value in data.items():
                    if not _KEY_RE.match(str(key)):
                        continue
                    if isinstance(value, bool):
                        overrides[str(key)] = "1" if value else "0"
                    elif value is not None:
                        overrides[str(key)] = str(value)
        _CACHE["sig"] = _sig(path)
        _CACHE["overrides"] = overrides
        return dict(overrides)


def reset_cache():
    with LOCK:
        _CACHE["sig"] = None
        _CACHE["overrides"] = {}


def save_overrides(overrides):
    """Persist overrides atomically and sync this process."""
    path = settings_path()
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    clean = {}
    for key, value in (overrides or {}).items():
        if _KEY_RE.match(str(key)) and value is not None:
            clean[str(key)] = str(value)
    tmp = path + ".tmp"
    with LOCK:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        _CACHE["sig"] = _sig(path)
        _CACHE["overrides"] = dict(clean)
    sync_environ()
    apply_constants()
    return dict(clean)


def clear_overrides():
    path = settings_path()
    with LOCK:
        try:
            os.remove(path)
        except OSError:
            pass
        _CACHE["sig"] = _sig(path)
        _CACHE["overrides"] = {}
    sync_environ()
    apply_constants()


def raw_value(key, default=""):
    """(effective string, source) where source is override/env/default."""
    overrides = load_overrides()
    if key in overrides:
        return overrides[key], "override"
    if key in _BASE_ENV:
        return _BASE_ENV[key], "env"
    # Values set after import (tests, embeddings) count as env unless we
    # synced them ourselves from an override.
    if key in os.environ and key not in _SYNCED_KEYS:
        return os.environ[key], "env"
    return default, "default"


def get_str(key, default=""):
    return raw_value(key, default)[0]


def get_bool(key, default=False):
    value, source = raw_value(key, "1" if default else "0")
    if source == "default":
        return default
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    return default


def get_int(key, default=0):
    value, source = raw_value(key, str(default))
    if source == "default":
        return int(default)
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return int(default)


def get_float(key, default=0.0):
    value, source = raw_value(key, str(default))
    if source == "default":
        return float(default)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return float(default)


def source_label(source):
    return {
        "override": "Settings page",
        "env": ".env / container env",
        "default": "built-in default",
    }.get(source, source)


def sync_environ():
    """Mirror registry overrides into os.environ for any code that still
    reads the process environment directly. Untouched keys keep their
    original environment value."""
    overrides = load_overrides()
    with LOCK:
        for key in set(_SYNCED_KEYS) | set(overrides) | set(SPEC_BY_NAME):
            if key in overrides:
                os.environ[key] = overrides[key]
                _SYNCED_KEYS.add(key)
            elif key in _BASE_ENV:
                os.environ[key] = _BASE_ENV[key]
                _SYNCED_KEYS.discard(key)
            elif key in _SYNCED_KEYS:
                os.environ.pop(key, None)
                _SYNCED_KEYS.discard(key)


def _set_level(level_name):
    try:
        level = getattr(logging, str(level_name).upper(), logging.INFO)
    except Exception:
        return
    logging.getLogger().setLevel(level)
    for name in ("null_store.bridge", "null_store.refresh", "null_store.upstream"):
        logging.getLogger(name).setLevel(level)


_APPLIED_UPSTREAM = {"value": None}


def apply_constants():
    """Sync cached module constants (and the upstream semaphore / log
    level) with the effective settings. Only touches modules already
    loaded in this process, so the web app and the worker each sync
    their own subset."""
    sync_environ()
    _set_level(get_str("LOG_LEVEL", "INFO") or "INFO")
    mods = sys.modules
    app = mods.get("src.app")
    if app is not None:
        app.SEARCH_PER_PAGE = max(1, get_int("SEARCH_PER_PAGE", 60))
        app.LIST_PER_IP_MIN = max(0, get_int("LIST_PER_IP_MIN", 60))
        app.IMG_PER_IP_MIN = max(0, get_int("IMG_PER_IP_MIN", 300))
        app.DL_PER_IP_HOUR = max(0, get_int("DL_PER_IP_HOUR", 20))
        app.DL_GLOBAL_HOUR = max(0, get_int("DL_GLOBAL_HOUR", 60))
        app.REFRESH_NOW_COOLDOWN_SECONDS = max(
            0, get_int("REFRESH_NOW_COOLDOWN_SECONDS", 3600))
        app.TRUST_PROXY = get_bool("TRUST_PROXY", False)
    catalog = mods.get("src.catalog")
    if catalog is not None:
        catalog.LIVE_SEARCH = get_bool("LIVE_SEARCH", False)
        catalog.LIVE_MIN_INTERVAL = max(0.0, get_float("LIVE_MIN_INTERVAL", 6))
        catalog.CATALOG_ONLY = get_bool("CATALOG_ONLY", True)
    media = mods.get("src.media")
    if media is not None:
        media.COVER_MAX_AGE = get_float("COVER_MAX_AGE_DAYS", 30) * 86400
        media.NONE_RETRY = get_float("NONE_RETRY_DAYS", 7) * 86400
        media.TORRENT_CACHE_SECONDS = get_float("TORRENT_CACHE_DAYS", 30) * 86400
    topics = mods.get("src.topics")
    if topics is not None:
        topics.TOPIC_REFRESH_SECONDS = get_float("TOPIC_REFRESH_DAYS", 7) * 86400
    worker = mods.get("src.refresh_worker")
    if worker is not None:
        worker.POLL_SECONDS = max(5, get_int("AUTO_FETCH_POLL_SECONDS", 15))
        worker.MAX_JOBS_PER_POLL = max(1, get_int("AUTO_FETCH_JOBS_PER_POLL", 4))
    core = mods.get("src.core")
    if core is not None:
        concurrency = max(1, get_int("UPSTREAM_CONCURRENCY", 2))
        if _APPLIED_UPSTREAM["value"] != concurrency and hasattr(core, "UPSTREAM"):
            core.UPSTREAM.semaphore = threading.Semaphore(concurrency)
            _APPLIED_UPSTREAM["value"] = concurrency
        core.CONFIG_PATH = get_str("SITES_FILE", "sites.json") or "sites.json"
        core.CUSTOM_SITES_PATH = (
            get_str("CUSTOM_SITES_FILE", os.path.join(_config.DATA_DIR, "_sites.json"))
            or os.path.join(_config.DATA_DIR, "_sites.json")
        )


def refresh():
    """Re-read the settings file if it changed (worker poll / save)."""
    before = load_overrides()
    after = load_overrides(force=True)
    if after != before:
        sync_environ()
        apply_constants()
        return True
    return False


def format_value(spec, value):
    """Canonical string form for typed values (for change detection)."""
    kind = spec.get("kind", "text")
    if kind == "bool":
        return "1" if value else "0"
    if kind == "int":
        return str(int(value))
    if kind == "float":
        return ("%f" % float(value)).rstrip("0").rstrip(".") or "0"
    return str(value)


def validate_value(spec, raw):
    """Parse a submitted form value into its canonical string form.
    Raises ValueError with a user-facing message."""
    kind = spec.get("kind", "text")
    text = "" if raw is None else str(raw)
    if not spec.get("preserve_spaces"):
        text = text.strip()
    if kind == "bool":
        low = text.lower()
        if low in _TRUE:
            return "1"
        if low in _FALSE:
            return "0"
        raise ValueError("choose Enabled or Disabled")
    if kind == "int":
        try:
            value = int(float(text))
        except ValueError:
            raise ValueError("enter a whole number")
    elif kind == "float":
        try:
            value = float(text)
        except ValueError:
            raise ValueError("enter a number")
    elif kind == "select":
        choices = spec.get("choices") or []
        if text not in choices:
            raise ValueError("choose one of: " + ", ".join(choices))
        return text
    else:
        return text
    low_bound, high_bound = spec.get("min"), spec.get("max")
    if low_bound is not None and value < low_bound:
        raise ValueError(f"must be at least {low_bound:g}")
    if high_bound is not None and value > high_bound:
        raise ValueError(f"must be at most {high_bound:g}")
    return format_value(spec, value)
