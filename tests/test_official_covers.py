import os
from types import SimpleNamespace

os.environ.setdefault("COVER_DIR", "/tmp/null-store-official-cover-tests")

from helpers import patch_everywhere
from src import app
from src import catalog
from src import media
from src import official_names
from src import refresh_worker
from src.storage import BridgeStore

ICON_WEBP = b"RIFF\x04\x00\x00\x00WEBPOFFICIAL"
ICON_PNG = b"\x89PNGOFFICIAL"
WEBSITE = b"WEBSITEIMAGE"
CUSA = "CUSA53342"

ORBIS_PAGE = ('<html><body><img src="https://cdn.orbispatches.com/titles/'
              'CUSA53342_ABCDEF/icon0.webp"></body></html>')
SONY_JSON = ('{"name":"Absolum","images":[{"type":10,'
             '"url":"https://vulcan.dl.playstation.net/img/icon.png"}]}')


class FakeUpstream:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def fetch(self, site, url, referer=None, headers=None):
        self.calls.append(url)
        for needle, response in self.routes.items():
            if needle in url:
                if response is None:
                    raise RuntimeError("unreachable")
                return response
        raise RuntimeError(f"unexpected fetch: {url}")


def _text(body):
    return SimpleNamespace(status_code=200, text=body, content=b"",
                           headers={"content-type": "text/html"})


def _bytes(data, ctype="image/webp"):
    return SimpleNamespace(status_code=200, text="", content=data,
                           headers={"content-type": ctype})


def _setup(monkeypatch, tmp_path, routes):
    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    patch_everywhere(monkeypatch, "COVER_DIR", str(tmp_path))
    monkeypatch.setattr(official_names, "OFFICIAL_DIR", str(tmp_path / "official"))
    fake = FakeUpstream(routes)
    monkeypatch.setattr(media, "UPSTREAM", fake)
    return store, fake


def _seed_meta(store, iid):
    store.save_meta("rt", iid, {}, [CUSA], "", "")


def _no_website(monkeypatch):
    def boom(*_args):
        raise AssertionError("website cover must not be downloaded")

    monkeypatch.setattr(media, "download_cover", boom)


def _fake_website(monkeypatch):
    def fake_download(name, site, iid, base):
        path = base + ".jpg"
        with open(path, "wb") as fh:
            fh.write(WEBSITE)
        return path

    monkeypatch.setattr(media, "download_cover", fake_download)


def test_get_cover_prefers_orbispatches_icon(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {
        "cdn.orbispatches.com": _bytes(ICON_WEBP),
        "orbispatches.com": _text(ORBIS_PAGE),
    })
    _seed_meta(store, "333")
    _no_website(monkeypatch)

    path = media.get_cover("rt", {}, "333")

    assert path.endswith(".webp")
    with open(path, "rb") as fh:
        assert fh.read() == ICON_WEBP
    assert media.cover_file(media.cover_base("rt", "333")) == path


def test_get_cover_reuses_per_cusa_official_cache(monkeypatch, tmp_path):
    store, fake = _setup(monkeypatch, tmp_path, {
        "cdn.orbispatches.com": _bytes(ICON_WEBP),
        "orbispatches.com": _text(ORBIS_PAGE),
    })
    _seed_meta(store, "333")
    _seed_meta(store, "444")
    _no_website(monkeypatch)
    media.get_cover("rt", {}, "333")

    fake.routes = {}
    fake.calls.clear()
    path = media.get_cover("rt", {}, "444")

    assert fake.calls == []  # served from the per-CUSA cache, no network
    with open(path, "rb") as fh:
        assert fh.read() == ICON_WEBP


def test_get_cover_falls_back_to_sony_icon(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {
        "vulcan.dl.playstation.net": _bytes(ICON_PNG, "image/png"),
        "store.playstation.com": _text(SONY_JSON),
        "orbispatches.com": _text("<html><head><title>X</title></head></html>"),
    })
    _seed_meta(store, "333")
    _no_website(monkeypatch)

    path = media.get_cover("rt", {}, "333")

    assert path.endswith(".png")
    with open(path, "rb") as fh:
        assert fh.read() == ICON_PNG


def test_get_cover_website_cover_is_last_resort(monkeypatch, tmp_path):
    store, fake = _setup(monkeypatch, tmp_path, {
        "store.playstation.com": _text("{}"),
        "orbispatches.com": _text("<html></html>"),
    })
    _seed_meta(store, "333")
    _fake_website(monkeypatch)

    path = media.get_cover("rt", {}, "333")

    assert path.endswith(".jpg")
    with open(path, "rb") as fh:
        assert fh.read() == WEBSITE
    # Official was asked once and answered "none": no retry while fresh.
    fake.calls.clear()
    fake.routes = {}
    assert media.get_cover("rt", {}, "333") == path
    assert fake.calls == []


