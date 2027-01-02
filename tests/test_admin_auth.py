import base64

from src import app
from src import config as config_mod
from src import runtime_settings


def _client(monkeypatch, tmp_path, token=""):
    monkeypatch.setattr(config_mod, "DATA_DIR", str(tmp_path))
    runtime_settings.reset_cache()
    runtime_settings.clear_overrides()
    if token:
        runtime_settings.save_overrides({"ADMIN_TOKEN": token})
    return app.app.test_client()


def _basic(user, password):
    raw = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {raw}"}


def test_admin_routes_open_when_token_unset(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path)
    try:
        assert client.get("/settings/").status_code == 200
        assert client.get("/sites/").status_code == 200
        assert client.get("/health/").status_code == 200
    finally:
        runtime_settings.clear_overrides()
        runtime_settings.reset_cache()


def test_admin_routes_require_token_when_set(monkeypatch, tmp_path):
    client = _client(monkeypatch, tmp_path, token="s3cret")
    try:
        # Unauthenticated admin requests are rejected...
        response = client.get("/settings/")
        assert response.status_code == 401
        assert "Basic" in response.headers.get("WWW-Authenticate", "")
        assert client.get("/sites/").status_code == 401
        assert client.post("/settings/cache/clear-covers/",
                             data={"confirm": "0"}).status_code == 401

        # ...while non-admin routes stay open for the PS4 client.
        assert client.get("/health/").status_code == 200
        assert client.get("/status/").status_code == 200

        # HTTP Basic Auth: token as password (any user name) or as user name.
        assert client.get("/settings/", headers=_basic("user", "s3cret")).status_code == 200
        assert client.get("/settings/", headers=_basic("s3cret", "x")).status_code == 200
        assert client.get("/settings/", headers=_basic("user", "wrong")).status_code == 401

        # Bearer and header tokens.
        assert client.get("/sites/", headers={"Authorization": "Bearer s3cret"}).status_code == 200
        assert client.get("/sites/", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.get("/settings/", headers={"X-Admin-Token": "s3cret"}).status_code == 200

        # Form/query token fields.
        assert client.get("/settings/?admin_token=s3cret").status_code == 200
        response = client.post(
            "/settings/cache/clear-covers/",
            data={"admin_token": "s3cret", "confirm": "0"},
        )
        assert response.status_code == 303  # authorized; handler then refuses unconfirmed action
        response = client.post(
            "/settings/cache/clear-covers/",
            data={"admin_token": "wrong", "confirm": "0"},
        )
        assert response.status_code == 401
    finally:
        runtime_settings.clear_overrides()
        runtime_settings.reset_cache()
