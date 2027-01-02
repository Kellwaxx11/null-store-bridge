import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time

os.environ.setdefault("SECRET_PREFIX", "pytest")
os.environ.setdefault("COVER_DIR", "/tmp/null-store-magnet-tests")

from src import magnet
import pytest
import src.upstream as upstream_mod
from helpers import patch_everywhere


INFO_HASH = bytes.fromhex("0123456789abcdef0123456789abcdef01234567")


def sample_info():
    return magnet.bencode({
        b"length": 12345,
        b"name": b"Example Game",
        b"piece length": 262144,
        b"pieces": b"\x11" * 20,
    })


def _read_exact(conn, count):
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = conn.recv(remaining)
        if not chunk:
            raise ConnectionError("closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def test_parse_magnet_hex_trackers_name_and_peer_hint():
    uri = (
        "magnet:?xt=urn:btih:0123456789ABCDEF0123456789abcdef01234567"
        "&dn=Example%20Game"
        "&tr=udp%3A%2F%2Ftracker.example%3A1337%2Fannounce"
        "&tr=https%3A%2F%2Ftracker.example%2Fannounce"
        "&x.pe=127.0.0.1:6881"
    )
    parsed = magnet.parse_magnet(uri)
    assert parsed["info_hash"] == INFO_HASH.hex()
    assert parsed["name"] == "Example Game"
    assert parsed["trackers"] == [
        "udp://tracker.example:1337/announce",
        "https://tracker.example/announce",
    ]
    assert parsed["peers"] == [("127.0.0.1", 6881)]


def test_parse_magnet_base32_infohash():
    encoded = base64.b32encode(INFO_HASH).decode("ascii")
    parsed = magnet.parse_magnet(f"magnet:?xt=urn:btih:{encoded}")
    assert parsed["info_hash"] == INFO_HASH.hex()


def test_parse_magnet_rejects_missing_infohash():
    with pytest.raises(magnet.MagnetError):
        magnet.parse_magnet("magnet:?dn=Example")


def test_bencode_dict_sorts_by_raw_key_bytes():
    assert magnet.bencode({b"info": 1, b"announce": 2}) == b"d8:announcei2e4:infoi1ee"


def test_build_torrent_wraps_verified_info():
    info = sample_info()
    torrent = magnet.build_torrent(
        info,
        ["udp://tracker.example:1337/announce", "https://tracker.example/announce"],
        "Example Game",
    )
    doc, _ = magnet.bdecode(torrent)
    assert doc[b"announce"] == b"udp://tracker.example:1337/announce"
    assert doc[b"announce-list"] == [
        [b"udp://tracker.example:1337/announce"],
        [b"https://tracker.example/announce"],
    ]
    assert doc[b"info"] == info
    assert torrent.index(b"8:announce") < torrent.index(b"4:info")


def test_rt_site_is_magnet_only_without_account_login():
    with open(os.path.join(os.path.dirname(__file__), "..", "sites.json"), encoding="utf-8") as handle:
        sites = json.load(handle)
    rt = sites["rt"]
    assert rt["magnet_only"] is True
    # Only an optional Cloudflare clearance cookie; no account login/session.
    assert rt["cookies"] == {"cf_clearance": "RT_CF_CLEARANCE"}
    assert rt["user_agent_env"] == "RT_UA"
    assert "login" not in rt
    assert "bb_session" not in json.dumps(rt)
    assert "download_url" not in rt
    assert rt["topic"]["magnet"]
    assert rt["auto_fetch"]["latest_interval_seconds"] == 300


def test_upstream_sends_no_cookie_header(monkeypatch):
    seen = {}

    class Response:
        status_code = 200
        content = b"ok"
        text = "ok"

    def fake_get(url, **kwargs):
        seen["url"] = url
        seen["headers"] = kwargs.get("headers") or {}
        return Response()

    monkeypatch.setattr(upstream_mod.cr, "get", fake_get)
    monkeypatch.delenv("RT_BB_SESSION", raising=False)
    monkeypatch.delenv("RT_CF_CLEARANCE", raising=False)
    site = {"id": "rt", "base": "https://example.invalid", "magnet_only": True}
    upstream_mod.UpstreamFetcher().fetch(site, "https://example.invalid/topic")
    assert "Cookie" not in seen["headers"]


def test_upstream_sends_optional_clearance_cookie_and_ua(monkeypatch):
    seen = {}

    class Response:
        status_code = 200
        content = b"ok"
        text = "ok"

    def fake_get(url, **kwargs):
        seen["headers"] = kwargs.get("headers") or {}
        seen["impersonate"] = kwargs.get("impersonate")
        return Response()

    monkeypatch.setattr(upstream_mod.cr, "get", fake_get)
    monkeypatch.setenv("RT_CF_CLEARANCE", "clearance-value")
    monkeypatch.setenv("RT_UA", "BrowserUA/1.0")
    monkeypatch.setenv("RT_IMPERSONATE", "firefox153")
    site = {
        "id": "rt",
        "base": "https://example.invalid",
        "cookies": {"cf_clearance": "RT_CF_CLEARANCE"},
        "user_agent_env": "RT_UA",
        "impersonate_env": "RT_IMPERSONATE",
    }
    upstream_mod.UpstreamFetcher().fetch(site, "https://example.invalid/topic")
    assert seen["headers"]["Cookie"] == "cf_clearance=clearance-value"
    assert seen["headers"]["User-Agent"] == "BrowserUA/1.0"
    assert seen["impersonate"] == "firefox153"


def test_udp_tracker_announce_packet_shape():
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(5)
    port = server.getsockname()[1]
    captured = {}

    def serve():
        try:
            data, addr = server.recvfrom(2048)
            _conn, action, tid = struct.unpack("!QII", data[:16])
            assert action == 0
            server.sendto(struct.pack("!IIQ", 0, tid, 0x1122334455667788), addr)
            data, addr = server.recvfrom(2048)
            captured["announce"] = data
            _conn, action, tid = struct.unpack("!QII", data[:16])
            assert action == 1
            peer = socket.inet_aton("127.0.0.1") + struct.pack("!H", 6882)
            server.sendto(struct.pack("!IIIII", 1, tid, 1800, 2, 3) + peer, addr)
        except Exception as exc:  # surfaced via captured error below
            captured["error"] = exc

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        peers = magnet._udp_tracker_peers(
            f"udp://127.0.0.1:{port}/announce", INFO_HASH, time.time() + 5
        )
    finally:
        thread.join(timeout=5)
        server.close()
    assert "error" not in captured
    assert peers == [("127.0.0.1", 6882)]
    packet = captured["announce"]
    assert len(packet) == 98
    assert packet[16:36] == INFO_HASH
    downloaded, left, uploaded, event, ip, key, numwant, listen_port = struct.unpack(
        "!QQQIIIiH", packet[56:98]
    )
    assert (downloaded, left, uploaded, event, ip, numwant, listen_port) == (
        0, 1, 0, 2, 0, -1, 6881,
    )


class FakePeer:
    """Minimal BEP 9 peer serving one small info dictionary."""

    def __init__(self, info_hash, info_bytes):
        self.info_hash = info_hash
        self.info_bytes = info_bytes
        self.error = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def _serve(self):
        try:
            self.sock.settimeout(5)
            conn, _addr = self.sock.accept()
            conn.settimeout(5)
            with conn:
                handshake = _read_exact(conn, 68)
                assert handshake[:20] == b"\x13BitTorrent protocol"
                assert handshake[25] & 0x10  # BEP 10 bit from client
                assert handshake[28:48] == self.info_hash
                reserved = bytearray(8)
                reserved[5] = 0x10
                conn.sendall(
                    b"\x13BitTorrent protocol" + bytes(reserved)
                    + self.info_hash + b"-FA0001-123456789012"
                )
                ext = magnet.bencode({
                    b"m": {b"ut_metadata": 1},
                    b"metadata_size": len(self.info_bytes),
                })
                payload = bytes([20, 0]) + ext
                conn.sendall(struct.pack("!I", len(payload)) + payload)
                pieces = (len(self.info_bytes) + magnet.PIECE_SIZE - 1) // magnet.PIECE_SIZE
                answered = 0
                while answered < pieces:
                    length = struct.unpack("!I", _read_exact(conn, 4))[0]
                    message = _read_exact(conn, length)
                    if message[0] == 20 and message[1] == 0:
                        continue  # client's own extension handshake
                    assert message[0] == 20 and message[1] == 1
                    answered += 1
                    header, _ = magnet.bdecode(message[2:])
                    piece = header[b"piece"]
                    start = piece * magnet.PIECE_SIZE
                    chunk = self.info_bytes[start:start + magnet.PIECE_SIZE]
                    reply_header = magnet.bencode({
                        b"msg_type": 1,
                        b"piece": piece,
                        b"total_size": len(self.info_bytes),
                    })
                    reply = bytes([20, 1]) + reply_header + chunk
                    conn.sendall(struct.pack("!I", len(reply)) + reply)
        except Exception as exc:
            self.error = exc
        finally:
            self.sock.close()

    def join(self):
        self.thread.join(timeout=5)
        assert self.error is None, repr(self.error)


def test_peer_metadata_roundtrip():
    info = sample_info()
    info_hash = hashlib.sha1(info).digest()
    peer = FakePeer(info_hash, info).start()
    try:
        received = magnet._peer_metadata(
            "127.0.0.1", peer.port, info_hash, time.time() + 5
        )
    finally:
        peer.join()
    assert received == info


def test_resolve_magnet_via_peer_hint(monkeypatch):
    info = sample_info()
    info_hash = hashlib.sha1(info).digest()
    peer = FakePeer(info_hash, info).start()
    monkeypatch.setattr(magnet, "_dht_get_peers", lambda *_args: [])
    uri = (
        f"magnet:?xt=urn:btih:{info_hash.hex()}&dn=Example%20Game"
        f"&x.pe=127.0.0.1:{peer.port}"
    )
    try:
        torrent = magnet.resolve_magnet(uri, timeout=5)
    finally:
        peer.join()
    doc, _ = magnet.bdecode(torrent)
    assert doc[b"info"] == info


def test_download_route_resolves_magnet_without_download_url(monkeypatch, tmp_path):
    from src import app
    from src import core
    from src import media
    from src.storage import BridgeStore

    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    monkeypatch.setattr(media, "TORRENT_DIR", str(tmp_path / "torrents"))
    patch_everywhere(
        monkeypatch,
        "resolve_torrent",
        lambda _name, _site, _iid: b"d8:announce3:foo4:infodee",
    )
    client = app.app.test_client()
    response = client.get(f"{core.PREFIX}/rt/dl/6671437.torrent")
    assert response.status_code == 200
    assert response.data.startswith(b"d8:announce")
    assert "application/x-bittorrent" in response.content_type


def test_magnet_endpoint_reads_guest_topic_link(monkeypatch, tmp_path):
    from src import app
    from src import core
    from src import media
    from src.storage import BridgeStore

    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    monkeypatch.setattr(media, "TORRENT_DIR", str(tmp_path / "torrents"))
    monkeypatch.setattr(media, "MAGNET_CACHE", {})
    magnet_uri = f"magnet:?xt=urn:btih:{INFO_HASH.hex()}&tr=udp://tracker.example/announce"
    html = f'<html><body><a class="magnet-link" href="{magnet_uri}">magnet</a></body></html>'
    patch_everywhere(
        monkeypatch,
        "topic_page",
        lambda _site, _url, refresh=False: html,
    )
    client = app.app.test_client()
    response = client.get(f"{core.PREFIX}/rt/t/6671437/magnet/")
    assert response.status_code == 200
    assert response.get_json()["magnet"] == magnet_uri


def test_game_page_links_magnet_directly_for_magnet_only_source(monkeypatch, tmp_path):
    from src import app
    from src import core
    from src import media
    from src.storage import BridgeStore

    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    monkeypatch.setattr(media, "TORRENT_DIR", str(tmp_path / "torrents"))
    monkeypatch.setattr(media, "MAGNET_CACHE", {})
    magnet_uri = f"magnet:?xt=urn:btih:{INFO_HASH.hex()}&tr=udp://tracker.example/announce"
    patch_everywhere(
        monkeypatch,
        "topic_info",
        lambda _name, _site, _iid: {
            "title": "Example Game", "fields": [], "desc": "", "magnet": magnet_uri,
        },
    )
    client = app.app.test_client()
    response = client.get(f"{core.PREFIX}/rt/t/6671437/")
    assert response.status_code == 200
    # NULL_store parses this anchor directly; & is HTML-escaped as &amp;.
    assert b'href="magnet:?xt=urn:btih:' + INFO_HASH.hex().encode() in response.data
    assert b"Download magnet" in response.data
    assert f"{core.PREFIX}/rt/dl/6671437.torrent".encode() not in response.data


def test_game_page_falls_back_to_dl_torrent_when_magnet_unknown(monkeypatch, tmp_path):
    from src import app
    from src import core
    from src import media
    from src.storage import BridgeStore

    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    monkeypatch.setattr(media, "TORRENT_DIR", str(tmp_path / "torrents"))
    monkeypatch.setattr(media, "MAGNET_CACHE", {})
    patch_everywhere(
        monkeypatch,
        "topic_info",
        lambda _name, _site, _iid: {"title": "Example Game", "fields": [], "desc": ""},
    )
    client = app.app.test_client()
    response = client.get(f"{core.PREFIX}/rt/t/6671437/")
    assert response.status_code == 200
    assert f'href="{core.PREFIX}/rt/dl/6671437.torrent"'.encode() in response.data
    assert b'href="magnet:' not in response.data


def test_topic_magnet_handles_uppercase_scheme_and_entities(monkeypatch):
    from src import media

    html = (
        f"<html><body><a class='magnet-link' "
        f"href='MAGNET:?xt=urn:btih:{INFO_HASH.hex()}&amp;tr=udp%3A%2F%2Ftracker.example%2Fannounce'>"
        "Скачать по magnet-ссылке</a></body></html>"
    )
    monkeypatch.setattr(media, "topic_page", lambda _site, _url, refresh=False: html)
    site = {"base": "https://example.invalid/forum", "topic": {"url": "{base}/viewtopic.php?t={id}"}}
    assert media.topic_magnet(site, "42") == (
        f"magnet:?xt=urn:btih:{INFO_HASH.hex()}&tr=udp%3A%2F%2Ftracker.example%2Fannounce"
    )


def test_topic_magnet_regex_fallback_without_anchor(monkeypatch):
    from src import media

    html = (
        f'<html><body><div data-x="magnet:?xt=urn:btih:{INFO_HASH.hex()}'
        '&amp;dn=Game"></div></body></html>'
    )
    monkeypatch.setattr(media, "topic_page", lambda _site, _url, refresh=False: html)
    site = {"base": "https://example.invalid/forum", "topic": {"url": "{base}/viewtopic.php?t={id}"}}
    assert media.topic_magnet(site, "42") == (
        f"magnet:?xt=urn:btih:{INFO_HASH.hex()}&dn=Game"
    )


def test_refresh_now_cooldown_is_configurable(monkeypatch, tmp_path):
    from src import app
    from src import core
    from src.storage import BridgeStore

    store = BridgeStore(str(tmp_path))
    patch_everywhere(monkeypatch, "store", store)
    client = app.app.test_client()

    monkeypatch.setattr(app, "REFRESH_NOW_COOLDOWN_SECONDS", 3600)
    first = client.post(f"{core.PREFIX}/rt/refresh-now/")
    assert first.status_code == 303
    state = store.get_state("rt")
    assert state["latest_at"] == 0
    assert state["manual_refresh"] > 0

    second = client.post(f"{core.PREFIX}/rt/refresh-now/")
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) > 0

    monkeypatch.setattr(app, "REFRESH_NOW_COOLDOWN_SECONDS", 0)
    third = client.post(f"{core.PREFIX}/rt/refresh-now/")
    assert third.status_code == 303


def test_auth_page_is_gone_and_status_has_no_auth_fields(monkeypatch, tmp_path):
    from src import app
    from src import core
    from src.storage import BridgeStore

    patch_everywhere(monkeypatch, "store", BridgeStore(str(tmp_path)))
    client = app.app.test_client()
    assert client.get(f"{core.PREFIX}/auth/").status_code == 404
    data = client.get(f"{core.PREFIX}/status/").get_json()["sources"][0]
    assert "auth_required" not in data
    assert "auth_checked_at" not in data
