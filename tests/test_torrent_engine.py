#!/usr/bin/env python3
"""
NovaFetch Pure-Python BitTorrent Engine Integration Tests
=========================================================
Tests:
  1. Bencode encode/decode, magnet URI parsing (hex & base32), and .torrent path traversal guard
  2. Full loopback BitTorrent swarm download from a .torrent + local HTTP tracker
  3. Full loopback Magnet link metadata exchange (BEP 10 + BEP 9 ut_metadata) + multi-file download
  4. Bridge /enqueue + native_host magnet URI routing and DownloadManager Torrent integration
"""

import os
import sys
import json
import time
import base64
import struct
import shutil
import socket
import hashlib
import asyncio
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DESKTOP_DIR = REPO_ROOT / "novafetch-desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))

from engine.torrent_downloader import (
    BLOCK_SIZE,
    HANDSHAKE_PSTR,
    bencode_encode,
    bencode_decode,
    _bdecode_at,
    parse_magnet_uri,
    parse_torrent_bytes,
    TorrentDownloader,
)
from engine.manager import DownloadManager
from engine.listener import BridgeServer
from engine.native_host import handle_native_payload


class _MockPeerSeeder:
    """Asyncio BitTorrent peer supporting BEP 3 Peer Wire + BEP 10 + BEP 9 ut_metadata."""

    def __init__(self, info_bytes: bytes, piece_length: int, pieces_data: list[bytes], choke_first_block: bool = False):
        self.info_bytes = info_bytes
        self.info_hash = hashlib.sha1(info_bytes).digest()
        self.piece_length = piece_length
        self.pieces_data = pieces_data
        self.num_pieces = len(pieces_data)
        self.choke_first_block = choke_first_block
        self._choked_once = False
        self.port = 0
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._ready_evt = threading.Event()

    def start(self) -> int:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready_evt.wait(timeout=5.0)
        return self.port

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        asyncio.run(self._serve())

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            hs = await asyncio.wait_for(reader.readexactly(68), timeout=5.0)
            if hs[1:20] != HANDSHAKE_PSTR or hs[28:48] != self.info_hash:
                return

            reserved = bytearray(8)
            reserved[5] = 0x10
            reply_hs = bytes([len(HANDSHAKE_PSTR)]) + HANDSHAKE_PSTR + bytes(reserved) + self.info_hash + b"-TS1000-012345678901"
            writer.write(reply_hs)

            # Extended handshake announcing ut_metadata id=2 & size
            ext_hs = bencode_encode({
                b"m": {b"ut_metadata": 2},
                b"metadata_size": len(self.info_bytes),
            })
            writer.write(struct.pack("!IBB", 2 + len(ext_hs), 20, 0) + ext_hs)

            # Bitfield (all 1s)
            bf_len = (self.num_pieces + 7) // 8
            bf = bytearray([0xFF] * bf_len)
            spare = bf_len * 8 - self.num_pieces
            if spare > 0:
                bf[-1] = (0xFF << spare) & 0xFF
            writer.write(struct.pack("!IB", 1 + len(bf), 5) + bytes(bf))
            await writer.drain()

            while not self._stop_evt.is_set():
                len_raw = await asyncio.wait_for(reader.readexactly(4), timeout=5.0)
                length = struct.unpack("!I", len_raw)[0]
                if length == 0:
                    continue
                payload = await asyncio.wait_for(reader.readexactly(length), timeout=5.0)
                msg_id = payload[0]
                body = payload[1:]

                if msg_id == 2:  # Interested -> send Unchoke
                    writer.write(struct.pack("!IB", 1, 1))
                    await writer.drain()
                elif msg_id == 6 and len(body) >= 12:  # Request
                    p_idx, off, blen = struct.unpack("!III", body[:12])
                    if self.choke_first_block and not self._choked_once:
                        self._choked_once = True
                        writer.write(struct.pack("!IB", 1, 0))  # Choke
                        await writer.drain()
                        await asyncio.sleep(0.08)
                        writer.write(struct.pack("!IB", 1, 1))  # Unchoke
                        await writer.drain()
                        continue
                    if 0 <= p_idx < self.num_pieces:
                        chunk = self.pieces_data[p_idx][off : off + blen]
                        writer.write(struct.pack("!IBII", 9 + len(chunk), 7, p_idx, off) + chunk)
                        await writer.drain()
                elif msg_id == 20 and len(body) >= 1:
                    sub_id = body[0]
                    sub_body = body[1:]
                    if sub_id == 2:
                        req_dict, _ = _bdecode_at(sub_body, 0)
                        if isinstance(req_dict, dict) and req_dict.get(b"msg_type") == 0:
                            m_idx = int(req_dict[b"piece"])
                            m_slice = self.info_bytes[m_idx * BLOCK_SIZE : (m_idx + 1) * BLOCK_SIZE]
                            hdr = bencode_encode({
                                b"msg_type": 1,
                                b"piece": m_idx,
                                b"total_size": len(self.info_bytes),
                            })
                            writer.write(struct.pack("!IBB", 2 + len(hdr) + len(m_slice), 20, 2) + hdr + m_slice)
                            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _serve(self) -> None:
        server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        self._ready_evt.set()
        try:
            while not self._stop_evt.is_set():
                await asyncio.sleep(0.1)
        finally:
            server.close()
            await server.wait_closed()


