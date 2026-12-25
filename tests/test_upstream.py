from types import SimpleNamespace

from upstream import UpstreamFetcher


class FakeSession:
    def __init__(self):
        self.calls = []
        self.cookies = SimpleNamespace(jar=[])

    def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        return SimpleNamespace(status_code=200)

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        self.cookies.jar = [SimpleNamespace(name="session")]
        return SimpleNamespace(status_code=200)


def test_generic_login_preflights_form_and_uses_configured_success_cookie(monkeypatch):
    fetcher = UpstreamFetcher()
    state = SimpleNamespace(session=FakeSession(), valid_until=0)
    monkeypatch.setattr(fetcher, "_state", lambda _site: state)
    monkeypatch.setattr(fetcher, "_request", lambda call, *args, **kwargs: call(*args, **kwargs))
    site = {
        "id": "example",
        "base": "https://example.invalid",
        "cookies": {"clearance": "EXAMPLE_CLEARANCE"},
        "login": {
            "url": "{base}/login",
            "username_env": "EXAMPLE_USER",
            "password_env": "EXAMPLE_PASSWORD",
            "success_cookie": "session",
            "fields": {"user": "{username}", "password": "{password}"},
        },
    }
    monkeypatch.setenv("EXAMPLE_USER", "account")
    monkeypatch.setenv("EXAMPLE_PASSWORD", "password")
    monkeypatch.setenv("EXAMPLE_CLEARANCE", "opaque-cookie")

    assert fetcher._login(site, {}, state) is True
    assert [call[0] for call in state.session.calls] == ["get", "post"]
    assert state.session.calls[0][2]["headers"]["Cookie"] == "clearance=opaque-cookie"
    assert state.valid_until > 0
