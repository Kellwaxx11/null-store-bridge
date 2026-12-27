from helpers import patch_everywhere
import os

os.environ.setdefault("SECRET_PREFIX", "pytest")
os.environ.setdefault("COVER_DIR", "/tmp/null-store-auth-tests")

import app
from storage import BridgeStore
import core


def test_cookie_settings_page_is_available_and_does_not_render_saved_values(monkeypatch, tmp_path):
    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    response = app.app.test_client().get(f"{core.PREFIX}/auth/")

    assert response.status_code == 200
    assert b"cf_clearance" in response.data
    assert b"bb_session" in response.data
    assert b"type=\"password\"" in response.data
    assert b"Save cookies and test connection" in response.data


def test_cookie_settings_save_verifies_source_and_sets_auth_status(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    patch_everywhere(monkeypatch, "save_cookies", lambda *_args: 456.0)
    monkeypatch.setattr(core.UPSTREAM, "reset_sessions", lambda: None)
    monkeypatch.setattr(core.UPSTREAM, "fetch", lambda *_args: object())
    client = app.app.test_client()

    response = client.post(
        f"{core.PREFIX}/auth/",
        data={"cf_clearance": "private-clearance", "bb_session": "private-session"},
    )

    assert response.status_code == 200
    assert b"Cookies saved. RuTracker connection verified." in response.data
    assert b"private-clearance" not in response.data
    assert b"private-session" not in response.data
    assert store.get_state("rt")["auth_ok"] is True


def test_status_endpoint_exposes_auth_warning_without_cookie_values(monkeypatch, tmp_path):
    store = BridgeStore(str(tmp_path))
    store.update_state("rt", auth_ok=False, last_job_error="upstream returned 403")
    patch_everywhere(monkeypatch, "store", store)

    response = app.app.test_client().get(f"{core.PREFIX}/status/")
    data = response.get_json()["sources"][0]

    assert data["auth_required"] is True
    assert data["last_error"] == "upstream returned 403"
    assert "cookies" not in str(data).lower()