class TestNovaFetchTorrentEngine(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_bencode_magnet_and_path_traversal_guard(self):
        """Test bencode roundtrip, hex+base32 magnets, and torrent path traversal sanitization."""
        sample = {b"a": 42, b"b": [b"hello", b"world"]}
        enc = bencode_encode(sample)
        self.assertEqual(bencode_decode(enc), sample)

        ih_hex = "a" * 40
        mag = parse_magnet_uri(
            f"magnet:?xt=urn:btih:{ih_hex}&dn=Ubuntu%20ISO&tr=udp%3A%2F%2Ftracker.example.org%3A1337&x.pe=127.0.0.1:51413"
        )
        self.assertEqual(mag["info_hash_hex"], ih_hex)
        self.assertEqual(mag["name"], "Ubuntu ISO")
        self.assertEqual(mag["trackers"], ["udp://tracker.example.org:1337"])
        self.assertEqual(mag["peer_hints"], [("127.0.0.1", 51413)])

        raw_20 = hashlib.sha1(b"test-info").digest()
        b32 = base64.b32encode(raw_20).decode("ascii")
        mag32 = parse_magnet_uri(f"magnet:?xt=urn:btih:{b32}")
        self.assertEqual(mag32["info_hash"], raw_20)

        # Path traversal guard inside multi-file torrent
        evil_torrent = bencode_encode({
            b"announce": b"http://127.0.0.1:9999/announce",
            b"info": {
                b"name": b"../escape",
                b"piece length": 16384,
                b"pieces": b"\x00" * 20,
                b"files": [{b"length": 100, b"path": [b"..", b"..", b"evil.txt"]}],
            },
        })
        parsed = parse_torrent_bytes(evil_torrent)
        self.assertNotIn("..", parsed["name"])
        self.assertNotIn("..", parsed["files"][0]["rel_path"])

    def test_02_torrent_file_download_via_http_tracker_and_peer_wire(self):
        """Download multi-piece single-file .torrent via local HTTP tracker + Peer Wire seeder."""
        payload = os.urandom(50 * 1024)  # 50 KB across multiple 32KB pieces & 16KB blocks
        piece_len = 32768
        pieces_list = [payload[i : i + piece_len] for i in range(0, len(payload), piece_len)]
        pieces_hashes = b"".join(hashlib.sha1(p).digest() for p in pieces_list)

        info_dict = {
            b"name": b"payload.bin",
            b"length": len(payload),
            b"piece length": piece_len,
            b"pieces": pieces_hashes,
        }
        info_bytes = bencode_encode(info_dict)

        seeder = _MockPeerSeeder(info_bytes, piece_len, pieces_list)
        peer_port = seeder.start()

        compact_peer = socket.inet_aton("127.0.0.1") + struct.pack("!H", peer_port)

        class _TrackerHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                body = bencode_encode({b"interval": 60, b"peers": compact_peer})
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        tracker = ThreadingHTTPServer(("127.0.0.1", 0), _TrackerHandler)
        tr_thread = threading.Thread(target=tracker.serve_forever, daemon=True)
        tr_thread.start()

        torrent_path = os.path.join(self.temp_dir, "payload.torrent")
        with open(torrent_path, "wb") as f:
            f.write(bencode_encode({
                b"announce": f"http://127.0.0.1:{tracker.server_port}/announce".encode("ascii"),
                b"info": info_dict,
            }))

        out_folder = os.path.join(self.temp_dir, "out")
        done_evt = threading.Event()
        result = {}

        def _on_complete(tid, ok, err):
            result["ok"] = ok
            result["err"] = err
            done_evt.set()

        dl = TorrentDownloader(
            task_id="nf-torr-1",
            source=torrent_path,
            save_folder=out_folder,
            completion_callback=_on_complete,
        )
        try:
            dl.start_async()
            self.assertTrue(done_evt.wait(timeout=10.0), "Torrent download timed out")
            self.assertTrue(result.get("ok"), result)
            dest_file = os.path.join(out_folder, "payload.bin")
            self.assertTrue(os.path.isfile(dest_file))
            with open(dest_file, "rb") as f:
                self.assertEqual(f.read(), payload)
        finally:
            seeder.stop()
            tracker.shutdown()
            tracker.server_close()

    def test_03_magnet_metadata_fetch_and_multifile_manager_download(self):
        """Enqueue a magnet:? URI into DownloadManager, fetch BEP 9 metadata, and download multi-file swarm."""
        file1 = b"Alpha file contents --- " * 600
        file2 = b"Beta file contents --- " * 900
        combined = file1 + file2
        piece_len = 16384
        pieces_list = [combined[i : i + piece_len] for i in range(0, len(combined), piece_len)]
        pieces_hashes = b"".join(hashlib.sha1(p).digest() for p in pieces_list)

        info_dict = {
            b"name": b"MultiBundle",
            b"piece length": piece_len,
            b"pieces": pieces_hashes,
            b"files": [
                {b"length": len(file1), b"path": [b"sub", b"alpha.txt"]},
                {b"length": len(file2), b"path": [b"beta.bin"]},
            ],
        }
        info_bytes = bencode_encode(info_dict)
        info_hash_hex = hashlib.sha1(info_bytes).hexdigest()

        seeder = _MockPeerSeeder(info_bytes, piece_len, pieces_list)
        peer_port = seeder.start()

        magnet_uri = f"magnet:?xt=urn:btih:{info_hash_hex}&dn=MultiBundle&x.pe=127.0.0.1:{peer_port}"

        dl_dir = os.path.join(self.temp_dir, "downloads")
        db_path = os.path.join(self.temp_dir, "mgr.db")
        mgr = DownloadManager(downloads_folder=dl_dir, db_path=db_path)
        bridge = BridgeServer(manager=mgr, port=0)
        self.assertTrue(bridge.start())

        try:
            # Verify Native Host forwarding accepts magnet:? URIs cleanly
            resp = handle_native_payload(
                {"action": "enqueue", "url": magnet_uri},
                daemon_url=f"http://127.0.0.1:{bridge.port}",
            )
            self.assertTrue(resp.get("ok"), resp)
            job_id = resp["jobId"]

            deadline = time.time() + 10.0
            final_task = None
            while time.time() < deadline:
                t = mgr.storage.get_task(job_id)
                if t and t["status"] == "completed":
                    final_task = t
                    break
                if t and t["status"] == "error":
                    self.fail(f"Torrent task errored: {t.get('error_message')}")
                time.sleep(0.15)

            self.assertIsNotNone(final_task, "Magnet task did not complete in time")
            self.assertEqual(final_task["category"], "Torrent")
            with open(os.path.join(dl_dir, "MultiBundle", "sub", "alpha.txt"), "rb") as f1:
                self.assertEqual(f1.read(), file1)
            with open(os.path.join(dl_dir, "MultiBundle", "beta.bin"), "rb") as f2:
                self.assertEqual(f2.read(), file2)
        finally:
            mgr.shutdown()
            bridge.stop()
            seeder.stop()

    def test_04_choke_requeues_piece_and_raw_info_hash(self):
        """A mid-piece peer choke must requeue the piece; non-canonical info dict preserves raw SHA-1."""
        # Non-canonical raw info dict (unsorted keys: 'piece length' before 'name' and 'length')
        raw_info = b"d12:piece lengthi16384e4:name8:test.bin6:lengthi10e6:pieces20:" + (b"\x11" * 20) + b"e"
        raw_torrent = b"d8:announce4:http4:info" + raw_info + b"e"
        parsed = parse_torrent_bytes(raw_torrent)
        self.assertEqual(parsed["info_hash"], hashlib.sha1(raw_info).digest())

        payload = os.urandom(40 * 1024)
        piece_len = 16384
        pieces_list = [payload[i : i + piece_len] for i in range(0, len(payload), piece_len)]
        info_dict = {
            b"name": b"choke.bin",
            b"length": len(payload),
            b"piece length": piece_len,
            b"pieces": b"".join(hashlib.sha1(p).digest() for p in pieces_list),
        }
        info_bytes = bencode_encode(info_dict)
        seeder = _MockPeerSeeder(info_bytes, piece_len, pieces_list, choke_first_block=True)
        peer_port = seeder.start()

        torrent_path = os.path.join(self.temp_dir, "choke.torrent")
        with open(torrent_path, "wb") as f:
            f.write(bencode_encode({b"announce": b"http://127.0.0.1:9/announce", b"info": info_dict}))

        out_folder = os.path.join(self.temp_dir, "choke_out")
        done_evt = threading.Event()
        result = {}
        dl = TorrentDownloader(
            task_id="nf-choke-1",
            source=torrent_path,
            save_folder=out_folder,
            extra_peers=[("127.0.0.1", peer_port)],
            completion_callback=lambda tid, ok, err: (result.update({"ok": ok, "err": err}), done_evt.set()),
        )
        try:
            dl.start_async()
            self.assertTrue(done_evt.wait(timeout=10.0), "Choked torrent download stalled")
            self.assertTrue(result.get("ok"), result)
            with open(os.path.join(out_folder, "choke.bin"), "rb") as f:
                self.assertEqual(f.read(), payload)
        finally:
            seeder.stop()


if __name__ == "__main__":
    unittest.main()
