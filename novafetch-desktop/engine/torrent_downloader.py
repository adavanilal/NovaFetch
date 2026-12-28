"""
NovaFetch Pure-Python BitTorrent Engine
=======================================
Zero-dependency BitTorrent v1 downloader supporting:
  - `.torrent` files (local paths, file:// URIs, or http(s):// URLs)
  - `magnet:?xt=urn:btih:...` URIs (hex & base32 info hashes + x.pe peer hints)
  - Bencode codec & raw `info` SHA-1 verification
  - HTTP/HTTPS Tracker & UDP Tracker (BEP 15) announce clients
  - Mainline DHT (BEP 5) `get_peers` fallback discovery
  - Extension Protocol (BEP 10) + `ut_metadata` (BEP 9) for magnet metadata fetch
  - Multi-peer concurrent asyncio Peer Wire Protocol (BEP 3) with pipelined
    16 KiB block requests, SHA-1 piece verification, single/multi-file disk I/O,
    resumable piece checkpoints, pause/cancel lifecycle, and RateLimiter support.
"""

import os
import json
import time
import base64
import random
import socket
import struct
import hashlib
import asyncio
import tempfile
import threading
import requests
from urllib.parse import urlparse, parse_qs, unquote
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from . import __version__
from .utils import RateLimiter, sanitize_filename, get_unique_filepath

BLOCK_SIZE = 16 * 1024  # 16 KiB standard BitTorrent block
MAX_PIPELINE_PER_PEER = 6
MAX_ACTIVE_PEERS = 28
MAX_TORRENT_BYTES = 10 * 1024 * 1024
MAX_PIECE_FAILURES = 5
HANDSHAKE_PSTR = b"BitTorrent protocol"


def _make_peer_id_prefix() -> bytes:
    nums = [int(p) for p in __version__.split(".")[:3] if p.isdigit()]
    while len(nums) < 3:
        nums.append(0)
    return f"-NF{nums[0]}{nums[1]}{nums[2]}0-".encode("ascii")[:8]


PEER_ID_PREFIX = _make_peer_id_prefix()

DHT_BOOTSTRAP_NODES = [
    ("router.bittorrent.com", 6881),
    ("router.utorrent.com", 6881),
    ("dht.transmissionbt.com", 6881),
    ("dht.aelitis.com", 6881),
]

DEFAULT_PUBLIC_TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
]


# ── Bencode Codec (BEP 3) ─────────────────────────────────────────────────────

class BencodeError(ValueError):
    """Raised on malformed bencode data."""


def _bdecode_at(data: bytes, idx: int) -> Tuple[Any, int]:
    if idx >= len(data):
        raise BencodeError("Unexpected end of bencode stream")
    ch = data[idx : idx + 1]

    if ch == b"i":
        end = data.find(b"e", idx + 1)
        if end == -1:
            raise BencodeError("Unterminated integer")
        return int(data[idx + 1 : end]), end + 1

    if ch == b"l":
        items = []
        idx += 1
        while idx < len(data) and data[idx : idx + 1] != b"e":
            val, idx = _bdecode_at(data, idx)
            items.append(val)
        if idx >= len(data):
            raise BencodeError("Unterminated list")
        return items, idx + 1

    if ch == b"d":
        out: Dict[bytes, Any] = {}
        idx += 1
        while idx < len(data) and data[idx : idx + 1] != b"e":
            key, idx = _bdecode_at(data, idx)
            if not isinstance(key, bytes):
                raise BencodeError("Dict key must be bytes")
            val, idx = _bdecode_at(data, idx)
            out[key] = val
        if idx >= len(data):
            raise BencodeError("Unterminated dict")
        return out, idx + 1

    if ch.isdigit():
        colon = data.find(b":", idx)
        if colon == -1:
            raise BencodeError("Missing string length colon")
        length = int(data[idx:colon])
        start = colon + 1
        end = start + length
        if end > len(data):
            raise BencodeError("Truncated byte string")
        return data[start:end], end

    raise BencodeError(f"Invalid bencode token at {idx}: {ch!r}")


def bencode_decode(data: bytes) -> Any:
    """Decode bencoded bytes into Python types (dict keys remain bytes)."""
    val, next_idx = _bdecode_at(data, 0)
    return val


def bencode_encode(val: Any) -> bytes:
    """Encode Python int/bytes/str/list/dict into BEP 3 canonical bencode."""
    if isinstance(val, int) and not isinstance(val, bool):
        return f"i{val}e".encode("ascii")
    if isinstance(val, bytes):
        return f"{len(val)}:".encode("ascii") + val
    if isinstance(val, str):
        raw = val.encode("utf-8")
        return f"{len(raw)}:".encode("ascii") + raw
    if isinstance(val, list):
        return b"l" + b"".join(bencode_encode(item) for item in val) + b"e"
    if isinstance(val, dict):
        items: List[Tuple[bytes, Any]] = []
        for k, v in val.items():
            bk = k if isinstance(k, bytes) else str(k).encode("utf-8")
            items.append((bk, v))
        items.sort(key=lambda kv: kv[0])
        parts = [b"d"]
        for bk, v in items:
            parts.append(bencode_encode(bk))
            parts.append(bencode_encode(v))
        parts.append(b"e")
        return b"".join(parts)
    raise BencodeError(f"Unsupported bencode type: {type(val).__name__}")


# ── Magnet & Torrent Metadata Parsers ─────────────────────────────────────────

