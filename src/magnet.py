"""Resolve magnet links into real .torrent files without any site account login.

NULL_store needs a full BitTorrent v1 metainfo file (it does not speak magnet:
URIs or BEP 9 itself). RuTracker publishes the infohash and trackers on public
topic pages, so the bridge discovers peers through the magnet's trackers and the
mainline DHT (BEP 5 / BEP 15), fetches only the info dictionary over the peer
protocol (BEP 9 / BEP 10), verifies its SHA-1 against the magnet infohash, and
wraps it in a valid .torrent file. No torrent payload bytes are downloaded.
"""

import base64
import hashlib
import os
import random
import select
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from urllib.parse import parse_qsl, quote, quote_from_bytes, urlsplit
from urllib.request import Request, urlopen

PEER_ID_PREFIX = b"-NS0010-"
MAX_META_BYTES = 8 * 1024 * 1024
PIECE_SIZE = 16384
DHT_BOOTSTRAP = (
    ("router.bittorrent.com", 6881),
    ("router.utorrent.com", 6881),
    ("dht.transmissionbt.com", 6881),
    ("dht.libtorrent.org", 25401),
    ("bttracker.debian.org", 6881),
)
HEX = frozenset("0123456789abcdefABCDEF")
BASE32 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")


class MagnetError(RuntimeError):
    pass


def bencode(value):
    if isinstance(value, bool):
        return b"i" + str(int(value)).encode("ascii") + b"e"
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii") + b"e"
    if isinstance(value, bytes):
        return str(len(value)).encode("ascii") + b":" + value
    if isinstance(value, str):
        return bencode(value.encode("utf-8"))
    if isinstance(value, (list, tuple)):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        # Bencode dictionaries sort keys by their raw bytes, not encoded form.
        def raw_key(kv):
            return kv[0] if isinstance(kv[0], bytes) else str(kv[0]).encode("utf-8")

        parts = []
        for key, val in sorted(value.items(), key=raw_key):
            parts.append(bencode(key) + bencode(val))
        return b"d" + b"".join(parts) + b"e"
    raise TypeError(f"cannot bencode {type(value).__name__}")


def bdecode(data, pos=0):
    """Decode one bencoded value; return (value, end_offset)."""
    if pos >= len(data):
        raise ValueError("truncated bencode")
    prefix = data[pos:pos + 1]
    if prefix == b"i":
        end = data.index(b"e", pos + 1)
        return int(data[pos + 1:end]), end + 1
    if prefix == b"l":
        pos += 1
        items = []
        while data[pos:pos + 1] != b"e":
            item, pos = bdecode(data, pos)
            items.append(item)
        return items, pos + 1
    if prefix == b"d":
        pos += 1
        items = {}
        while data[pos:pos + 1] != b"e":
            key, pos = bdecode(data, pos)
            if not isinstance(key, bytes):
                raise ValueError("non-string dictionary key")
            val, pos = bdecode(data, pos)
            items[key] = val
        return items, pos + 1
    if prefix.isdigit():
        colon = data.index(b":", pos)
        length = int(data[pos:colon])
        start = colon + 1
        if length < 0 or start + length > len(data):
            raise ValueError("bad bencoded string length")
        return data[start:start + length], start + length
    raise ValueError("invalid bencode prefix")


def peer_id():
    return PEER_ID_PREFIX + "".join(
        random.choice("0123456789abcdefghijklmnopqrstuvwxyz") for _ in range(12)
    ).encode("ascii")


def parse_magnet(uri):
    """Extract the v1 infohash, display name, trackers and peer hints."""
    if not isinstance(uri, str) or not uri.startswith("magnet:?"):
        raise MagnetError("not a magnet URI")
    params = {}
    for key, val in parse_qsl(uri.split("?", 1)[1], keep_blank_values=True):
        params.setdefault(key.lower(), []).append(val)
    info_hash = ""
    for xt in params.get("xt", []):
        low = xt.lower()
        if not low.startswith("urn:btih:"):
            continue
        raw = xt[9:]
        if len(raw) == 40 and set(raw) <= HEX:
            info_hash = raw.lower()
            break
        if len(raw) == 32 and set(raw.upper()) <= BASE32:
            try:
                info_hash = base64.b32decode(raw.upper()).hex()
                break
            except Exception:
                pass
    if not info_hash:
        raise MagnetError("magnet URI has no valid btih infohash")
    trackers = []
    for url in params.get("tr", []):
        if url.startswith(("http://", "https://", "udp://")) and url not in trackers:
            trackers.append(url)
    peers = []
    for hint in params.get("x.pe", []) + params.get("xs", []):
        peer = _parse_peer_hint(hint)
        if peer and peer not in peers:
            peers.append(peer)
    return {
        "info_hash": info_hash,
        "name": params.get("dn", [""])[0],
        "trackers": trackers,
        "peers": peers,
    }


