"""Persistent, rate-paced catalog and metadata refresh worker."""

import logging
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import catalog
from . import core
from . import media
from . import official_names
from . import runtime_settings
from . import topics as topics_mod

LOG = logging.getLogger("null_store.refresh")
STOP = threading.Event()
POLL_SECONDS = max(5, runtime_settings.get_int("AUTO_FETCH_POLL_SECONDS", 15))
MAX_JOBS_PER_POLL = max(1, runtime_settings.get_int("AUTO_FETCH_JOBS_PER_POLL", 4))
_SITES_SIG = {"value": None}


def settings(site):
    value = site.get("auto_fetch") or {}
    return {
        "enabled": runtime_settings.get_bool("AUTO_FETCH_ENABLED", True) and value.get("enabled", True),
        "latest_seconds": max(300, int(value.get("latest_interval_seconds", 1800))),
        "archive_seconds": max(60, int(value.get("archive_interval_seconds", 600))),
        "max_pages": max(1, min(500, int(value.get("max_pages", 20)))),
        "enrichment_batch": max(1, min(200, int(value.get("enrichment_batch", 24)))),
        "topic_seconds": max(3600, int(value.get("topic_refresh_days", 7) * 86400)),
        "cover_seconds": media.COVER_MAX_AGE,
        "workers": max(1, min(4, int(value.get("workers", 2)))),
    }


def schedule_items(name, site, items, config):
    now = time.time()
    meta = core.load_meta(name)
    topics = covers = officials = 0
    for iid, _title, _size in items:
        saved = meta.get(iid) or {}
        updated = float(saved.get("_updated_at", 0))
        if (site.get("topic") and topics < config["enrichment_batch"] and
                (not updated or now - updated >= config["topic_seconds"]) and
                not core.store.job_exists(name, iid, "topic")):
            core.store.enqueue(name, iid, "topic")
            topics += 1
        cusas = saved.get("cusa") or []
        if (official_names.enabled() and cusas and not saved.get("official_name")
                and officials < config["enrichment_batch"]
                and any(not official_names.cached_name(c)[0]
                        or official_names.github_cached_name(c) for c in cusas)
                and not core.store.job_exists(name, iid, "official")):
            core.store.enqueue(name, iid, "official")
            officials += 1
        if site.get("cover"):
            base = media.cover_base(name, iid)
            existing = media.cover_file(base)
            missing = base + ".none"
            miss_is_recent = os.path.exists(missing) and media.age(missing) < media.NONE_RETRY
            # Official covers outrank the website image: (re)fetch when the
            # official icon is cached but the slot holds something else, or
            # when it has not been attempted for this title ID yet.
            off_state, off_path = media.official_cover_state(name, iid)
            needs_official = (
                off_state == "unknown"
                or (off_state == "ready" and not media.same_cover_file(existing, off_path))
            )
            if (covers < config["enrichment_batch"]
                    and (needs_official
                         or (not miss_is_recent
                             and (not existing or media.age(existing) >= config["cover_seconds"])))
                    and not core.store.job_exists(name, iid, "cover")):
                core.store.enqueue(name, iid, "cover")
                covers += 1


def fetch_listing(name, site, page, config, state_key, timestamp_key):
    try:
        # Worker pages are upstream pages. The UI can merge several upstream
        # pages per request, but the configured archive depth stays predictable.
        items, excluded = catalog.parse_listing_detailed(site, page)
        # Upstream pages are ordered by latest activity: offset deeper pages
        # back so a later archive scan cannot outrank fresher listing pages.
        catalog.update_index(
            name, items, activity_at=time.time() - (int(page) - 1) * 21600
        )
        # Drop rules/pinned/announcement rows indexed by older versions.
        catalog.purge_excluded(name, excluded, [iid for iid, _t, _s in items])
        schedule_items(name, site, items, config)
        core.store.update_state(
            name,
            **{timestamp_key: time.time(), f"{state_key}_error": "", f"{state_key}_count": len(items)},
        )
        return items, ""
    except Exception as exc:
        message = str(exc)[:500]
        core.store.update_state(name, **{
            timestamp_key: time.time(), f"{state_key}_error": message,
        })
        LOG.warning("listing refresh failed for %s page %s: %s", name, page, message)
        return [], message


