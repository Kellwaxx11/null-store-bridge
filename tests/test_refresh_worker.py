from helpers import patch_everywhere
import os

import app
import refresh_worker
from storage import BridgeStore
import catalog
import config as config_mod
import core


def test_refresh_settings_use_generic_source_configuration():
    config = refresh_worker.settings(
        {
            "auto_fetch": {
                "enabled": True,
                "latest_interval_seconds": 900,
                "archive_interval_seconds": 300,
                "max_pages": 4,
                "enrichment_batch": 3,
                "topic_refresh_days": 2,
                "workers": 1,
            }
        }
    )

    assert config["enabled"] is True
    assert config["latest_seconds"] == 900
    assert config["archive_seconds"] == 300
    assert config["max_pages"] == 4
    assert config["enrichment_batch"] == 3
    assert config["topic_seconds"] == 2 * 86400
    assert config["workers"] == 1


def test_listing_enrichment_is_bounded_and_source_agnostic(monkeypatch, tmp_path):
    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    patch_everywhere(monkeypatch, "COVER_DIR", str(tmp_path))
    site = {"topic": {"url": "{base}/topic/{id}"}, "base": "https://example.invalid"}

    refresh_worker.schedule_items(
        "example",
        site,
        [(str(i), f"Game {i}", "1 GB") for i in range(10)],
        {"enrichment_batch": 2, "topic_seconds": 86400, "cover_seconds": 86400},
    )

    assert core.store.job_count("example") == 2
    assert core.store.claim_job()["site"] == "example"


def test_disabled_global_auto_fetch_overrides_site(monkeypatch):
    monkeypatch.setenv("AUTO_FETCH_ENABLED", "0")

    assert refresh_worker.settings({"auto_fetch": {"enabled": True}})["enabled"] is False


def test_catalog_refresh_uses_configured_upstream_page(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    patch_everywhere(monkeypatch, "parse_listing", lambda _site, page: [(str(page), "Game", "1 GB")])
    monkeypatch.setattr(refresh_worker, "schedule_items", lambda *_args: None)

    items, error = refresh_worker.fetch_listing(
        "example", {"id": "example"}, 7,
        {"enrichment_batch": 1}, "archive", "deep_at"
    )

    assert error == ""
    assert items == [("7", "Game", "1 GB")]
    entry = store.load_index("example")["7"]
    assert entry[:2] == ["Game", "1 GB"]
    # Archive page 7 is offset behind fresher listing pages.
    assert 0 < entry[2] < refresh_worker.time.time() - 5 * 21600


def test_from_index_orders_by_activity_then_topic_id(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    catalog.update_index(
        "example",
        [("999", "Legacy High Id", "1 GB")],
        activity_at=0,
    )
    catalog.update_index(
        "example",
        [("200", "New Release", "1 GB"), ("100", "Old Bumped", "1 GB")],
        activity_at=2000,
    )
    catalog.update_index(
        "example",
        [("100", "Old Bumped", "1 GB")],
        activity_at=3000,
    )

    rows = catalog.from_index("example", {"per_page": 50, "merge_pages": 1}, 1)

    assert [row[0] for row in rows] == ["100", "200", "999"]