def _parse_peer_hint(text):
    text = text.strip()
    if text.startswith("["):
        end = text.find("]")
        if end == -1 or end + 1 >= len(text) or text[end + 1] != ":":
            return None
        host, port = text[1:end], text[end + 2:]
    elif ":" in text:
        host, port = text.rsplit(":", 1)
    else:
        return None
    try:
        port = int(port)
        if not (1 <= port <= 65535):
            return None
    except ValueError:
        return None
    try:
        return (socket.gethostbyname(host), port)
    except OSError:
        return None


def _compact_nodes(raw):
    out = []
    for i in range(0, len(raw) - 25, 26):
        port = struct.unpack("!H", raw[i + 24:i + 26])[0]
        if port:
            out.append((raw[i:i + 20], socket.inet_ntoa(raw[i + 20:i + 24]), port))
    return out


def _compact_peers(raw):
    out = []
    for i in range(0, len(raw) - 5, 6):
        port = struct.unpack("!H", raw[i + 4:i + 6])[0]
        if port:
            out.append((socket.inet_ntoa(raw[i:i + 4]), port))
    return out


def _xor_distance(a, b):
    return int.from_bytes(a, "big") ^ int.from_bytes(b, "big")


def _dht_bootstrap_nodes():
    nodes = {}
    for host, port in DHT_BOOTSTRAP:
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)[:1]
            nodes[(infos[0][4][0], port)] = b"\x00" * 20
        except OSError:
            continue
    return nodes


def _dht_get_peers(info_hash, deadline, max_peers=60):
    """Iterative BEP 5 get_peers lookup; returns compact IPv4 peers."""
    nodes = _dht_bootstrap_nodes()
    if not nodes:
        return []
    our_id = os.urandom(20)
    peers = []
    seen = set()
    queried = set()
    inflight = {}
    tid = random.randint(0, 65535)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    try:
        while time.time() < deadline and len(peers) < max_peers:
            now = time.time()
            for key, (addr, sent) in list(inflight.items()):
                if now - sent > 2.0:
                    inflight.pop(key, None)
            busy = {addr for addr, _ in inflight.values()}
            candidates = sorted(
                (_xor_distance(nid, info_hash), addr)
                for addr, nid in nodes.items()
                if addr not in queried and addr not in busy
            )
            for _dist, addr in candidates[:max(0, 12 - len(inflight))]:
                tid = (tid + 1) & 0xFFFF
                token = struct.pack("!H", tid)
                query = bencode({
                    b"t": token,
                    b"y": b"q",
                    b"q": b"get_peers",
                    b"a": {b"id": our_id, b"info_hash": info_hash},
                })
                try:
                    sock.sendto(query, addr)
                except OSError:
                    continue
                queried.add(addr)
                inflight[token] = (addr, now)
            wait = min(0.4, max(0.02, deadline - time.time()))
            if not select.select([sock], [], [], wait)[0]:
                continue
            try:
                data, _addr = sock.recvfrom(65535)
                obj, end = bdecode(data)
            except (OSError, ValueError):
                continue
            if end != len(data) or not isinstance(obj, dict):
                continue
            token = obj.get(b"t")
            if obj.get(b"y") != b"r" or token not in inflight:
                continue
            inflight.pop(token, None)
            reply = obj.get(b"r")
            if not isinstance(reply, dict):
                continue
            values = reply.get(b"values")
            if isinstance(values, list):
                for raw in values:
                    for peer in _compact_peers(raw) if isinstance(raw, bytes) else ():
                        if peer not in seen:
                            seen.add(peer)
                            peers.append(peer)
            compact = reply.get(b"nodes")
            if isinstance(compact, bytes):
                for nid, ip, port in _compact_nodes(compact):
                    nodes.setdefault((ip, port), nid)
    except OSError:
        pass
    finally:
        sock.close()
    return peers


