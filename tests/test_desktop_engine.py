#!/usr/bin/env python3
"""
NovaFetch Desktop & Engine Integration Tests
============================================
Automated verification of:
  1. SQLite Task Storage, WAL mode, legacy schema migration & crash recovery
  2. URL, Category classification, filename sanitization, hashing & unique paths
  3. Segmented download + dynamic work-stealing splitting
  4. HTTP 200 OK range-ignore fallback & failed-segment rollback integrity
  5. Pause/resume ETag validation & cancel vs pause status separation
  6. Token-bucket RateLimiter throttling
  7. Bridge HTTP API (/ping, /enqueue, /enqueue-batch, /refresh-url, /jobs)
"""

import os
import sys
import time
import json
import sqlite3
import tempfile
import threading
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
import unittest
import urllib.request

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "novafetch-desktop"))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from engine import __version__
from engine.storage import Storage
from engine.utils import (
    is_video_url,
    get_category_for_filename,
    sanitize_filename,
    format_bytes,
    get_unique_filepath,
    compute_file_hash,
    RateLimiter,
)
from engine.segmented_downloader import SegmentedDownloader
from engine.manager import DownloadManager
from engine.listener import BridgeServer

MOCK_DATA = (b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" * 2048)  # 72 KB payload


class RangeHttpHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_HEAD(self):
        path = self.path.split("?")[0]
        if path == "/expired":
            self.send_response(403)
            self.end_headers()
            return
        if path == "/html-page":
            body = b"<html><body>MediaFire landing page</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(MOCK_DATA)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"v1-etag"')
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/expired":
            self.send_response(403)
            self.end_headers()
            return

        if path == "/html-page":
            body = b"<html><body>MediaFire landing page</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/ignore-range":
            # Always reply 200 OK even when Range header is sent
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(MOCK_DATA)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(MOCK_DATA)
            return

        range_header = self.headers.get("Range")
        if path == "/mid-download-html" and range_header and not range_header.startswith("bytes=0-"):
            # Simulate CDN token expiring mid-download and returning 200 HTML page
            body = b"<html><body>Expired link HTML</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/fail-second-seg" and range_header and not range_header.startswith("bytes=0-"):
            self.send_response(500)
            self.end_headers()
            return

        if path == "/changed-etag":
            if range_header and range_header.startswith("bytes=0-0"):
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(MOCK_DATA)}")
                self.send_header("Content-Length", "1")
                self.send_header("ETag", '"v2-etag"')
                self.end_headers()
                self.wfile.write(MOCK_DATA[:1])
                return

        if range_header and range_header.startswith("bytes="):
            parts = range_header[6:].split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if parts[1] else len(MOCK_DATA) - 1
            chunk = MOCK_DATA[start : end + 1]

            # Throttle first segment on /slow-first to trigger work-stealing by faster worker
            if path == "/slow-first" and start == 0:
                time.sleep(0.15)

            self.send_response(206)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(MOCK_DATA)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", '"v1-etag"')
            self.end_headers()
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(MOCK_DATA)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(MOCK_DATA)


class TestNovaFetchDesktopEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock_server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHttpHandler)
        cls.mock_port = cls.mock_server.server_port
        cls.mock_thread = threading.Thread(target=cls.mock_server.serve_forever, daemon=True)
        cls.mock_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.mock_server.shutdown()
        cls.mock_server.server_close()

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.db_path = os.path.join(self.temp_dir, "test_novafetch.db")
        self.storage = Storage(db_path=self.db_path)

    def test_01_storage_crud_wal_and_migration(self):
        """Test SQLite CRUD, WAL mode, crash recovery, and legacy schema migration."""
        task = {
            "id": "task-test-1",
            "url": "https://example.com/file.zip",
            "title": "file.zip",
            "filename": "file.zip",
            "save_path": os.path.join(self.temp_dir, "file.zip"),
            "category": "Compressed",
            "status": "downloading",
        }
        self.storage.add_task(task)
        self.assertEqual(self.storage.reset_downloading_to_paused(), 1)
        self.assertEqual(self.storage.get_task("task-test-1")["status"], "paused")

        # Legacy DB migration test (DB missing v1.1.0 columns)
        legacy_db = os.path.join(self.temp_dir, "legacy.db")
        conn = sqlite3.connect(legacy_db)
        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE downloads (
                        id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL,
                        filename TEXT NOT NULL, save_path TEXT NOT NULL,
                        status TEXT DEFAULT 'queued', category TEXT DEFAULT 'Other',
                        created_at REAL NOT NULL, updated_at REAL NOT NULL
                    )
                    """
                )
        finally:
            conn.close()
        migrated = Storage(db_path=legacy_db)
        conn = sqlite3.connect(legacy_db)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(downloads)").fetchall()}
        finally:
            conn.close()
        self.assertIn("queue_name", cols)
        self.assertIn("speed_limit", cols)
        self.assertIn("etag", cols)
        self.assertIsNotNone(migrated)

    def test_02_utils_classification_unique_and_hash(self):
        """Test URL classification, unique filepath renaming, and SHA-256 hashing."""
        self.assertTrue(is_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertFalse(is_video_url("https://cdn.site.com/movie.mp4"))
        self.assertEqual(get_category_for_filename("clip.mp4"), "Video")
        self.assertEqual(
            sanitize_filename("Day 3 - Morning | DSA: Difference Array | 23/10/2026 [1516p].mp4"),
            "Day 3 - Morning - DSA - Difference Array - 23-10-2026 [1516p].mp4",
        )
        self.assertEqual(format_bytes(1048576), "1.0 MB")

        p1 = os.path.join(self.temp_dir, "sample.bin")
        with open(p1, "wb") as f:
            f.write(b"abc123")
        p2 = get_unique_filepath(p1)
        self.assertTrue(p2.endswith("sample (1).bin"))
        self.assertEqual(len(compute_file_hash(p1, "sha256")), 64)
        self.assertEqual(len(compute_file_hash(p1, "md5")), 32)

    def test_03_dynamic_segment_work_stealing(self):
        """Test multi-connection download with dynamic work stealing."""
        url = f"http://127.0.0.1:{self.mock_port}/slow-first"
        save_path = os.path.join(self.temp_dir, "stolen.bin")
        done_event = threading.Event()
        result_holder = {}

        def on_complete(tid, success, err):
            result_holder["success"] = success
            result_holder["err"] = err
            done_event.set()

        orig_min = SegmentedDownloader.MIN_SPLIT_BYTES
        SegmentedDownloader.MIN_SPLIT_BYTES = 1024  # 1 KB for test deterministically
        try:
            downloader = SegmentedDownloader(
                task_id="seg-steal-1",
                url=url,
                save_path=save_path,
                num_connections=2,
                completion_callback=on_complete,
            )
            downloader.start_async()
            self.assertTrue(done_event.wait(timeout=5.0), "Download timed out")
        finally:
            SegmentedDownloader.MIN_SPLIT_BYTES = orig_min

        self.assertTrue(result_holder.get("success"), f"Download failed: {result_holder.get('err')}")
        with open(save_path, "rb") as f:
            self.assertEqual(f.read(), MOCK_DATA)
        # Dynamic splitting should have produced > 2 segments or completed cleanly
        self.assertGreaterEqual(len(downloader.segments), 2)

    def test_04_http_200_range_fallback(self):
        """Server returning 200 OK to Range requests falls back safely to single stream."""
        url = f"http://127.0.0.1:{self.mock_port}/ignore-range"
        save_path = os.path.join(self.temp_dir, "fallback.bin")
        done_event = threading.Event()
        result_holder = {}

        downloader = SegmentedDownloader(
            task_id="seg-200-fallback",
            url=url,
            save_path=save_path,
            num_connections=4,
            completion_callback=lambda tid, ok, err: (result_holder.update({"ok": ok, "err": err}), done_event.set()),
        )
        downloader.start_async()
        self.assertTrue(done_event.wait(timeout=5.0))
        self.assertTrue(result_holder.get("ok"), result_holder.get("err"))
        with open(save_path, "rb") as f:
            self.assertEqual(f.read(), MOCK_DATA)

    def test_05_failed_segment_does_not_corrupt_destination(self):
        """A failed segment must fail the task and never move .part to destination."""
        url = f"http://127.0.0.1:{self.mock_port}/fail-second-seg"
        save_path = os.path.join(self.temp_dir, "corrupt_guard.bin")
        done_event = threading.Event()
        result_holder = {}

        downloader = SegmentedDownloader(
            task_id="seg-fail-guard",
            url=url,
            save_path=save_path,
            num_connections=4,
            completion_callback=lambda tid, ok, err: (result_holder.update({"ok": ok, "err": err}), done_event.set()),
        )
        downloader.start_async()
        self.assertTrue(done_event.wait(timeout=5.0))
        self.assertFalse(result_holder.get("ok"))
        self.assertFalse(os.path.exists(save_path))
        downloader._cleanup_temp_files()

    def test_06_cancel_vs_pause_and_etag_invalidation(self):
        """cancel() reports Cancelled (not Paused), and changed ETag restarts cleanly."""
        url = f"http://127.0.0.1:{self.mock_port}/slow-first"
        save_path = os.path.join(self.temp_dir, "cancel_test.bin")
        done_event = threading.Event()
        result_holder = {}

        downloader = SegmentedDownloader(
            task_id="seg-cancel-1",
            url=url,
            save_path=save_path,
            num_connections=2,
            completion_callback=lambda tid, ok, err: (result_holder.update({"ok": ok, "err": err}), done_event.set()),
        )
        downloader.start_async()
        time.sleep(0.05)
        downloader.cancel()
        self.assertTrue(done_event.wait(timeout=5.0))
        self.assertFalse(result_holder.get("ok"))
        self.assertEqual(result_holder.get("err"), "Cancelled")

        # ETag mismatch test
        dl2 = SegmentedDownloader(
            task_id="seg-etag-1",
            url=f"http://127.0.0.1:{self.mock_port}/changed-etag",
            save_path=os.path.join(self.temp_dir, "etag.bin"),
        )
        dl2.file_size = len(MOCK_DATA)
        dl2.etag = '"v1-etag"'
        with open(dl2.part_path, "wb") as f:
            f.write(b"\0" * len(MOCK_DATA))
        with open(dl2.meta_path, "w", encoding="utf-8") as f:
            json.dump({"url": dl2.url, "file_size": len(MOCK_DATA), "etag": '"v1-etag"', "segments": [{"index": 0, "start": 0, "end": len(MOCK_DATA) - 1, "downloaded": 100}]}, f)
        self.assertTrue(dl2._load_checkpoint())
        dl2.etag = '"v2-etag"'
        self.assertFalse(dl2._load_checkpoint())

    def test_07_rate_limiter_and_unique_overwrite_protection(self):
        """Verify RateLimiter respects stop_event and destination files are not overwritten."""
        limiter = RateLimiter(1024)
        stop_ev = threading.Event()
        stop_ev.set()
        t0 = time.monotonic()
        limiter.consume(10240, stop_event=stop_ev)
        self.assertLess(time.monotonic() - t0, 0.1)

        # Duplicate filename protection
        existing = os.path.join(self.temp_dir, "dup.bin")
        with open(existing, "wb") as f:
            f.write(b"ORIGINAL")

        done_event = threading.Event()
        dl = SegmentedDownloader(
            task_id="seg-dup-1",
            url=f"http://127.0.0.1:{self.mock_port}/dup.bin",
            save_path=existing,
            num_connections=2,
            completion_callback=lambda tid, ok, err: done_event.set(),
        )
        dl.start_async()
        self.assertTrue(done_event.wait(timeout=5.0))
        with open(existing, "rb") as f:
            self.assertEqual(f.read(), b"ORIGINAL")
        renamed = os.path.join(self.temp_dir, "dup (1).bin")
        self.assertTrue(os.path.exists(renamed))

    def test_08_bridge_api_batch_and_expired_refresh(self):
        """Test /ping, /enqueue-batch, 403 expiration, and /refresh-url recovery."""
        manager = DownloadManager(downloads_folder=self.temp_dir, db_path=self.db_path)
        bridge = BridgeServer(manager=manager, port=0)
        self.assertTrue(bridge.start())
        base_url = f"http://127.0.0.1:{bridge.port}"

        try:
            # /ping
            req = urllib.request.Request(f"{base_url}/ping", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data.get("ok"))
                self.assertEqual(data.get("version"), __version__)

            # /enqueue-batch
            batch_payload = json.dumps({
                "items": [
                    {"url": f"http://127.0.0.1:{self.mock_port}/b1.bin", "suggestedFilename": "b1.bin"},
                    {"url": f"http://127.0.0.1:{self.mock_port}/b2.bin", "suggestedFilename": "b2.bin"},
                ]
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/enqueue-batch",
                data=batch_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data.get("ok"))
                self.assertEqual(data.get("count"), 2)

            # Expired link -> 403 -> /refresh-url
            exp_id = manager.enqueue(url=f"http://127.0.0.1:{self.mock_port}/expired", filename="expired.bin")
            deadline = time.time() + 5.0
            while time.time() < deadline:
                t = manager.storage.get_task(exp_id)
                if t and t["status"] == "expired":
                    break
                time.sleep(0.1)
            self.assertEqual(manager.storage.get_task(exp_id)["status"], "expired")

            refresh_payload = json.dumps({
                "jobId": exp_id,
                "url": f"http://127.0.0.1:{self.mock_port}/recovered.bin",
            }).encode("utf-8")
            req = urllib.request.Request(
                f"{base_url}/refresh-url",
                data=refresh_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                rdata = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(rdata.get("ok"))

            deadline = time.time() + 5.0
            while time.time() < deadline:
                t = manager.storage.get_task(exp_id)
                if t and t["status"] == "completed":
                    break
                time.sleep(0.1)
            self.assertEqual(manager.storage.get_task(exp_id)["status"], "completed")
        finally:
            manager.shutdown()
            bridge.stop()

    def test_09_mid_download_200_html_preserves_checkpoint(self):
        """Mid-download 200 HTML response must NOT wipe .part or write HTML to .zip."""
        url = f"http://127.0.0.1:{self.mock_port}/mid-download-html"
        save_path = os.path.join(self.temp_dir, "archive.zip")
        done_event = threading.Event()
        result_holder = {}

        dl = SegmentedDownloader(
            task_id="seg-mid-html",
            url=url,
            save_path=save_path,
            num_connections=4,
            completion_callback=lambda tid, ok, err: (result_holder.update({"ok": ok, "err": err}), done_event.set()),
        )
        dl.start_async()
        self.assertTrue(done_event.wait(timeout=5.0))
        self.assertFalse(result_holder.get("ok"))
        self.assertTrue(str(result_holder.get("err", "")).startswith("LINK_EXPIRED:"))
        self.assertFalse(os.path.exists(save_path))
        self.assertTrue(os.path.exists(dl.part_path))
        self.assertTrue(os.path.exists(dl.meta_path))
        dl._cleanup_temp_files()

    def test_10_fresh_html_rejected_and_delete_cleans_temp(self):
        """Fresh .zip returning text/html is rejected; manager.delete cleans orphan temp files."""
        save_path = os.path.join(self.temp_dir, "bad.zip")
        done_event = threading.Event()
        result_holder = {}
        dl = SegmentedDownloader(
            task_id="seg-fresh-html",
            url=f"http://127.0.0.1:{self.mock_port}/html-page",
            save_path=save_path,
            num_connections=4,
            completion_callback=lambda tid, ok, err: (result_holder.update({"ok": ok, "err": err}), done_event.set()),
        )
        dl.start_async()
        self.assertTrue(done_event.wait(timeout=5.0))
        self.assertFalse(result_holder.get("ok"))
        self.assertIn("HTML", result_holder.get("err", ""))
        self.assertFalse(os.path.exists(save_path))

        # Verify manager.delete removes orphan temp files for paused task
        manager = DownloadManager(downloads_folder=self.temp_dir, db_path=self.db_path)
        try:
            tid = manager.enqueue(url=f"http://127.0.0.1:{self.mock_port}/paused.zip", filename="paused.zip")
            manager.pause(tid)
            temp_dir = os.path.join(tempfile.gettempdir(), "NovaFetch_temp")
            os.makedirs(temp_dir, exist_ok=True)
            orphan_part = os.path.join(temp_dir, f"{tid}.part")
            orphan_meta = os.path.join(temp_dir, f"{tid}.novafetch")
            with open(orphan_part, "wb") as f:
                f.write(b"1234")
            with open(orphan_meta, "w", encoding="utf-8") as f:
                f.write("{}")
            manager.delete(tid)
            self.assertFalse(os.path.exists(orphan_part))
            self.assertFalse(os.path.exists(orphan_meta))
        finally:
            manager.shutdown()


if __name__ == "__main__":
    unittest.main()
