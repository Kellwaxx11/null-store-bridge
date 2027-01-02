"""Shared infrastructure: upstream client, store, caches, page fetching, index access."""

import glob
from collections import OrderedDict
from .config import COVER_DIR, DATA_DIR
from . import runtime_settings
from flask import abort
from .storage import BridgeStore
from .upstream import UpstreamError, UpstreamFetcher
import logging
import os, time, threading
import json
import re


LOG = logging.getLogger("null_store.bridge")

class _BoundedDict(dict):
    def __init__(self, max_size=512):
        super().__init__()
        self._max_size = max_size

    def __setitem__(self, key, value):
        if key in self:
            super().__delitem__(key)
        elif len(self) >= self._max_size:
            super().__delitem__(next(iter(self)))
        super().__setitem__(key, value)


UPSTREAM = UpstreamFetcher(runtime_settings.get_int("UPSTREAM_CONCURRENCY", 2))
store = BridgeStore(DATA_DIR)
cache = _BoundedDict(512)
TOPIC_PAGES = OrderedDict()
TOPIC_LOCK = threading.Lock()


def fetch(site, url, referer=None):
    try:
        return UPSTREAM.fetch(site, url, referer)
    except UpstreamError as exc:
        abort(502, str(exc))


def topic_page(site, url, refresh=False):
    if not refresh:
        with TOPIC_LOCK:
            hit = TOPIC_PAGES.get(url)
            if hit and time.time() - hit[0] < 120:
                return hit[1]
    text = fetch(site, url).text
    with TOPIC_LOCK:
        TOPIC_PAGES[url] = (time.time(), text)
        while len(TOPIC_PAGES) > 64:
            TOPIC_PAGES.popitem(last=False)
    return text


def load_index(name):
    return store.load_index(name)


def load_meta(name):
    return store.load_meta(name)


def get_meta(name, iid):
    return store.get_meta(name, iid)
PREFIX = ""
CONFIG_PATH = runtime_settings.get_str("SITES_FILE", "sites.json") or "sites.json"
CUSTOM_SITES_PATH = (
    runtime_settings.get_str("CUSTOM_SITES_FILE", os.path.join(DATA_DIR, "_sites.json"))
    or os.path.join(DATA_DIR, "_sites.json")
)
ID_OK = re.compile(r"[A-Za-z0-9_-]+")


def _sites_file():
    return runtime_settings.get_str("SITES_FILE", CONFIG_PATH) or CONFIG_PATH


def _custom_sites_file():
    return (
        runtime_settings.get_str("CUSTOM_SITES_FILE", CUSTOM_SITES_PATH)
        or CUSTOM_SITES_PATH
    )


def load_base_sites():
    with open(_sites_file(), encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def load_custom_sites():
    try:
        with open(_custom_sites_file(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_custom_sites(data):
    path = _custom_sites_file()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def reload_sites():
    merged = load_base_sites()
    merged.update(load_custom_sites())
    SITES.clear()
    SITES.update(merged)
    return SITES


SITES = {}
reload_sites()


def _migrate_legacy_covers():
    """Move cover files stranded at the DATA_DIR root into COVER_DIR.

    Volumes created under the old compose layout (mounted at
    /data/covers) hold their files at the volume root. When the same
    volume is mounted at /data, those files appear directly under
    DATA_DIR while new covers are written to DATA_DIR/covers — so every
    pre-existing cover would look missing. Moving the stranded
    `<source>_<id>` images/`.none` marks and the `official-covers/`
    cache into COVER_DIR restores them. Safe to run from both the web
    and worker processes at startup: moves are atomic renames and a
    destination that already exists (a fresh download) wins."""
    if os.path.abspath(DATA_DIR) == os.path.abspath(COVER_DIR):
        return 0
    moved = [0]

    def move(src, dst):
        try:
            if os.path.exists(dst):
                os.remove(src)
            else:
                os.replace(src, dst)
                moved[0] += 1
        except OSError:
            pass

    try:
        os.makedirs(COVER_DIR, exist_ok=True)
    except OSError:
        return 0
    image_exts = {"jpg", "jpeg", "png", "webp", "gif"}
    for name in list(SITES):
        for path in sorted(glob.glob(os.path.join(DATA_DIR, f"{name}_*"))):
            if not os.path.isfile(path):
                continue
            lower = path.lower()
            if lower.endswith(".part"):
                continue
            if lower.endswith(".none") or lower.rsplit(".", 1)[-1] in image_exts:
                move(path, os.path.join(COVER_DIR, os.path.basename(path)))
    src_dir = os.path.join(DATA_DIR, "official-covers")
    dst_dir = os.path.join(COVER_DIR, "official-covers")
    if os.path.isdir(src_dir):
        try:
            os.makedirs(dst_dir, exist_ok=True)
            for entry in sorted(os.listdir(src_dir)):
                src = os.path.join(src_dir, entry)
                if os.path.isfile(src):
                    move(src, os.path.join(dst_dir, entry))
        except OSError:
            pass
    if moved[0]:
        LOG.info("migrated %d legacy cover file(s) from %s to %s",
                 moved[0], DATA_DIR, COVER_DIR)
    return moved[0]


_migrate_legacy_covers()