def _http_tracker_peers(url, info_hash, deadline):
    parts = urlsplit(url)
    params = parse_qsl(parts.query, keep_blank_values=True)
    params.extend([
        ("info_hash", quote_from_bytes(info_hash, safe="")),
        ("peer_id", quote_from_bytes(peer_id(), safe="")),
        ("port", "6881"),
        ("uploaded", "0"),
        ("downloaded", "0"),
        ("left", "1"),
        ("compact", "1"),
        ("numwant", "50"),
        ("event", "started"),
    ])
    query = "&".join(f"{quote(str(k), safe='')}={quote(str(v), safe='')}" for k, v in params)
    full = f"{parts.scheme}://{parts.netloc}{parts.path}?{query}"
    timeout = max(0.5, min(3.0, deadline - time.time()))
    with urlopen(Request(full, headers={"User-Agent": "NULL-store-bridge/1.0"}), timeout=timeout) as resp:
        raw = resp.read(262144)
    obj, _ = bdecode(raw)
    if not isinstance(obj, dict):
        return []
    peers = []
    compact = obj.get(b"peers")
    if isinstance(compact, bytes):
        peers.extend(_compact_peers(compact))
    elif isinstance(compact, list):
        for item in compact:
            if not isinstance(item, dict):
                continue
            ip = item.get(b"ip")
            port = item.get(b"port")
            if isinstance(ip, bytes) and isinstance(port, int):
                try:
                    peers.append((socket.gethostbyname(ip.decode("ascii", "ignore")), port))
                except OSError:
                    continue
    return peers


def _udp_tracker_peers(url, info_hash, deadline):
    parts = urlsplit(url)
    if not parts.hostname:
        return []
    port = parts.port or 80
    timeout = max(0.5, min(2.5, deadline - time.time()))
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        conn_tid = random.randint(0, 0xFFFFFFFF)
        sock.sendto(
            struct.pack("!QII", 0x41727101980, 0, conn_tid),
            (socket.gethostbyname(parts.hostname), port),
        )
        response = sock.recv(2048)
        if len(response) < 16:
            return []
        action, tid, conn_id = struct.unpack("!IIQ", response[:16])
        if action != 0 or tid != conn_tid:
            return []
        ann_tid = random.randint(0, 0xFFFFFFFF)
        key = random.randint(0, 0x7FFFFFFF)
        # downloaded, left, uploaded, event=started(2), ip=0, key, numwant=-1, port
        announce = (
            struct.pack("!QII", conn_id, 1, ann_tid)
            + info_hash
            + peer_id()
            + struct.pack("!QQQIIIiH", 0, 1, 0, 2, 0, key, -1, 6881)
        )
        sock.sendto(announce, (socket.gethostbyname(parts.hostname), port))
        response = sock.recv(8192)
        if len(response) < 20:
            return []
        action, tid = struct.unpack("!II", response[:8])
        if action != 1 or tid != ann_tid:
            return []
        return _compact_peers(response[20:])
    except (OSError, struct.error, ValueError):
        return []
    finally:
        sock.close()


def _tracker_peers(url, info_hash, deadline):
    if url.startswith("udp://"):
        return _udp_tracker_peers(url, info_hash, deadline)
    if url.startswith(("http://", "https://")):
        try:
            return _http_tracker_peers(url, info_hash, deadline)
        except Exception:
            return []
    return []