def parse_magnet_uri(uri: str) -> Dict[str, Any]:
    """
    Parse a magnet:?xt=urn:btih:... URI.
    Supports both 40-char hex and 32-char Base32 info hashes, `dn`, `tr`, and `x.pe`.
    """
    raw = uri.strip()
    if not raw.lower().startswith("magnet:?"):
        raise ValueError("Invalid magnet URI")
    qs = parse_qs(raw[8:], keep_blank_values=False)

    info_hash: Optional[bytes] = None
    for xt in qs.get("xt", []):
        low = xt.lower()
        if low.startswith("urn:btih:"):
            token = xt[9:].strip()
            if len(token) == 40:
                info_hash = bytes.fromhex(token)
                break
            if len(token) == 32:
                info_hash = base64.b32decode(token.upper())
                break
    if info_hash is None or len(info_hash) != 20:
        raise ValueError("Magnet link missing valid v1 btih info_hash")

    dn_list = qs.get("dn", [])
    name = sanitize_filename(unquote(dn_list[0])) if dn_list else f"torrent-{info_hash.hex()[:10]}"

    trackers = [unquote(t).strip() for t in qs.get("tr", []) if t.strip()]
    peer_hints: List[Tuple[str, int]] = []
    for pe in qs.get("x.pe", []):
        pe_s = unquote(pe).strip()
        if ":" in pe_s:
            host, port_s = pe_s.rsplit(":", 1)
            if port_s.isdigit():
                peer_hints.append((host.strip("[]"), int(port_s)))

    return {
        "info_hash": info_hash,
        "info_hash_hex": info_hash.hex(),
        "name": name,
        "trackers": trackers,
        "peer_hints": peer_hints,
    }


def _decode_str(raw: Any, default: str = "") -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return default


def parse_torrent_info_dict(info: Dict[bytes, Any], raw_info_bytes: Optional[bytes] = None) -> Dict[str, Any]:
    """Parse a bencoded `info` dictionary into file layout, piece hashes, and total size."""
    raw_bytes = raw_info_bytes if raw_info_bytes is not None else bencode_encode(info)
    info_hash = hashlib.sha1(raw_bytes).digest()
    name = sanitize_filename(_decode_str(info.get(b"name"), f"torrent-{info_hash.hex()[:10]}"))
    piece_length = int(info.get(b"piece length", 0) or 0)
    pieces_blob = info.get(b"pieces", b"")
    if piece_length <= 0 or not isinstance(pieces_blob, bytes) or len(pieces_blob) % 20 != 0 or not pieces_blob:
        raise BencodeError("Invalid torrent piece metadata")

    piece_hashes = [pieces_blob[i : i + 20] for i in range(0, len(pieces_blob), 20)]

    files: List[Dict[str, Any]] = []
    is_multi = b"files" in info
    offset = 0
    if is_multi:
        for entry in info[b"files"]:
            length = int(entry[b"length"])
            parts = [sanitize_filename(_decode_str(p)) for p in entry[b"path"]]
            rel_path = os.path.join(*parts) if parts else "file"
            files.append({"rel_path": rel_path, "length": length, "offset": offset})
            offset += length
    else:
        length = int(info[b"length"])
        files.append({"rel_path": name, "length": length, "offset": 0})
        offset = length

    return {
        "info_hash": info_hash,
        "info_hash_hex": info_hash.hex(),
        "name": name,
        "is_multi": is_multi,
        "piece_length": piece_length,
        "piece_hashes": piece_hashes,
        "num_pieces": len(piece_hashes),
        "total_size": offset,
        "files": files,
    }


def _extract_raw_info_slice(data: bytes) -> Optional[bytes]:
    """Return the exact raw bencoded slice for the top-level `info` dict value."""
    if not data or data[0:1] != b"d":
        return None
    idx = 1
    while idx < len(data) and data[idx : idx + 1] != b"e":
        key, idx = _bdecode_at(data, idx)
        if not isinstance(key, bytes):
            raise BencodeError("Dict key must be bytes")
        val_start = idx
        _, val_end = _bdecode_at(data, idx)
        if key == b"info":
            return data[val_start:val_end]
        idx = val_end
    return None


