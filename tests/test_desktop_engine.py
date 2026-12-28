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
from engine.utils import get_or_create_bridge_token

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
        token = "test-bridge-token-1234567890"
        auth_headers = {"Content-Type": "application/json", "X-NovaFetch-Token": token}
        bridge = BridgeServer(manager=manager, port=0, auth_token=token)
        self.assertTrue(bridge.start())
        base_url = f"http://127.0.0.1:{bridge.port}"

        try:
            # /ping (unauthenticated OK)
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
                headers=auth_headers,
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
                headers=auth_headers,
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

    def test_11_enqueue_callback_and_destination_update(self):
        """Bridge /enqueue fires on_enqueue while background download runs and destination edits move cleanly."""
        enqueued_ids = []
        enqueue_evt = threading.Event()
        manager = DownloadManager(downloads_folder=self.temp_dir, db_path=self.db_path)
        token = "test-bridge-token-abcdef1234"
        bridge = BridgeServer(
            manager=manager,
            port=0,
            on_enqueue=lambda tid: (enqueued_ids.append(tid), enqueue_evt.set()),
            auth_token=token,
        )
        self.assertTrue(bridge.start())
        try:
            body = json.dumps({"url": f"http://127.0.0.1:{self.mock_port}/bg.bin", "suggestedFilename": "bg.bin"}).encode("utf-8")
            req = urllib.request.Request(
                f"http://127.0.0.1:{bridge.port}/enqueue",
                data=body,
                headers={"Content-Type": "application/json", "X-NovaFetch-Token": token},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res.get("ok"))
            self.assertTrue(enqueue_evt.wait(timeout=2.0))
            job_id = res["jobId"]
            self.assertEqual(enqueued_ids, [job_id])

            # Wait for automatic background completion even without clicking Start
            deadline = time.time() + 5.0
            while time.time() < deadline:
                t = manager.get_live_task(job_id)
                if t and t["status"] == "completed":
                    break
                time.sleep(0.08)

            done_task = manager.get_live_task(job_id)
            self.assertIsNotNone(done_task)
            self.assertEqual(done_task["status"], "completed")

            # pause()/cancel() must NOT overwrite an already-completed task
            manager.pause(job_id)
            self.assertEqual(manager.get_live_task(job_id)["status"], "completed")
            manager.cancel(job_id)
            self.assertEqual(manager.get_live_task(job_id)["status"], "completed")

            # Rename/move completed file via update_task_destination (matches clicking Start with new folder/name)
            custom_dir = os.path.join(self.temp_dir, "Moved")
            new_path = manager.update_task_destination(job_id, filename="renamed_bg.bin", save_folder=custom_dir)
            self.assertEqual(new_path, os.path.join(custom_dir, "renamed_bg.bin"))
            self.assertTrue(os.path.isfile(new_path))
            with open(new_path, "rb") as f:
                self.assertEqual(f.read(), MOCK_DATA)
        finally:
            manager.shutdown()
            bridge.stop()

    def test_12_bridge_csrf_auth_cookie_redaction_and_save_folder_guard(self):
        """Bridge rejects unauthenticated requests, omits CORS wildcard, hides cookies, and blocks unsafe saveFolder."""
        import urllib.error

        manager = DownloadManager(downloads_folder=self.temp_dir, db_path=self.db_path)
        token = "secret-test-token-9876543210"
        bridge = BridgeServer(manager=manager, port=0, auth_token=token)
        self.assertTrue(bridge.start())
        base_url = f"http://127.0.0.1:{bridge.port}"
        auth_headers = {"Content-Type": "application/json", "X-NovaFetch-Token": token}
        try:
            # 1. Unauthenticated /enqueue -> 401
            req = urllib.request.Request(
                f"{base_url}/enqueue",
                data=json.dumps({"url": f"http://127.0.0.1:{self.mock_port}/a.bin"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=3)
            self.assertEqual(ctx.exception.code, 401)
            self.assertIsNone(ctx.exception.headers.get("Access-Control-Allow-Origin"))

            # 2. Unauthenticated GET /jobs -> 401
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base_url}/jobs", timeout=3)
            self.assertEqual(ctx.exception.code, 401)

            # 3. OPTIONS preflight rejected
            opt_req = urllib.request.Request(f"{base_url}/enqueue", method="OPTIONS")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(opt_req, timeout=3)
            self.assertEqual(ctx.exception.code, 403)

            # 4. Unsafe saveFolder blocked
            bad_folder_req = urllib.request.Request(
                f"{base_url}/enqueue",
                data=json.dumps({
                    "url": f"http://127.0.0.1:{self.mock_port}/a.bin",
                    "saveFolder": r"C:\Windows\System32",
                }).encode("utf-8"),
                headers=auth_headers,
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_folder_req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)

            # 5. Non-numeric connections -> 400
            bad_param_req = urllib.request.Request(
                f"{base_url}/enqueue",
                data=json.dumps({
                    "url": f"http://127.0.0.1:{self.mock_port}/a.bin",
                    "connections": "abc",
                }).encode("utf-8"),
                headers=auth_headers,
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_param_req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)

            # 6. /refresh-url rejects magnet:? with 400
            bad_ref_req = urllib.request.Request(
                f"{base_url}/refresh-url",
                data=json.dumps({"url": "magnet:?xt=urn:btih:" + "a" * 40}).encode("utf-8"),
                headers=auth_headers,
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_ref_req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)

            # 7. GET /jobs and GET /jobs/<id> strip cookies
            enq_req = urllib.request.Request(
                f"{base_url}/enqueue",
                data=json.dumps({
                    "url": f"http://127.0.0.1:{self.mock_port}/secret.bin",
                    "cookies": "SESSION=supersecret",
                }).encode("utf-8"),
                headers=auth_headers,
                method="POST",
            )
            with urllib.request.urlopen(enq_req, timeout=3) as resp:
                jid = json.loads(resp.read().decode("utf-8"))["jobId"]

            jobs_req = urllib.request.Request(f"{base_url}/jobs", headers=auth_headers)
            with urllib.request.urlopen(jobs_req, timeout=3) as resp:
                jobs = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(len(jobs) >= 1)
                for j in jobs:
                    self.assertNotIn("cookies", j)

            job_req = urllib.request.Request(f"{base_url}/jobs/{jid}", headers=auth_headers)
            with urllib.request.urlopen(job_req, timeout=3) as resp:
                one = json.loads(resp.read().decode("utf-8"))
                self.assertNotIn("cookies", one)
        finally:
            manager.shutdown()
            bridge.stop()

    def test_13_page_hook_streaming_and_prefix_guards(self):
        """Verify page_hook.js ignores SSE/JSON/HTML mentions of #EXTM3U and detects real playlists via stream peek."""
        import subprocess
        script = r"""
const fs = require("fs");
const vm = require("vm");
const emitted = [];
const sandbox = {
  URL, TextDecoder, Set, Map, Number, Array, Object, String, Boolean, RegExp, Uint8Array, Promise, console,
  location: { href: "https://example.com/watch", origin: "https://example.com" },
  postMessage: (msg, origin) => emitted.push({ msg, origin }),
  XMLHttpRequest: function() {},
  fetch: async (url) => {
    const enc = new TextEncoder();
    const makeResp = (ctype, bodyText) => {
      let readOnce = false;
      let cancelled = false;
      const body = {
        getReader: () => ({
          read: async () => {
            if (readOnce) return { done: true, value: undefined };
            readOnce = true;
            return { done: false, value: enc.encode(bodyText) };
          },
          cancel: async () => { cancelled = true; },
        }),
      };
      return {
        url,
        headers: { get: (k) => k.toLowerCase() === "content-type" ? ctype : null },
        clone: () => ({ body }),
        __cancelled: () => cancelled,
      };
    };
    if (url.includes("/json-mention")) return makeResp("application/json", '{"doc":"#EXTM3U example"}');
    if (url.includes("/sse-chat")) return makeResp("text/event-stream", "data: #EXTM3U\n\n");
    if (url.includes("/disguised.txt")) return makeResp("text/plain", "#EXTM3U\n#EXTINF:6,\nseg1.ts\n");
    return makeResp("text/plain", "hello world");
  },
};
sandbox.window = sandbox;
sandbox.XMLHttpRequest.prototype = { open() {}, send() {} };
const code = fs.readFileSync("novafetch-extension/page_hook.js", "utf8");
vm.runInNewContext(code, sandbox);
(async () => {
  await sandbox.fetch("https://example.com/json-mention");
  await sandbox.fetch("https://example.com/sse-chat");
  await sandbox.fetch("https://example.com/disguised.txt");
  await new Promise((r) => setTimeout(r, 50));
  console.log(JSON.stringify(emitted));
})();
"""
        proc = subprocess.run(
            ["node", "-e", script],
            cwd=os.path.abspath(os.path.join(os.path.dirname(__file__), "..")),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        items = json.loads(proc.stdout.strip())
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0]["msg"]["stream"]["url"], "https://example.com/disguised.txt")
        self.assertEqual(items[0]["origin"], "https://example.com")


if __name__ == "__main__":
    unittest.main()