def _read_exact(sock, count):
    chunks = []
    remaining = count
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise MagnetError("peer closed connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _peer_metadata(ip, port, info_hash, deadline):
    """Fetch the verified info dictionary from one peer over BEP 10 / BEP 9."""
    timeout = max(0.5, min(3.0, deadline - time.time()))
    sock = socket.create_connection((ip, port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        reserved = bytearray(8)
        reserved[5] = 0x10  # BEP 10 extension protocol
        sock.sendall(
            b"\x13BitTorrent protocol" + bytes(reserved) + info_hash + peer_id()
        )
        handshake = _read_exact(sock, 68)
        if handshake[:20] != b"\x13BitTorrent protocol" or handshake[28:48] != info_hash:
            return None
        if handshake[25] & 0x10:  # peer speaks BEP 10; offer ut_metadata back
            payload = bytes([20, 0]) + bencode({b"m": {b"ut_metadata": 1}})
            sock.sendall(struct.pack("!I", len(payload)) + payload)
        ext_id = None
        metadata_size = 0
        for _ in range(8):
            length = struct.unpack("!I", _read_exact(sock, 4))[0]
            if length == 0:
                continue
            if length > 1 << 20:
                return None
            msg = _read_exact(sock, length)
            if msg[0] != 20 or len(msg) < 2 or msg[1] != 0:
                continue
            try:
                ext, _ = bdecode(msg[2:])
            except ValueError:
                return None
            if not isinstance(ext, dict):
                continue
            offered = ext.get(b"m")
            if isinstance(offered, dict) and isinstance(offered.get(b"ut_metadata"), int):
                ext_id = offered[b"ut_metadata"]
            size = ext.get(b"metadata_size")
            if isinstance(size, int) and 0 < size <= MAX_META_BYTES:
                metadata_size = size
            break
        if not ext_id or not metadata_size:
            return None
        pieces = (metadata_size + PIECE_SIZE - 1) // PIECE_SIZE
        for piece in range(pieces):
            request = bencode({b"msg_type": 0, b"piece": piece})
            sock.sendall(struct.pack("!IBB", len(request) + 2, 20, ext_id) + request)
        received = {}
        for _ in range(pieces * 6 + 8):
            if time.time() >= deadline:
                return None
            length = struct.unpack("!I", _read_exact(sock, 4))[0]
            if length == 0:
                continue
            if length > 1 << 20:
                return None
            msg = _read_exact(sock, length)
            if len(msg) < 3 or msg[0] != 20 or msg[1] != ext_id:
                continue
            payload = msg[2:]
            try:
                header, end = bdecode(payload)
            except ValueError:
                continue
            if not isinstance(header, dict):
                continue
            msg_type = header.get(b"msg_type")
            if msg_type == 2:
                return None
            if msg_type != 1:
                continue
            piece = header.get(b"piece")
            total = header.get(b"total_size", metadata_size)
            if total != metadata_size or not isinstance(piece, int) or not (0 <= piece < pieces):
                continue
            received[piece] = payload[end:]
            if len(received) == pieces:
                info_bytes = b"".join(received[i] for i in range(pieces))
                if len(info_bytes) != metadata_size:
                    return None
                if hashlib.sha1(info_bytes).digest() != info_hash:
                    return None
                return info_bytes
        return None
    except (OSError, MagnetError, ValueError, struct.error):
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def build_torrent(info_bytes, trackers=(), name=""):
    """Wrap a verified info dictionary in a .torrent NULL_store can load."""
    try:
        info, end = bdecode(info_bytes)
    except ValueError as exc:
        raise MagnetError("invalid torrent info dictionary") from exc
    if end != len(info_bytes) or not isinstance(info, dict):
        raise MagnetError("invalid torrent info dictionary")
    if not all(key in info for key in (b"name", b"piece length", b"pieces")):
        raise MagnetError("torrent metadata is missing required v1 fields")
    if (b"length" in info) == (b"files" in info):
        raise MagnetError("torrent metadata has ambiguous file layout")
    if not isinstance(info[b"pieces"], bytes) or len(info[b"pieces"]) % 20:
        raise MagnetError("torrent metadata has invalid piece hashes")
    clean_trackers = []
    for url in trackers:
        if (
            isinstance(url, str)
            and url.startswith(("http://", "https://", "udp://"))
            and len(url.encode("utf-8")) <= 1800
            and url not in clean_trackers
        ):
            clean_trackers.append(url)
    doc = {}
    if clean_trackers:
        doc[b"announce"] = clean_trackers[0].encode("utf-8")
        doc[b"announce-list"] = [[t.encode("utf-8")] for t in clean_trackers[:64]]
    doc[b"info"] = info_bytes
    return bencode(doc)


def resolve_magnet(uri, timeout=15):
    """Resolve a magnet URI into full .torrent bytes (metadata only, no payload)."""
    parsed = parse_magnet(uri)
    info_hash = bytes.fromhex(parsed["info_hash"])
    deadline = time.time() + max(3.0, float(timeout))
    peers = list(parsed["peers"])
    seen = set(peers)

    def add_peers(candidates):
        for peer in candidates or ():
            if isinstance(peer, tuple) and len(peer) == 2 and peer not in seen:
                seen.add(peer)
                peers.append(peer)

    trackers = parsed["trackers"][:6]
    if trackers:
        tracker_deadline = min(deadline, time.time() + 4.0)
        pool = ThreadPoolExecutor(max_workers=min(6, len(trackers)))
        try:
            futures = [
                pool.submit(_tracker_peers, url, info_hash, tracker_deadline)
                for url in trackers
            ]
            try:
                for future in as_completed(futures, timeout=max(0.5, tracker_deadline - time.time())):
                    try:
                        add_peers(future.result())
                    except Exception:
                        continue
            except TimeoutError:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    if len(peers) < 20 and time.time() < deadline - 1.5:
        dht_deadline = min(deadline, time.time() + max(2.0, (deadline - time.time()) * 0.6))
        try:
            add_peers(_dht_get_peers(info_hash, dht_deadline))
        except Exception:
            pass

    if not peers:
        raise MagnetError("no peers found for magnet link")
    if time.time() >= deadline:
        raise MagnetError("timed out finding peers for magnet link")

    pool = ThreadPoolExecutor(max_workers=min(8, len(peers[:32])))
    try:
        futures = [
            pool.submit(_peer_metadata, ip, port, info_hash, deadline)
            for ip, port in peers[:32]
        ]
        try:
            for future in as_completed(futures, timeout=max(0.5, deadline - time.time())):
                try:
                    info_bytes = future.result()
                except Exception:
                    continue
                if info_bytes:
                    return build_torrent(info_bytes, parsed["trackers"], parsed["name"])
        except TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    raise MagnetError("could not retrieve torrent metadata from peers")
