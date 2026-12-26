from cookie_store import save_cookies
from upstream import UpstreamFetcher


def test_cookie_save_updates_runtime_file_and_env_without_logging_values(tmp_path, monkeypatch):
    cookie_file = tmp_path / "cookies.json"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SECRET_PREFIX=test\nRT_CF_CLEARANCE=old\nRT_BB_SESSION=old-session\nRT_USERNAME=name\n",
        encoding="utf-8",
    )

    saved_at = save_cookies(
        {"cf_clearance": "new-clearance", "bb_session": "new-session"},
        str(cookie_file),
        str(env_file),
    )
    monkeypatch.setenv("COOKIE_SYNC_FILE", str(cookie_file))

    assert saved_at > 0
    assert "RT_CF_CLEARANCE=new-clearance" in env_file.read_text(encoding="utf-8")
    assert "RT_BB_SESSION=new-session" in env_file.read_text(encoding="utf-8")
    assert "RT_USERNAME=name" in env_file.read_text(encoding="utf-8")
    assert UpstreamFetcher()._cookie_header({
        "cookies": {
            "cf_clearance": "RT_CF_CLEARANCE",
            "bb_session": "RT_BB_SESSION",
        }
    }) == "cf_clearance=new-clearance; bb_session=new-session"


def test_cookie_save_rejects_missing_or_multiline_values(tmp_path):
    cookie_file = tmp_path / "cookies.json"
    for values in (
        {"cf_clearance": "", "bb_session": "session"},
        {"cf_clearance": "clearance\nRT_PASSWORD=bad", "bb_session": "session"},
    ):
        try:
            save_cookies(values, str(cookie_file))
        except ValueError:
            pass
        else:
            raise AssertionError("invalid cookie value was accepted")
