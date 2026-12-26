"""Persistent, rate-paced catalog and metadata refresh worker."""

import logging
import os
import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import app as bridge

LOG = logging.getLogger("null_store.refresh")
STOP = threading.Event()
POLL_SECONDS = max(5, int(os.environ.get("AUTO_FETCH_POLL_SECONDS", "15")))
MAX_JOBS_PER_POLL = max(1, int(os.environ.get("AUTO_FETCH_JOBS_PER_POLL", "4")))


def settings(site):
    value = site.get("auto_fetch") or {}
    return {
        "enabled": os.environ.get("AUTO_FETCH_ENABLED", "1") != "0" and value.get("enabled", True),
        "latest_seconds": max(300, int(value.get("latest_interval_seconds", 1800))),
        "archive_seconds": max(60, int(value.get("archive_interval_seconds", 600))),
        "max_pages": max(1, min(500, int(value.get("max_pages", 20)))),
        "enrichment_batch": max(1, min(200, int(value.get("enrichment_batch", 24)))),
        "topic_seconds": max(3600, int(value.get("topic_refresh_days", 7) * 86400)),
        "cover_seconds": bridge.COVER_MAX_AGE,
        "workers": max(1, min(4, int(value.get("workers", 2)))),
    }


def schedule_items(name, site, items, config):
    now = time.time()
    meta = bridge.load_meta(name)
    topics = covers = 0
    for iid, _title, _size in items:
        saved = meta.get(iid) or {}
        updated = float(saved.get("_updated_at", 0))
        if (site.get("topic") and topics < config["enrichment_batch"] and
                (not updated or now - updated >= config["topic_seconds"]) and
                not bridge.store.job_exists(name, iid, "topic")):
            bridge.store.enqueue(name, iid, "topic")
            topics += 1
        if site.get("cover"):
            base = bridge.cover_base(name, iid)
            existing = bridge.cover_file(base)
            missing = base + ".none"
            miss_is_recent = os.path.exists(missing) and bridge.age(missing) < bridge.NONE_RETRY
            if (covers < config["enrichment_batch"] and not miss_is_recent and
                    (not existing or bridge.age(existing) >= config["cover_seconds"]) and
                    not bridge.store.job_exists(name, iid, "cover")):
                bridge.store.enqueue(name, iid, "cover")
                covers += 1


def fetch_listing(name, site, page, config, state_key, timestamp_key):
    try:
        # Worker pages are upstream pages. The UI can merge several upstream
        # pages per request, but the configured archive depth stays predictable.
        items = bridge.parse_listing(site, page)
        bridge.update_index(name, items)
        schedule_items(name, site, items, config)
        bridge.store.update_state(
            name,
            **{timestamp_key: time.time(), f"{state_key}_error": "", f"{state_key}_count": len(items), "auth_ok": True},
        )
        return items, ""
    except Exception as exc:
        message = str(exc)[:500]
        bridge.store.update_state(name, **{
            timestamp_key: time.time(), f"{state_key}_error": message,
            "auth_ok": False if "403" in message else bridge.store.get_state(name).get("auth_ok"),
        })
        LOG.warning("listing refresh failed for %s page %s: %s", name, page, message)
        return [], message


def refresh_catalogs():
    now = time.time()
    for name, site in bridge.SITES.items():
        config = settings(site)
        if not config["enabled"]:
            continue
        state = bridge.store.get_state(name)
        latest_at = float(state.get("latest_at", 0))
        if now - latest_at >= config["latest_seconds"]:
            items, error = fetch_listing(name, site, 1, config, "latest", "latest_at")
            if not error:
                bridge.store.update_state(name, latest_success=time.time(), latest_count=len(items))

        state = bridge.store.get_state(name)
        deep_at = float(state.get("deep_at", 0))
        if not deep_at:
            bridge.store.update_state(name, deep_at=now, deep_page=2)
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
        bridge.store.update_state(name, deep_page=next_page)


def run_job(job):
    name = job["site"]
    site = bridge.SITES.get(name)
    if not site:
        bridge.store.finish_job(job, "source no longer configured")
        return
    try:
        if job["kind"] == "topic":
            bridge.ensure_meta(name, site, job["iid"], force=True)
        elif job["kind"] == "cover":
            bridge.get_cover(name, site, job["iid"])
        else:
            raise ValueError(f"unknown refresh kind: {job['kind']}")
        bridge.store.finish_job(job)
        bridge.store.update_state(name, last_job_at=time.time(), last_job_error="", auth_ok=True)
    except Exception as exc:
        bridge.store.finish_job(job, str(exc))
        bridge.store.update_state(
            name, last_job_at=time.time(), last_job_error=str(exc)[:500],
            auth_ok=False if "403" in str(exc) else bridge.store.get_state(name).get("auth_ok"),
        )
        LOG.warning("%s refresh failed for %s/%s: %s", job["kind"], name, job["iid"], exc)


def process_jobs():
    due = []
    for _ in range(MAX_JOBS_PER_POLL):
        job = bridge.store.claim_job()
        if not job:
            break
        due.append(job)
    if not due:
        return
    workers = max(settings(bridge.SITES.get(job["site"], {}))["workers"] for job in due)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(run_job, due))


def run_once():
    refresh_catalogs()
    process_jobs()


def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    signal.signal(signal.SIGINT, lambda *_: STOP.set())
    LOG.info("background refresh worker started for %d configured source(s)", len(bridge.SITES))
    while not STOP.is_set():
        try:
            run_once()
        except Exception:
            LOG.exception("refresh loop failed")
        STOP.wait(POLL_SECONDS)
    LOG.info("background refresh worker stopped")


if __name__ == "__main__":
    main()
