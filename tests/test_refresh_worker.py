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
    patch_everywhere(monkeypatch, "parse_listing_detailed",
                     lambda _site, page: ([(str(page), "Game", "1 GB")], []))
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


FORUM_SITE = {
    "id": "rt",
    "base": "https://example.invalid/forum",
    "listing_url": "{base}/viewforum.php?f=973&start={offset}",
    "item": "tr.hl-tr",
    "title": "a.torTopic, a.topictitle, a.tt-text",
    "id_regex": r"t=(\d+)",
    "size": "a.f-dl, .tor-size",
    "require_size": True,
    "topics_section": "Темы",
    "exclude_icons": ["folder_sticky", "folder_announce", "folder_lock"],
}

FORUM_HTML = """
<html><body><table>
<tr><td></td><td>Темы</td><td>Торрент</td><td>Отв.</td><td>Посл. сообщение</td></tr>
<tr><td colspan="5">Правила</td></tr>
<tr class="hl-tr"><td><img src="https://static.example/templates/v1/images/folder_lock.gif"></td>
<td><a class="torTopic" href="viewtopic.php?t=111">Правила оформления раздач в разделе.</a></td><td></td></tr>
<tr><td colspan="5">Объявления</td></tr>
<tr class="hl-tr"><td><img src="https://static.example/templates/v1/images/folder_announce.gif"></td>
<td><a class="torTopic" href="viewtopic.php?t=112">В разделе PS4 новые помощники</a></td><td></td></tr>
<tr><td colspan="5">Прилеплены</td></tr>
<tr class="hl-tr"><td><img src="https://static.example/templates/v1/images/folder_sticky.gif"></td>
<td><a class="torTopic" href="viewtopic.php?t=222">[PS4] ShadPS4 — эмулятор Playstation 4</a></td>
<td><a class="f-dl" href="dl.php?t=222">1.34 GB ↓</a></td></tr>
<tr class="hl-tr"><td><img src="https://static.example/templates/v1/images/folder_dl.gif"></td>
<td><a class="torTopic" href="viewtopic.php?t=555">[PS4] Above Section Topic</a></td>
<td><a class="f-dl" href="dl.php?t=555">2 GB ↓</a></td></tr>
<tr><td colspan="5">Темы</td></tr>
<tr class="hl-tr"><td><img src="https://static.example/templates/v1/images/folder_dl.gif"></td>
<td><a class="torTopic" href="viewtopic.php?t=333">[PS4] Absolum [EUR] [Multi+RUS] [1.01]</a></td>
<td><a class="f-dl" href="dl.php?t=333">3.64 GB ↓</a></td></tr>
<tr class="hl-tr"><td><img src="https://static.example/templates/v1/images/folder_sticky.gif"></td>
<td><a class="torTopic" href="viewtopic.php?t=444">[PS4 homebrew] Pinned Tool</a></td>
<td><a class="f-dl" href="dl.php?t=444">6.3 MB ↓</a></td></tr>
</table></body></html>
"""


def _stub_fetch(monkeypatch, html):
    from types import SimpleNamespace

    monkeypatch.setattr(catalog, "fetch", lambda _site, _url: SimpleNamespace(text=html))


def test_parse_listing_excludes_rules_pinned_and_announcements(monkeypatch):
    _stub_fetch(monkeypatch, FORUM_HTML)

    items, excluded = catalog.parse_listing_detailed(FORUM_SITE, 1)

    # Only the real topic under "Темы" survives, even though the pinned
    # emulator/tool rows carry a torrent size (require_size cannot tell
    # them apart from games).
    assert items == [("333", "[PS4] Absolum [EUR] [Multi+RUS] [1.01]", "3.64 GB")]
    assert excluded == ["111", "112", "222", "555", "444"]