def test_get_cover_official_upgrades_existing_website_cover(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {})
    _seed_meta(store, "333")
    base = media.cover_base("rt", "333")
    with open(base + ".jpg", "wb") as fh:
        fh.write(b"OLD-WEBSITE-COVER")
    covers_dir = tmp_path / "official-covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    (covers_dir / f"{CUSA}.webp").write_bytes(ICON_WEBP)
    _no_website(monkeypatch)

    path = media.get_cover("rt", {}, "333")

    assert path.endswith(".webp")
    assert not os.path.exists(base + ".jpg")
    with open(path, "rb") as fh:
        assert fh.read() == ICON_WEBP


def test_official_covers_disabled_uses_website(monkeypatch, tmp_path):
    monkeypatch.setenv("OFFICIAL_COVERS", "0")
    store, fake = _setup(monkeypatch, tmp_path, {
        "cdn.orbispatches.com": _bytes(ICON_WEBP),
        "orbispatches.com": _text(ORBIS_PAGE),
    })
    _seed_meta(store, "333")
    _fake_website(monkeypatch)

    assert media.official_cover_state("rt", "333") == ("none", None)
    path = media.get_cover("rt", {}, "333")
    assert path.endswith(".jpg")
    assert fake.calls == []


def test_schedule_enqueues_cover_until_slot_holds_official(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {})
    _seed_meta(store, "333")
    base = media.cover_base("example", "333")
    store.save_meta("example", "333", {}, [CUSA], "", "")
    with open(base + ".jpg", "wb") as fh:
        fh.write(WEBSITE)
    config = {"enrichment_batch": 10, "topic_seconds": 86400, "cover_seconds": 86400}
    site = {"cover": {"topic_url": "{base}/t/{id}"}}

    def finish_cover():
        store.finish_job({"site": "example", "iid": "333", "kind": "cover", "attempts": 0})

    def schedule():
        refresh_worker.schedule_items("example", site, [("333", "Game", "1 GB")], config)
        return store.job_exists("example", "333", "cover")

    # Fresh website cover, but official not attempted yet -> fetch official.
    assert schedule() is True
    finish_cover()
    # Official answered "none" recently -> leave the website cover alone.
    media._official_mark(CUSA, "none")
    assert schedule() is False
    # Official icon now cached, slot still holds the website image -> fetch.
    covers_dir = tmp_path / "official-covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    (covers_dir / f"{CUSA}.webp").write_bytes(ICON_WEBP)
    os.remove(covers_dir / f"{CUSA}.none")
    assert schedule() is True
    finish_cover()
    # Materialise the official icon into the slot; no more cover jobs.
    media.get_cover("example", site, "333")
    assert schedule() is False


def _seed_official_file(tmp_path, cusa=CUSA, data=ICON_WEBP, ext="webp"):
    covers_dir = tmp_path / "official-covers"
    covers_dir.mkdir(parents=True, exist_ok=True)
    (covers_dir / f"{cusa}.{ext}").write_bytes(data)


def test_pick_cover_member_prefers_official_ready_member(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {})
    store.save_meta("rt", "111", {}, ["CUSA00001"], "", "")
    store.save_meta("rt", "222", {}, [CUSA], "", "")
    for iid in ("111", "222"):
        with open(media.cover_base("rt", iid) + ".jpg", "wb") as fh:
            fh.write(WEBSITE)
    group = {"members": ["111", "222"]}

    assert catalog.pick_cover_member("rt", group) == "111"
    _seed_official_file(tmp_path)
    assert catalog.pick_cover_member("rt", group) == "222"


def test_img_route_upgrades_website_slot_when_official_ready(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {})
    _seed_meta(store, "333")
    base = media.cover_base("rt", "333")
    with open(base + ".jpg", "wb") as fh:
        fh.write(WEBSITE)
    _seed_official_file(tmp_path)

    response = app.app.test_client().get("/rt/img/333.jpg")

    assert response.status_code == 200
    assert response.data == ICON_WEBP
    assert response.mimetype == "image/webp"
    assert media.cover_file(base).endswith(".webp")
    assert not os.path.exists(base + ".jpg")


def test_img_route_enqueues_cover_when_official_not_attempted(monkeypatch, tmp_path):
    store, _fake = _setup(monkeypatch, tmp_path, {})
    _seed_meta(store, "333")
    base = media.cover_base("rt", "333")
    with open(base + ".jpg", "wb") as fh:
        fh.write(WEBSITE)

    response = app.app.test_client().get("/rt/img/333.jpg")

    assert response.status_code == 200
    assert response.data == WEBSITE
    assert store.job_exists("rt", "333", "cover") is True