def refresh_catalogs():
    now = time.time()
    for name, site in core.SITES.items():
        config = settings(site)
        if not config["enabled"]:
            continue
        state = core.store.get_state(name)
        latest_at = float(state.get("latest_at", 0))
        if now - latest_at >= config["latest_seconds"]:
            items, error = fetch_listing(name, site, 1, config, "latest", "latest_at")
            if not error:
                core.store.update_state(name, latest_success=time.time(), latest_count=len(items))

        state = core.store.get_state(name)
        deep_at = float(state.get("deep_at", 0))
        if not deep_at:
            core.store.update_state(name, deep_at=now, deep_page=2)
            continue
        if now - deep_at < config["archive_seconds"]:
            continue
        if config["max_pages"] < 2:
            continue
        page = int(state.get("deep_page", 2))
        if page < 2 or page > config["max_pages"]:
            page = 2
        items, error = fetch_listing(name, site, page, config, "archive", "deep_at")
        next_page = page + 1 if items else 2
        if next_page > config["max_pages"]:
            next_page = 2
        core.store.update_state(name, deep_page=next_page)


def run_job(job):
    name = job["site"]
    site = core.SITES.get(name)
    if not site:
        core.store.finish_job(job, "source no longer configured")
        return
    try:
        if job["kind"] == "topic":
            topics_mod.ensure_meta(name, site, job["iid"], force=True)
            topics_mod.resolve_official_name(name, job["iid"])
        elif job["kind"] == "official":
            topics_mod.resolve_official_name(name, job["iid"])
        elif job["kind"] == "cover":
            media.get_cover(name, site, job["iid"])
        else:
            raise ValueError(f"unknown refresh kind: {job['kind']}")
        core.store.finish_job(job)
        core.store.update_state(name, last_job_at=time.time(), last_job_error="")
    except Exception as exc:
        core.store.finish_job(job, str(exc))
        core.store.update_state(
            name, last_job_at=time.time(), last_job_error=str(exc)[:500],
        )
        LOG.warning("%s refresh failed for %s/%s: %s", job["kind"], name, job["iid"], exc)


def process_jobs():
    due = []
    for _ in range(MAX_JOBS_PER_POLL):
        job = core.store.claim_job()
        if not job:
            break
        due.append(job)
    if not due:
        return
    workers = max(settings(core.SITES.get(job["site"], {}))["workers"] for job in due)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(run_job, due))


def _sites_signature():
    sig = []
    for path in (core.CONFIG_PATH, core.CUSTOM_SITES_PATH):
        try:
            st = os.stat(path)
            sig.append((path, st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append((path, None, None))
    return tuple(sig)


def _reload_sites_if_changed():
    """Pick up SITES_FILE / custom-sites changes made on the settings
    page without restarting the worker."""
    sig = _sites_signature()
    if _SITES_SIG["value"] is None:
        _SITES_SIG["value"] = sig
        return
    if sig == _SITES_SIG["value"]:
        return
    try:
        core.reload_sites()
        _SITES_SIG["value"] = _sites_signature()
        LOG.info("reloaded site configuration after settings change")
    except Exception as exc:
        LOG.warning("site configuration reload failed: %s", exc)


def run_once():
    # Browser settings live in the shared data volume; refresh them so
    # edits on the settings page reach this worker on its next poll.
    runtime_settings.refresh()
    _reload_sites_if_changed()
    refresh_catalogs()
    process_jobs()


def main():
    logging.basicConfig(level=runtime_settings.get_str("LOG_LEVEL", "INFO") or "INFO")
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    LOG.info("background refresh worker started for %d configured source(s)", len(core.SITES))
    while not STOP.is_set():
        try:
            run_once()
        except Exception:
            LOG.exception("refresh loop failed")
        STOP.wait(POLL_SECONDS)
    LOG.info("background refresh worker stopped")


if __name__ == "__main__":
    main()