def _fetch_torrent_http(url: str, timeout: float = 15.0) -> bytes:
    with requests.get(url, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        chunks: List[bytes] = []
        total = 0
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > MAX_TORRENT_BYTES:
                raise ValueError("Remote .torrent file exceeds 10 MB safety limit")
            chunks.append(chunk)
        return b"".join(chunks)


def parse_torrent_bytes(raw: bytes) -> Dict[str, Any]:
    """Parse a complete .torrent file blob using the raw `info` slice for SHA-1."""
    root = bencode_decode(raw)
    if not isinstance(root, dict) or b"info" not in root:
        raise BencodeError("Missing 'info' dictionary in .torrent file")

    info_dict = root[b"info"]
    raw_info_bytes = _extract_raw_info_slice(raw)
    parsed = parse_torrent_info_dict(info_dict, raw_info_bytes=raw_info_bytes)

    trackers: List[str] = []
    if b"announce" in root:
        ann = _decode_str(root[b"announce"]).strip()
        if ann:
            trackers.append(ann)
    if b"announce-list" in root and isinstance(root[b"announce-list"], list):
        for tier in root[b"announce-list"]:
            if isinstance(tier, list):
                for item in tier:
                    u = _decode_str(item).strip()
                    if u and u not in trackers:
                        trackers.append(u)

    parsed["trackers"] = trackers
    parsed["peer_hints"] = []
    return parsed


def inspect_torrent_source(source: str) -> Dict[str, Any]:
    """Inspect a magnet URI, local .torrent path, or HTTP .torrent URL for UI preview."""
    src = source.strip()
    if src.lower().startswith("magnet:?"):
        mag = parse_magnet_uri(src)
        return {
            "kind": "magnet",
            "name": mag["name"],
            "info_hash": mag["info_hash_hex"],
            "total_size": 0,
            "num_files": 0,
            "trackers": len(mag["trackers"]),
        }

    local_path = src[7:] if src.lower().startswith("file://") else src
    if os.path.isfile(local_path):
        with open(local_path, "rb") as f:
            parsed = parse_torrent_bytes(f.read())
    elif src.lower().startswith(("http://", "https://")):
        parsed = parse_torrent_bytes(_fetch_torrent_http(src, timeout=15.0))
    else:
        raise ValueError("Unsupported torrent source")

    return {
        "kind": "torrent",
        "name": parsed["name"],
        "info_hash": parsed["info_hash_hex"],
        "total_size": parsed["total_size"],
        "num_files": len(parsed["files"]),
        "trackers": len(parsed["trackers"]),
    }


# ── Tracker & DHT Peer Discovery ──────────────────────────────────────────────

def _parse_compact_peers(blob: bytes) -> List[Tuple[str, int]]:
    peers: List[Tuple[str, int]] = []
    for i in range(0, len(blob) - (len(blob) % 6), 6):
        ip = socket.inet_ntoa(blob[i : i + 4])
        port = struct.unpack("!H", blob[i + 4 : i + 6])[0]
        if port > 0:
            peers.append((ip, port))
    return peers


def _announce_http_tracker(
    tracker_url: str,
    info_hash: bytes,
    peer_id: bytes,
    downloaded: int,
    left: int,
    listen_port: int = 6881,
    timeout: float = 8.0,
) -> List[Tuple[str, int]]:
    # Build manually because requests percent-encodes raw binary cleanly when passed carefully
    from urllib.parse import quote_from_bytes

    sep = "&" if "?" in tracker_url else "?"
    query = (
        f"info_hash={quote_from_bytes(info_hash)}"
        f"&peer_id={quote_from_bytes(peer_id)}"
        f"&port={listen_port}"
        f"&uploaded=0"
        f"&downloaded={max(0, int(downloaded))}"
        f"&left={max(0, int(left))}"
        f"&compact=1"
        f"&numwant=50"
        f"&event=started"
    )
    resp = requests.get(f"{tracker_url}{sep}{query}", timeout=timeout)
    resp.raise_for_status()
    decoded = bencode_decode(resp.content)
    if not isinstance(decoded, dict) or b"failure reason" in decoded:
        return []
    raw_peers = decoded.get(b"peers", b"")
    if isinstance(raw_peers, bytes):
        return _parse_compact_peers(raw_peers)
    if isinstance(raw_peers, list):
        out: List[Tuple[str, int]] = []
        for p in raw_peers:
            if isinstance(p, dict) and b"ip" in p and b"port" in p:
                out.append((_decode_str(p[b"ip"]), int(p[b"port"])))
        return out
    return []


def _announce_udp_tracker(
    tracker_url: str,
    info_hash: bytes,
    peer_id: bytes,
    downloaded: int,
    left: int,
    listen_port: int = 6881,
    timeout: float = 5.0,
) -> List[Tuple[str, int]]:
    parsed = urlparse(tracker_url)
    host = parsed.hostname
    port = parsed.port or 80
    if not host:
        return []

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        ip = socket.gethostbyname(host)
        tx_id = random.randint(0, 0xFFFFFFFF)
        connect_req = struct.pack("!QII", 0x41727101980, 0, tx_id)
        sock.sendto(connect_req, (ip, port))
        conn_resp, _ = sock.recvfrom(1024)
        if len(conn_resp) < 16:
            return []
        action, rx_tx, conn_id = struct.unpack("!IIQ", conn_resp[:16])
        if action != 0 or rx_tx != tx_id:
            return []

        tx_id2 = random.randint(0, 0xFFFFFFFF)
        key = random.randint(0, 0xFFFFFFFF)
        ann_req = struct.pack(
            "!QII20s20sQQQIIIIH",
            conn_id,
            1,  # announce
            tx_id2,
            info_hash,
            peer_id,
            max(0, int(downloaded)),
            max(0, int(left)),
            0,  # uploaded
            2,  # started
            0,  # IP address
            key,
            50,  # num_want
            listen_port,
        )
        sock.sendto(ann_req, (ip, port))
        ann_resp, _ = sock.recvfrom(4096)
        if len(ann_resp) < 20:
            return []
        r_action, r_tx = struct.unpack("!II", ann_resp[:8])
        if r_action != 1 or r_tx != tx_id2:
            return []
        return _parse_compact_peers(ann_resp[20:])
    except Exception:
        return []
    finally:
        sock.close()


def _dht_query_peers(info_hash: bytes, timeout: float = 2.5, max_hops: int = 2) -> List[Tuple[str, int]]:
    """Lightweight Mainline DHT BEP 5 lookup fallback for trackerless magnets."""
    peers: Set[Tuple[str, int]] = set()
    visited: Set[Tuple[str, int]] = set()
    node_id = os.urandom(20)
    frontier: List[Tuple[str, int]] = []
    for host, port in DHT_BOOTSTRAP_NODES:
        try:
            frontier.append((socket.gethostbyname(host), port))
        except Exception:
            pass

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(0.8)
    deadline = time.monotonic() + timeout
    try:
        for _ in range(max_hops):
            if time.monotonic() > deadline or not frontier or len(peers) >= 24:
                break
            next_frontier: List[Tuple[str, int]] = []
            for addr in frontier[:12]:
                if addr in visited:
                    continue
                visited.add(addr)
                tx = os.urandom(2)
                msg = bencode_encode({
                    b"t": tx,
                    b"y": b"q",
                    b"q": b"get_peers",
                    b"a": {b"id": node_id, b"info_hash": info_hash},
                })
                try:
                    sock.sendto(msg, addr)
                except Exception:
                    pass

            wait_until = min(deadline, time.monotonic() + 1.0)
            while time.monotonic() < wait_until:
                try:
                    pkt, _ = sock.recvfrom(4096)
                    resp = bencode_decode(pkt)
                    if not isinstance(resp, dict):
                        continue
                    r = resp.get(b"r", {})
                    if not isinstance(r, dict):
                        continue
                    if isinstance(r.get(b"values"), list):
                        for item in r[b"values"]:
                            if isinstance(item, bytes) and len(item) == 6:
                                peers.update(_parse_compact_peers(item))
                    nodes_blob = r.get(b"nodes", b"")
                    if isinstance(nodes_blob, bytes):
                        for i in range(0, len(nodes_blob) - (len(nodes_blob) % 26), 26):
                            nip = socket.inet_ntoa(nodes_blob[i + 20 : i + 24])
                            nport = struct.unpack("!H", nodes_blob[i + 24 : i + 26])[0]
                            if nport > 0 and (nip, nport) not in visited:
                                next_frontier.append((nip, nport))
                except socket.timeout:
                    break
                except Exception:
                    continue
            frontier = next_frontier
    finally:
        sock.close()
    return list(peers)


# ── Piece Disk Storage ────────────────────────────────────────────────────────

class TorrentDiskStorage:
    """Maps BitTorrent pieces across single-file or multi-file target layouts safely."""

    def __init__(self, save_folder: str, meta: Dict[str, Any], avoid_overwrite: bool = False):
        self.save_folder = os.path.abspath(save_folder)
        self.meta = meta
        self.files = meta["files"]
        self.total_size = meta["total_size"]
        self.piece_length = meta["piece_length"]
        self.is_multi = meta["is_multi"]
        self.name = meta["name"]
        self._lock = threading.Lock()

        if self.is_multi:
            candidate_root = os.path.join(self.save_folder, self.name)
            if avoid_overwrite and os.path.exists(candidate_root):
                candidate_root = get_unique_filepath(candidate_root)
                self.name = os.path.basename(candidate_root)
            self.root_path = candidate_root
            os.makedirs(self.root_path, exist_ok=True)
            self._file_paths = [os.path.join(self.root_path, f["rel_path"]) for f in self.files]
        else:
            os.makedirs(self.save_folder, exist_ok=True)
            candidate_file = os.path.join(self.save_folder, self.files[0]["rel_path"])
            if avoid_overwrite and os.path.exists(candidate_file):
                candidate_file = get_unique_filepath(candidate_file)
                self.name = os.path.basename(candidate_file)
            self.root_path = candidate_file
            self._file_paths = [self.root_path]

        for f_info, fp in zip(self.files, self._file_paths):
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            if f_info["length"] == 0 and not os.path.exists(fp):
                with open(fp, "wb"):
                    pass

    def piece_size(self, index: int) -> int:
        if index < self.meta["num_pieces"] - 1:
            return self.piece_length
        rem = self.total_size - index * self.piece_length
        return rem if rem > 0 else self.piece_length

    def write_piece(self, index: int, data: bytes) -> None:
        global_start = index * self.piece_length
        global_end = global_start + len(data)
        with self._lock:
            for f_info, fp in zip(self.files, self._file_paths):
                f_start = f_info["offset"]
                f_end = f_start + f_info["length"]
                if f_end <= global_start or f_start >= global_end:
                    continue
                ov_start = max(global_start, f_start)
                ov_end = min(global_end, f_end)
                chunk = data[ov_start - global_start : ov_end - global_start]
                file_offset = ov_start - f_start
                mode = "r+b" if os.path.exists(fp) else "wb"
                with open(fp, mode) as fh:
                    fh.seek(file_offset)
                    fh.write(chunk)


# ── Peer Wire Engine ──────────────────────────────────────────────────────────

class TorrentDownloader:
    """
    Asynchronous multi-peer BitTorrent v1 downloader compatible with NovaFetch DownloadManager.
    """

    def __init__(
        self,
        task_id: str,
        source: str,
        save_folder: str,
        global_limiter: Optional[RateLimiter] = None,
        task_limiter: Optional[RateLimiter] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        completion_callback: Optional[Callable[[str, bool, Optional[str]], None]] = None,
        extra_peers: Optional[List[Tuple[str, int]]] = None,
    ):
        self.task_id = task_id
        self.source = source.strip()
        self.save_folder = os.path.abspath(save_folder)
        self.global_limiter = global_limiter
        self.task_limiter = task_limiter
        self.progress_callback = progress_callback
        self.completion_callback = completion_callback
        self.extra_peers = list(extra_peers or [])

        self.peer_id = PEER_ID_PREFIX + os.urandom(12)
        self._stop_event = threading.Event()
        self._stop_reason: Optional[str] = None
        self._active_threads: List[threading.Thread] = []

        self.final_path: str = ""
        self.final_filename: str = ""
        self.video_title: str = ""
        self.accepts_ranges: bool = True

        self._temp_dir = os.path.join(tempfile.gettempdir(), "NovaFetch_temp")
        os.makedirs(self._temp_dir, exist_ok=True)
        self._cached_torrent_path = os.path.join(self._temp_dir, f"{self.task_id}.torrent")
        self._state_path = os.path.join(self._temp_dir, f"{self.task_id}.nf_torrent.json")

        self._meta: Optional[Dict[str, Any]] = None
        self._disk: Optional[TorrentDiskStorage] = None
        self._verified: Set[int] = set()
        self._inflight_pieces: Dict[int, Dict[int, bytes]] = {}
        self._failed_counts: Dict[int, int] = {}

        self._speed_window_bytes = 0
        self._speed_window_start = time.monotonic()
        self._current_speed = 0.0
        self._active_peer_count = 0

    def start_async(self) -> None:
        th = threading.Thread(
            target=self._run_entry,
            name=f"NovaFetch-Torrent-{self.task_id}",
            daemon=True,
        )
        self._active_threads = [th]
        th.start()

    def pause(self) -> None:
        self._stop_reason = "Paused"
        self._stop_event.set()

    def cancel(self) -> None:
        self._stop_reason = "Cancelled"
        self._stop_event.set()

    def _load_state(self) -> None:
        if os.path.exists(self._state_path):
            try:
                with open(self._state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                saved_hash = data.get("info_hash")
                if self._meta and saved_hash and saved_hash != self._meta.get("info_hash_hex"):
                    self._verified = set()
                    return
                raw_verified = set(int(x) for x in data.get("verified", []))
                if self._meta:
                    max_p = self._meta["num_pieces"]
                    raw_verified = {i for i in raw_verified if 0 <= i < max_p}
                self._verified = raw_verified
            except Exception:
                self._verified = set()

    def _save_state(self) -> None:
        try:
            tmp = f"{self._state_path}.tmp"
            payload = {
                "info_hash": self._meta.get("info_hash_hex", "") if self._meta else "",
                "root_path": self._disk.root_path if self._disk else "",
                "verified": sorted(self._verified),
            }
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp, self._state_path)
        except Exception:
            pass

    def _build_visual_buckets(self) -> List[Dict[str, Any]]:
        """Map torrent pieces into up to 32 visual segment bars for DownloadCard."""
        if not self._meta:
            return []
        n = self._meta["num_pieces"]
        buckets = min(32, n)
        out = []
        total_size = max(1, self._meta["total_size"])
        for b in range(buckets):
            p_start = (b * n) // buckets
            p_end = ((b + 1) * n) // buckets
            count = max(1, p_end - p_start)
            done = sum(1 for i in range(p_start, p_end) if i in self._verified)
            active = any(i in self._inflight_pieces for i in range(p_start, p_end))
            byte_start = int((b / buckets) * total_size)
            byte_end = max(byte_start, int(((b + 1) / buckets) * total_size) - 1)
            seg_total = (byte_end - byte_start) + 1
            dl = int(seg_total * (done / count))
            status = "completed" if done == count else ("downloading" if active or done > 0 else "queued")
            out.append({
                "index": b,
                "start": byte_start,
                "end": byte_end,
                "downloaded": dl,
                "status": status,
            })
        return out

    def _emit_progress(self, force: bool = False) -> None:
        if not self.progress_callback or not self._meta:
            return
        total = self._meta["total_size"]
        num_pieces = self._meta["num_pieces"]
        dl_bytes = sum(self._disk.piece_size(i) for i in self._verified) if self._disk else 0
        dl_bytes = min(total, dl_bytes)
        pct = (dl_bytes / total * 100.0) if total > 0 else 0.0

        now = time.monotonic()
        dt = now - self._speed_window_start
        if dt >= 0.7 or force:
            if dt > 0:
                self._current_speed = self._speed_window_bytes / dt
            self._speed_window_bytes = 0
            self._speed_window_start = now

        remaining = max(0, total - dl_bytes)
        eta = int(remaining / self._current_speed) if self._current_speed > 10 else 0

        self.progress_callback({
            "downloaded_bytes": dl_bytes,
            "file_size": total,
            "progress": round(pct, 2),
            "speed": self._current_speed,
            "eta": eta,
            "filename": self._meta["name"],
            "title": f"{self._meta['name']} ({self._active_peer_count} peers)",
            "save_path": self._disk.root_path if self._disk else self.save_folder,
            "segments": self._build_visual_buckets(),
            "accepts_ranges": True,
        })

    def _run_entry(self) -> None:
        try:
            asyncio.run(self._async_main())
            if self._stop_event.is_set():
                self._save_state()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, self._stop_reason or "Paused")
                return

            if self._meta and len(self._verified) == self._meta["num_pieces"]:
                self.final_path = self._disk.root_path if self._disk else self.save_folder
                self.final_filename = self._meta["name"]
                self.video_title = self._meta["name"]
                for p in (self._state_path, self._cached_torrent_path):
                    if os.path.exists(p):
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                if self.completion_callback:
                    self.completion_callback(self.task_id, True, None)
            else:
                self._save_state()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "No active torrent peers found")
        except Exception as exc:
            self._save_state()
            if self.completion_callback:
                self.completion_callback(self.task_id, False, str(exc))

    async def _discover_peers(self, info_hash: bytes, trackers: List[str], left: int) -> List[Tuple[str, int]]:
        candidates: List[Tuple[str, int]] = list(self.extra_peers)
        seen: Set[Tuple[str, int]] = set(candidates)

        all_trackers = list(trackers)
        for t in DEFAULT_PUBLIC_TRACKERS:
            if t not in all_trackers and not self.extra_peers:
                all_trackers.append(t)

        def _query_one(tr: str) -> List[Tuple[str, int]]:
            if tr.startswith(("http://", "https://")):
                try:
                    return _announce_http_tracker(tr, info_hash, self.peer_id, 0, left)
                except Exception:
                    return []
            if tr.startswith("udp://"):
                return _announce_udp_tracker(tr, info_hash, self.peer_id, 0, left)
            return []

        results = await asyncio.gather(*(asyncio.to_thread(_query_one, tr) for tr in all_trackers[:12]))
        for plist in results:
            for peer in plist:
                if peer not in seen:
                    seen.add(peer)
                    candidates.append(peer)

        if len(candidates) < 6 and not self.extra_peers and not self._stop_event.is_set():
            dht_peers = await asyncio.to_thread(_dht_query_peers, info_hash, 2.5, 2)
            for peer in dht_peers:
                if peer not in seen:
                    seen.add(peer)
                    candidates.append(peer)

        return candidates

    async def _load_initial_metadata(self) -> Tuple[bytes, List[str], List[Tuple[str, int]]]:
        if os.path.exists(self._cached_torrent_path):
            with open(self._cached_torrent_path, "rb") as f:
                parsed = parse_torrent_bytes(f.read())
            self._meta = parsed
            return parsed["info_hash"], parsed["trackers"], []

        src = self.source
        if src.lower().startswith("magnet:?"):
            mag = parse_magnet_uri(src)
            self.extra_peers.extend(mag["peer_hints"])
            return mag["info_hash"], mag["trackers"], mag["peer_hints"]

        local_path = src[7:] if src.lower().startswith("file://") else src
        if os.path.isfile(local_path):
            with open(local_path, "rb") as f:
                raw = f.read()
        elif src.lower().startswith(("http://", "https://")):
            raw = await asyncio.to_thread(_fetch_torrent_http, src, 15.0)
        else:
            raise ValueError(f"Unsupported torrent source: {src}")

        parsed = parse_torrent_bytes(raw)
        self._meta = parsed
        return parsed["info_hash"], parsed["trackers"], []

    async def _async_main(self) -> None:
        info_hash, trackers, hints = await self._load_initial_metadata()
        self._load_state()

        if self._meta is None:
            peers = await self._discover_peers(info_hash, trackers, 0)
            if not peers:
                raise RuntimeError("No peers found for magnet metadata lookup")
            raw_info = await self._fetch_magnet_metadata(info_hash, peers)
            if not raw_info:
                if self._stop_event.is_set():
                    return
                raise RuntimeError("Timed out fetching magnet metadata from peers")
            info_dict = bencode_decode(raw_info)
            self._meta = parse_torrent_info_dict(info_dict, raw_info_bytes=raw_info)
            self._meta["trackers"] = trackers
            try:
                blob = bencode_encode({
                    b"announce": trackers[0].encode("utf-8") if trackers else b"",
                    b"info": info_dict,
                })
                with open(self._cached_torrent_path, "wb") as f:
                    f.write(blob)
            except Exception:
                pass

        has_resume_state = os.path.exists(self._state_path) and bool(self._verified)
        self._disk = TorrentDiskStorage(self.save_folder, self._meta, avoid_overwrite=not has_resume_state)
        if has_resume_state and not os.path.exists(self._disk.root_path):
            self._verified = set()
        self.final_path = self._disk.root_path
        self.final_filename = self._disk.name
        self.video_title = self._disk.name
        self._emit_progress(force=True)

        if len(self._verified) == self._meta["num_pieces"]:
            return

        left = max(0, self._meta["total_size"] - sum(self._disk.piece_size(i) for i in self._verified))
        peers = await self._discover_peers(info_hash, self._meta.get("trackers", []), left)
        if not peers:
            raise RuntimeError("No active swarm peers discovered from trackers/DHT")

        await self._swarm_download(info_hash, peers)

    async def _read_peer_msg(self, reader: asyncio.StreamReader, timeout: float = 12.0) -> Optional[Tuple[Optional[int], bytes]]:
        len_raw = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
        length = struct.unpack("!I", len_raw)[0]
        if length == 0:
            return None, b""
        if length > 4 * 1024 * 1024:
            raise ValueError("Peer message exceeds safety limit")
        payload = await asyncio.wait_for(reader.readexactly(length), timeout=timeout)
        return payload[0], payload[1:]

    def _build_handshake(self, info_hash: bytes) -> bytes:
        reserved = bytearray(8)
        reserved[5] = 0x10  # BEP 10 Extension Protocol
        return bytes([len(HANDSHAKE_PSTR)]) + HANDSHAKE_PSTR + bytes(reserved) + info_hash + self.peer_id

    async def _fetch_magnet_metadata(self, info_hash: bytes, peers: List[Tuple[str, int]]) -> Optional[bytes]:
        result: Optional[bytes] = None
        found_event = asyncio.Event()

        async def _try_peer(host: str, port: int) -> None:
            nonlocal result
            if self._stop_event.is_set() or found_event.is_set():
                return
            writer: Optional[asyncio.StreamWriter] = None
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5.0)
                writer.write(self._build_handshake(info_hash))
                await writer.drain()

                hs = await asyncio.wait_for(reader.readexactly(68), timeout=6.0)
                if hs[1:20] != HANDSHAKE_PSTR or hs[28:48] != info_hash:
                    return
                supports_ext = bool(hs[25] & 0x10)
                if not supports_ext:
                    return

                ext_hs = bencode_encode({b"m": {b"ut_metadata": 2}})
                ext_pkt = struct.pack("!IBB", 2 + len(ext_hs), 20, 0) + ext_hs
                writer.write(ext_pkt)
                await writer.drain()

                peer_ut_meta_id: Optional[int] = None
                meta_size = 0
                pieces: Dict[int, bytes] = {}
                requested = False

                while not self._stop_event.is_set() and not found_event.is_set():
                    msg_id, body = await self._read_peer_msg(reader, timeout=8.0)
                    if msg_id is None:
                        continue
                    if msg_id == 20 and len(body) >= 1:
                        sub_id = body[0]
                        sub_body = body[1:]
                        if sub_id == 0:
                            hs_dict = bencode_decode(sub_body)
                            m_dict = hs_dict.get(b"m", {})
                            if isinstance(m_dict, dict) and b"ut_metadata" in m_dict:
                                peer_ut_meta_id = int(m_dict[b"ut_metadata"])
                                meta_size = int(hs_dict.get(b"metadata_size", 0) or 0)
                            if peer_ut_meta_id and meta_size > 0 and not requested:
                                requested = True
                                num_meta_pieces = (meta_size + BLOCK_SIZE - 1) // BLOCK_SIZE
                                for idx in range(num_meta_pieces):
                                    req = bencode_encode({b"msg_type": 0, b"piece": idx})
                                    writer.write(struct.pack("!IBB", 2 + len(req), 20, peer_ut_meta_id) + req)
                                await writer.drain()
                        elif peer_ut_meta_id and sub_id == 2 and meta_size > 0:
                            # Split bencoded header dict from raw piece slice
                            header_dict, payload_offset = _bdecode_at(sub_body, 0)
                            if isinstance(header_dict, dict) and header_dict.get(b"msg_type") == 1:
                                p_idx = int(header_dict[b"piece"])
                                pieces[p_idx] = sub_body[payload_offset:]
                                need = (meta_size + BLOCK_SIZE - 1) // BLOCK_SIZE
                                if len(pieces) == need:
                                    assembled = b"".join(pieces[i] for i in range(need))[:meta_size]
                                    if hashlib.sha1(assembled).digest() == info_hash:
                                        result = assembled
                                        found_event.set()
                                        return
                                    return
            except Exception:
                return
            finally:
                if writer:
                    try:
                        writer.close()
                    except Exception:
                        pass

        tasks = [asyncio.create_task(_try_peer(h, p)) for h, p in peers[:MAX_ACTIVE_PEERS]]
        done_wait = asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.wait_for(found_event.wait(), timeout=15.0)
        except asyncio.TimeoutError:
            pass
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        return result

    async def _swarm_download(self, info_hash: bytes, peers: List[Tuple[str, int]]) -> None:
        assert self._meta is not None and self._disk is not None
        num_pieces = self._meta["num_pieces"]
        pending_queue: List[int] = [i for i in range(num_pieces) if i not in self._verified]
        claimed_pieces: Set[int] = set()
        peer_locks = asyncio.Lock()
        all_done = asyncio.Event()
        if not pending_queue:
            return

        async def _consume_limits(nbytes: int) -> None:
            for lim in (self.task_limiter, self.global_limiter):
                if lim is not None and lim.rate > 0:
                    await asyncio.to_thread(lim.consume, nbytes, self._stop_event, None)

        async def _run_peer(host: str, port: int) -> None:
            writer: Optional[asyncio.StreamWriter] = None
            peer_have: Set[int] = set()
            am_choking = True
            current_piece: Optional[int] = None
            registered_active = False

            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=5.0)
                writer.write(self._build_handshake(info_hash))
                await writer.drain()

                hs = await asyncio.wait_for(reader.readexactly(68), timeout=6.0)
                if hs[1:20] != HANDSHAKE_PSTR or hs[28:48] != info_hash:
                    return

                self._active_peer_count += 1
                registered_active = True

                # Send Interested immediately
                writer.write(struct.pack("!IB", 1, 2))
                await writer.drain()

                async def _assign_next_piece() -> Optional[int]:
                    async with peer_locks:
                        for i, p_idx in enumerate(pending_queue):
                            if p_idx in peer_have and p_idx not in claimed_pieces and p_idx not in self._verified:
                                pending_queue.pop(i)
                                claimed_pieces.add(p_idx)
                                return p_idx
                    return None

                async def _request_blocks(piece_idx: int) -> bool:
                    """Download & verify a single piece. Returns True if verified, False if aborted/choked/failed."""
                    nonlocal am_choking
                    p_size = self._disk.piece_size(piece_idx)
                    self._inflight_pieces[piece_idx] = {}
                    blocks = [(off, min(BLOCK_SIZE, p_size - off)) for off in range(0, p_size, BLOCK_SIZE)]
                    expected_blocks = {off: blen for off, blen in blocks}
                    req_q = list(blocks)

                    async def _pump_requests(count: int) -> None:
                        sent = 0
                        while req_q and sent < count:
                            off, blen = req_q.pop(0)
                            writer.write(struct.pack("!IBIII", 13, 6, piece_idx, off, blen))
                            sent += 1
                        if sent:
                            await writer.drain()

                    await _pump_requests(MAX_PIPELINE_PER_PEER)
                    received_bytes = 0
                    try:
                        while not self._stop_event.is_set() and not all_done.is_set():
                            msg_id, body = await self._read_peer_msg(reader, timeout=15.0)
                            if msg_id is None:
                                continue
                            if msg_id == 0:  # Choke -> return False so piece is requeued cleanly
                                am_choking = True
                                return False
                            if msg_id == 1:  # Unchoke
                                am_choking = False
                            elif msg_id == 14:  # BEP 6 Have All
                                peer_have.update(range(num_pieces))
                            elif msg_id == 4 and len(body) >= 4:
                                peer_have.add(struct.unpack("!I", body[:4])[0])
                            elif msg_id == 5:
                                for byte_i, bval in enumerate(body):
                                    for bit in range(8):
                                        if bval & (0x80 >> bit):
                                            p = byte_i * 8 + bit
                                            if p < num_pieces:
                                                peer_have.add(p)
                            elif msg_id == 7 and len(body) >= 8:
                                r_idx, r_off = struct.unpack("!II", body[:8])
                                block_data = body[8:]
                                if r_idx != piece_idx:
                                    continue
                                exp_len = expected_blocks.get(r_off)
                                if exp_len is None or len(block_data) != exp_len or (r_off + len(block_data) > p_size):
                                    # Reject unexpected/oversized block from peer
                                    self._failed_counts[piece_idx] = self._failed_counts.get(piece_idx, 0) + 1
                                    return False
                                await _consume_limits(len(block_data))
                                inflight = self._inflight_pieces.get(piece_idx)
                                if inflight is None:
                                    return False
                                if r_off not in inflight:
                                    inflight[r_off] = block_data
                                    received_bytes += len(block_data)
                                    self._speed_window_bytes += len(block_data)
                                self._emit_progress()
                                if len(inflight) == len(expected_blocks) and received_bytes == p_size:
                                    parts = self._inflight_pieces.pop(piece_idx, {})
                                    assembled = b"".join(parts[o] for o in sorted(parts.keys()))
                                    expected_hash = self._meta["piece_hashes"][piece_idx]
                                    if len(assembled) == p_size and hashlib.sha1(assembled).digest() == expected_hash:
                                        self._disk.write_piece(piece_idx, assembled)
                                        async with peer_locks:
                                            self._verified.add(piece_idx)
                                            claimed_pieces.discard(piece_idx)
                                            self._failed_counts.pop(piece_idx, None)
                                            if len(self._verified) == num_pieces:
                                                all_done.set()
                                        if len(self._verified) % 4 == 0 or all_done.is_set():
                                            self._save_state()
                                        self._emit_progress(force=True)
                                        return True
                                    self._failed_counts[piece_idx] = self._failed_counts.get(piece_idx, 0) + 1
                                    return False
                                await _pump_requests(1)
                        return False
                    finally:
                        self._inflight_pieces.pop(piece_idx, None)

                while not self._stop_event.is_set() and not all_done.is_set():
                    if not am_choking and peer_have:
                        current_piece = await _assign_next_piece()
                        if current_piece is not None:
                            verified_ok = await _request_blocks(current_piece)
                            if not verified_ok:
                                async with peer_locks:
                                    if current_piece not in self._verified:
                                        claimed_pieces.discard(current_piece)
                                        if self._failed_counts.get(current_piece, 0) < MAX_PIECE_FAILURES:
                                            if current_piece not in pending_queue:
                                                pending_queue.append(current_piece)
                            current_piece = None
                            if not verified_ok and not am_choking and not self._stop_event.is_set() and not all_done.is_set():
                                # Bad block/hash from this peer — stop trusting it
                                return
                            continue

                    msg_id, body = await self._read_peer_msg(reader, timeout=15.0)
                    if msg_id is None:
                        continue
                    if msg_id == 0:
                        am_choking = True
                    elif msg_id == 1:
                        am_choking = False
                    elif msg_id == 14:  # BEP 6 Have All
                        peer_have.update(range(num_pieces))
                    elif msg_id == 4 and len(body) >= 4:
                        peer_have.add(struct.unpack("!I", body[:4])[0])
                    elif msg_id == 5:
                        for byte_i, bval in enumerate(body):
                            for bit in range(8):
                                if bval & (0x80 >> bit):
                                    p = byte_i * 8 + bit
                                    if p < num_pieces:
                                        peer_have.add(p)
            except Exception:
                return
            finally:
                if registered_active:
                    self._active_peer_count = max(0, self._active_peer_count - 1)
                if current_piece is not None:
                    self._inflight_pieces.pop(current_piece, None)
                    async with peer_locks:
                        if current_piece not in self._verified:
                            claimed_pieces.discard(current_piece)
                            if current_piece not in pending_queue:
                                pending_queue.append(current_piece)
                if writer:
                    try:
                        writer.close()
                    except Exception:
                        pass

        workers = [asyncio.create_task(_run_peer(h, p)) for h, p in peers[:MAX_ACTIVE_PEERS]]
        # Poll periodically for stop_event so pause/cancel exits cleanly within <0.25s
        while not all_done.is_set() and not self._stop_event.is_set():
            if all(w.done() for w in workers):
                break
            await asyncio.sleep(0.2)

        for w in workers:
            if not w.done():
                w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
