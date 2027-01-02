import base64
import os

from helpers import patch_everywhere
from src import app
import src.config as config_mod
from src import core
from src import media
from src import official_names
from src import runtime_settings
from src import topics
from src.storage import BridgeStore


def _full_form(**changes):
    """Form data as the browser would submit it: current effective value
    for every editable field, plus the requested changes."""
    data = {}
    for spec in runtime_settings.SPECS:
        if not spec.get("editable", True):
            continue
        key = spec["name"]
        if spec.get("kind") == "password":
            data[key] = ""
        elif spec.get("kind") == "bool":
            default_on = spec.get("default") == "1"
            data[key] = "1" if runtime_settings.get_bool(key, default_on) else "0"
        else:
            default = spec.get("default", "")
            if key == "CUSTOM_SITES_FILE":
                default = os.path.join(config_mod.DATA_DIR, "_sites.json")
            data[key] = runtime_settings.get_str(key, default)
    data.update(changes)
    return data


def _setup_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(config_mod, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(config_mod, "DATA_DIR", str(tmp_path))
    runtime_settings.reset_cache()
    return app.app.test_client()


def test_runtime_settings_precedence_and_clear(monkeypatch, tmp_path):
    monkeypatch.setattr(config_mod, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(config_mod, "DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SEARCH_PER_PAGE", "61")
    monkeypatch.setattr(
        runtime_settings, "_BASE_ENV",
        {**runtime_settings._BASE_ENV, "SEARCH_PER_PAGE": "61"},
    )
    runtime_settings.reset_cache()
    try:
        assert runtime_settings.get_int("SEARCH_PER_PAGE", 60) == 61
        assert runtime_settings.raw_value("SEARCH_PER_PAGE", "60")[1] == "env"
        runtime_settings.save_overrides({"SEARCH_PER_PAGE": "62"})
        assert runtime_settings.get_int("SEARCH_PER_PAGE", 60) == 62
        assert runtime_settings.raw_value("SEARCH_PER_PAGE", "60")[1] == "override"
        assert (tmp_path / "runtime-settings.json").exists()
        runtime_settings.save_overrides({})
        assert runtime_settings.get_int("SEARCH_PER_PAGE", 60) == 61
    finally:
        runtime_settings.clear_overrides()
        runtime_settings.reset_cache()


def test_settings_page_shows_defaults_and_saves_only_changed(monkeypatch, tmp_path):
    client = _setup_settings(monkeypatch, tmp_path)
    try:
        page = client.get("/settings/")
        assert page.status_code == 200
        body = page.data.decode("utf-8")
        assert "SEARCH_PER_PAGE" in body
        assert "Default:" in body
        assert "Clear covers cache" in body
        assert "Update titles cache" in body

        response = client.post("/settings/save/", data=_full_form(SEARCH_PER_PAGE="61"))
        assert response.status_code == 303
        assert runtime_settings.load_overrides() == {"SEARCH_PER_PAGE": "61"}
        assert runtime_settings.get_int("SEARCH_PER_PAGE", 60) == 61
        assert app.SEARCH_PER_PAGE == 61

        # Secrets: set, never shown back, blank keeps, clear unsets.
        client.post("/settings/save/", data=_full_form(RT_CF_CLEARANCE="secret-value"))
        assert runtime_settings.get_str("RT_CF_CLEARANCE", "") == "secret-value"
        body = client.get("/settings/").data.decode("utf-8")
        assert "secret-value" not in body
        assert "leave blank to keep" in body
        client.post("/settings/save/", data=_full_form(clear_RT_CF_CLEARANCE="1"))
        assert runtime_settings.load_overrides()["RT_CF_CLEARANCE"] == ""

        # Clearing a numeric field removes its override.
        client.post("/settings/save/", data=_full_form(SEARCH_PER_PAGE=""))
        assert "SEARCH_PER_PAGE" not in runtime_settings.load_overrides()
    finally:
        runtime_settings.clear_overrides()
        runtime_settings.reset_cache()


def test_settings_save_rejects_invalid_number_without_writing(monkeypatch, tmp_path):
    client = _setup_settings(monkeypatch, tmp_path)
    try:
        response = client.post("/settings/save/", data=_full_form(SEARCH_PER_PAGE="abc"))
        assert response.status_code == 303
        assert "SEARCH_PER_PAGE" in response.headers["Location"]
        assert runtime_settings.load_overrides() == {}
    finally:
        runtime_settings.clear_overrides()
        runtime_settings.reset_cache()


def test_admin_token_secret_survives_unrelated_settings_save(monkeypatch, tmp_path):
    client = _setup_settings(monkeypatch, tmp_path)
    try:
        # ADMIN_TOKEN is a password-kind secret like RT_CF_CLEARANCE.
        assert runtime_settings.SPEC_BY_NAME["ADMIN_TOKEN"]["kind"] == "password"
        runtime_settings.save_overrides({"ADMIN_TOKEN": "admin-secret"})
        auth = {"Authorization": "Basic " + base64.b64encode(b"user:admin-secret").decode()}

        page = client.get("/settings/", headers=auth)
        assert page.status_code == 200
        body = page.data.decode("utf-8")
        assert "admin-secret" not in body
        assert "leave blank to keep" in body

        # Saving unrelated settings submits ADMIN_TOKEN blank (as the
        # browser form does); the saved token must survive untouched.
        response = client.post(
            "/settings/save/", data=_full_form(SEARCH_PER_PAGE="61"), headers=auth)
        assert response.status_code == 303
        assert runtime_settings.get_str("ADMIN_TOKEN", "") == "admin-secret"
        assert runtime_settings.load_overrides() == {
            "ADMIN_TOKEN": "admin-secret", "SEARCH_PER_PAGE": "61"}
        assert client.get("/settings/").status_code == 401
        assert client.get("/settings/", headers=auth).status_code == 200
    finally:
        runtime_settings.clear_overrides()
        runtime_settings.reset_cache()


def _seed_cache_world(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    patch_everywhere(monkeypatch, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(config_mod, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(config_mod, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(official_names, "OFFICIAL_DIR", str(tmp_path / "official"))
    monkeypatch.setitem(core.SITES, "rt", {"id": "rt", "label": "RuTracker", "cover": True})
    runtime_settings.reset_cache()
    store.update_index("rt", [("111", "[PS4] Game One [USA] [1.01]", "1 GB"),
                              ("222", "[PS4] Game Two [EUR] [1.02]", "2 GB"),
                              ("333", "[PS4] Game Three [JPN] [1.03]", "3 GB")])
    store.save_meta("rt", "111", {}, ["CUSA11111"], "", "", official_name="Game One")
    store.save_meta("rt", "222", {}, ["CUSA22222"], "", "", official_name="Game Two")
    return store


def test_cache_actions_clear_update_and_queue(monkeypatch, tmp_path):
    store = _seed_cache_world(monkeypatch, tmp_path)
    client = app.app.test_client()
    official_dir = tmp_path / "official"
    official_dir.mkdir(parents=True, exist_ok=True)
    (official_dir / "CUSA11111.txt").write_text("Game One", encoding="utf-8")
    (official_dir / "CUSA22222.txt").write_text("", encoding="utf-8")
    (official_dir / official_names.GITHUB_CACHE_NAME).write_text("titleId\tname\n", encoding="utf-8")
    official_names._GH_MEMO.update(mtime=1, names={"CUSA11111": "Game One"})

    def seed_covers():
        for iid, ext in (("111", "jpg"), ("222", "webp")):
            path = media.cover_base("rt", iid) + f".{ext}"
            with open(path, "wb") as fh:
                fh.write(b"cover-" + iid.encode())
        covers = tmp_path / "official-covers"
        covers.mkdir(parents=True, exist_ok=True)
        (covers / "CUSA11111.webp").write_bytes(b"official")
        (covers / "CUSA22222.none").write_bytes(b"")

    def cover_files():
        return sorted(p.name for p in tmp_path.glob("rt_*"))

    # Clear titles: files + stored names gone, official jobs queued.
    seed_covers()
    response = client.post("/settings/cache/clear-titles/", data={"confirm": "1"})
    assert response.status_code == 303
    assert not (official_dir / "CUSA11111.txt").exists()
    assert not (official_dir / official_names.GITHUB_CACHE_NAME).exists()
    assert official_names._GH_MEMO == {}
    assert store.get_meta("rt", "111")["official_name"] == ""
    assert store.job_exists("rt", "111", "official") is True
    assert store.job_exists("rt", "333", "official") is False  # no CUSA known

    # Re-seed, then update covers: official cache gone, slots kept.
    (official_dir / "CUSA11111.txt").write_text("Game One", encoding="utf-8")
    store.save_meta("rt", "111", {}, ["CUSA11111"], "", "", official_name="Game One")
    seed_covers()
    response = client.post("/settings/cache/update-covers/", data={"confirm": "1"})
    assert response.status_code == 303
    assert sorted(p.name for p in (tmp_path / "official-covers").iterdir()) == []
    assert cover_files() == ["rt_111.jpg", "rt_222.webp"]
    assert store.job_exists("rt", "333", "cover") is True

    # Clear covers: everything gone.
    seed_covers()
    response = client.post("/settings/cache/clear-covers/", data={"confirm": "1"})
    assert response.status_code == 303
    assert cover_files() == []
    assert sorted(p.name for p in (tmp_path / "official-covers").iterdir()) == []

    # Update titles: stored names kept for display, jobs queued.
    client.post("/settings/cache/update-titles/", data={"confirm": "1"})
    assert store.get_meta("rt", "111")["official_name"] == "Game One"
    assert store.job_exists("rt", "222", "official") is True
    runtime_settings.reset_cache()


def test_update_titles_reresolve_preserves_stored_name_when_none_found(monkeypatch, tmp_path):
    store = _seed_cache_world(monkeypatch, tmp_path)
    monkeypatch.setattr(official_names, "cached_name", lambda _c: (False, ""))
    monkeypatch.setattr(official_names, "resolve_for", lambda _c: "")

    assert topics.resolve_official_name("rt", "111") == "Game One"
    assert store.get_meta("rt", "111")["official_name"] == "Game One"

    monkeypatch.setattr(official_names, "resolve_for", lambda _c: "Game One HD")
    assert topics.resolve_official_name("rt", "111") == "Game One HD"
    assert store.get_meta("rt", "111")["official_name"] == "Game One HD"
