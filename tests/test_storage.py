import json
from concurrent.futures import ThreadPoolExecutor

from src.storage import BridgeStore


def test_every_connection_applies_concurrency_pragmas(tmp_path):
    store = BridgeStore(str(tmp_path))
    with store.connect() as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_json_migration_preserves_existing_index_and_metadata(tmp_path):
    (tmp_path / "_index_example.json").write_text(
        json.dumps({"42": ["Example Game", "1.25 GB"]}), encoding="utf-8"
    )
    (tmp_path / "_meta_example.json").write_text(
        json.dumps({"42": {"fields": {"Game version": "1.02"}, "description": "Details"}}),
        encoding="utf-8",
    )
    store = BridgeStore(str(tmp_path))

    store.migrate_json_once({"example": {}}, str(tmp_path))

    assert store.load_index("example") == {"42": ["Example Game", "1.25 GB", 0.0]}
    meta = store.load_meta("example")["42"]
    assert meta["fields"] == {"Game version": "1.02"}
    assert meta["description"] == "Details"
    assert meta["_updated_at"] == 0


def test_index_activity_stamps_listing_order_and_bumps_on_resight(tmp_path):
    store = BridgeStore(str(tmp_path))
    store.update_index(
        "example",
        [("200", "New Release", "1 GB"), ("100", "Old Bumped", "1 GB")],
        activity_at=2000,
    )
    index = store.load_index("example")
    assert index["200"][2] == 2000
    assert index["100"][2] == 2000 - 0.001

    # Re-sighting the old topic on the newest listing page bumps it above both.
    store.update_index("example", [("100", "Old Bumped", "1 GB")], activity_at=3000)
    index = store.load_index("example")
    assert index["100"][2] == 3000
    assert list(index) == ["100", "200"]


def test_delete_entries_removes_index_meta_and_jobs_for_site_only(tmp_path):
    store = BridgeStore(str(tmp_path))
    for site in ("example", "other"):
        store.update_index(site, [("222", "Pinned Tool", "1 GB"), ("333", "Game", "1 GB")])
        store.save_meta(site, "222", {}, [], "", "")
        store.enqueue(site, "222", "topic")

    assert store.delete_entries("example", ["222"]) == 1
    assert store.delete_entries("example", ["222"]) == 0

    assert list(store.load_index("example")) == ["333"]
    assert store.load_meta("example") == {}
    assert store.job_exists("example", "222", "topic") is False
    # Other sites are untouched.
    assert set(store.load_index("other")) == {"222", "333"}
    assert store.job_exists("other", "222", "topic") is True


def test_official_name_saved_preserved_and_migrated(tmp_path):
    import sqlite3

    # A pre-official_name database gains the column on open.
    path = tmp_path / "bridge.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE topic_meta (site TEXT NOT NULL, iid TEXT NOT NULL,"
            " fields_json TEXT NOT NULL DEFAULT '{}', cusa_json TEXT NOT NULL DEFAULT '[]',"
            " description TEXT NOT NULL DEFAULT '', topic_title TEXT NOT NULL DEFAULT '',"
            " updated_at REAL NOT NULL, PRIMARY KEY(site, iid))"
        )
        db.execute(
            "INSERT INTO topic_meta VALUES('example','42','{}','[\"CUSA53342\"]','','',1.0)"
        )
    store = BridgeStore(str(tmp_path))
    assert store.load_meta("example")["42"]["official_name"] == ""

    store.save_meta("example", "42", {"Genre": "Action"}, ["CUSA53342"], "", "",
                    official_name="Absolum")
    meta = store.load_meta("example")["42"]
    assert meta["official_name"] == "Absolum"
    assert store.get_meta("example", "42")["official_name"] == "Absolum"

    # A plain save (official_name=None) preserves the resolved name.
    store.save_meta("example", "42", {"Genre": "RPG"}, ["CUSA53342"], "", "")
    meta = store.load_meta("example")["42"]
    assert meta["official_name"] == "Absolum"
    assert meta["fields"] == {"Genre": "RPG"}


def test_metadata_saves_merge_fields_without_losing_description(tmp_path):
    first = BridgeStore(str(tmp_path))
    second = BridgeStore(str(tmp_path))
    first.save_meta("example", "42", {"Game version": "1.02"}, ["CUSA12345"], "", "")
    second.save_meta("example", "42", {"Region": "EUR"}, [], "Description", "Example")

    saved = first.load_meta("example")["42"]
    assert saved["fields"] == {"Game version": "1.02", "Region": "EUR"}
    assert saved["cusa"] == ["CUSA12345"]
    assert saved["description"] == "Description"
    assert saved["topic_title"] == "Example"


def test_refresh_jobs_are_claimed_and_retried_with_delay(tmp_path):
    store = BridgeStore(str(tmp_path))
    store.enqueue("example", "42", "topic")

    job = store.claim_job()
    assert job == {"site": "example", "iid": "42", "kind": "topic", "attempts": 0}
    assert store.claim_job() is None
    store.finish_job(job, "temporary upstream failure")
    assert store.job_exists("example", "42", "topic")
    store.enqueue("example", "42", "topic")
    assert store.claim_job() is None

    store.finish_job({**job, "attempts": 1})
    assert not store.job_exists("example", "42", "topic")


def test_source_refresh_state_is_persisted(tmp_path):
    store = BridgeStore(str(tmp_path))
    store.update_state("example", latest_success=123, deep_page=4)

    reopened = BridgeStore(str(tmp_path))
    assert reopened.get_state("example") == {"latest_success": 123, "deep_page": 4}


def test_concurrent_metadata_updates_do_not_drop_fields(tmp_path):
    stores = [BridgeStore(str(tmp_path)) for _ in range(4)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(
            lambda pair: pair[0].save_meta(
                "example", "42", {f"field-{pair[1]}": str(pair[1])}, [], "", ""
            ),
            zip(stores, range(4)),
        ))

    fields = stores[0].load_meta("example")["42"]["fields"]
    assert fields == {f"field-{i}": str(i) for i in range(4)}