def test_parse_listing_without_section_row_still_excludes_pinned_icons(monkeypatch):
    _stub_fetch(monkeypatch, """
    <html><body><table>
    <tr class="hl-tr"><td><img src="/images/folder_sticky.gif"></td>
    <td><a class="torTopic" href="viewtopic.php?t=222">[PS4] ShadPS4 — эмулятор</a></td>
    <td><a class="f-dl" href="dl.php?t=222">1.34 GB ↓</a></td></tr>
    <tr class="hl-tr"><td><img src="/images/folder_dl.gif"></td>
    <td><a class="torTopic" href="viewtopic.php?t=333">[PS4] Absolum</a></td>
    <td><a class="f-dl" href="dl.php?t=333">3.64 GB ↓</a></td></tr>
    </table></body></html>
    """)

    items, excluded = catalog.parse_listing_detailed(FORUM_SITE, 2)

    assert [iid for iid, _t, _s in items] == ["333"]
    assert excluded == ["222"]


def test_fetch_listing_purges_previously_indexed_pinned_rows(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    store.update_index("example", [("222", "[PS4] ShadPS4 — эмулятор", "1.34 GB"),
                                    ("333", "[PS4] Absolum", "3.64 GB")])
    store.save_meta("example", "222", {}, [], "", "")
    store.enqueue("example", "222", "topic")
    patch_everywhere(monkeypatch, "parse_listing_detailed",
                     lambda _site, _page: ([("333", "[PS4] Absolum", "3.64 GB")], ["222"]))
    monkeypatch.setattr(refresh_worker, "schedule_items", lambda *_args: None)

    _items, error = refresh_worker.fetch_listing(
        "example", {"id": "example"}, 1, {"enrichment_batch": 1}, "latest", "latest_at"
    )

    assert error == ""
    assert list(store.load_index("example")) == ["333"]
    assert store.load_meta("example") == {}
    assert store.job_exists("example", "222", "topic") is False


def test_schedule_items_enqueues_official_name_for_known_cusa(monkeypatch, tmp_path):
    import official_names

    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    patch_everywhere(monkeypatch, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(official_names, "OFFICIAL_DIR", str(tmp_path / "official"))
    store.save_meta("example", "333", {}, ["CUSA53342"], "", "")
    config = {"enrichment_batch": 10, "topic_seconds": 86400, "cover_seconds": 86400}

    refresh_worker.schedule_items("example", {}, [("333", "Game", "1 GB")], config)

    job = store.claim_job()
    assert job is not None and job["kind"] == "official" and job["iid"] == "333"

    # Once the name (or a known-none) is cached, no more official jobs.
    official_names._store_name("CUSA53342", "")
    refresh_worker.schedule_items("example", {}, [("333", "Game", "1 GB")], config)
    assert store.claim_job() is None


def test_schedule_items_enqueues_official_when_github_list_has_name(monkeypatch, tmp_path):
    import official_names

    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    patch_everywhere(monkeypatch, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(official_names, "OFFICIAL_DIR", str(tmp_path / "official"))
    store.save_meta("example", "333", {}, ["CUSA02010"], "", "")
    # Previously asked everywhere with no name...
    official_names._store_name("CUSA02010", "")
    # ...but the cached GitHub list names it now.
    directory = tmp_path / "official"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / official_names.GITHUB_CACHE_NAME).write_text(
        "titleId\tconceptId\tname\nCUSA02010_00\t1\tDying Light\n", encoding="utf-8")
    config = {"enrichment_batch": 10, "topic_seconds": 86400, "cover_seconds": 86400}

    refresh_worker.schedule_items("example", {}, [("333", "Game", "1 GB")], config)

    job = store.claim_job()
    assert job is not None and job["kind"] == "official" and job["iid"] == "333"


def test_run_job_official_kind_resolves_name(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    monkeypatch.setitem(core.SITES, "example", {"id": "example"})
    seen = []
    monkeypatch.setattr(refresh_worker.topics_mod, "resolve_official_name",
                        lambda name, iid: seen.append((name, iid)) or "Absolum")
    store.enqueue("example", "333", "official")

    refresh_worker.run_job(store.claim_job())

    assert seen == [("example", "333")]
    assert store.job_exists("example", "333", "official") is False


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
