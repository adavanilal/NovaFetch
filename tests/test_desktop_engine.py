#!/usr/bin/env python3
"""
NovaFetch Desktop & Engine Integration Tests
============================================
Automated verification of:
  1. SQLite Task Storage
  2. URL & Category Classification
  3. Segment State & Range Division
  4. Local HTTP Bridge (/ping, /enqueue, /jobs)
  5. Multi-connection segmented downloading against local HTTP server
"""

import os
import sys
import time
import json
import socket
import tempfile
import threading
from http.server import HTTPServer, BaseHTTPRequestHandler
import unittest
import urllib.request

# Put novafetch-desktop on path
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "novafetch-desktop"))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from engine.storage import Storage
from engine.utils import is_video_url, get_category_for_filename, sanitize_filename, format_bytes
from engine.segmented_downloader import SegmentState, SegmentedDownloader
from engine.manager import DownloadManager
from engine.listener import BridgeServer

# ── Local Mock HTTP Server with Byte-Range Support ────────────────────────────

MOCK_DATA = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" * 1024  # 36 KB sample payload

class RangeHttpHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(MOCK_DATA)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            parts = range_header[6:].split("-")
            start = int(parts[0]) if parts[0] else 0
            end = int(parts[1]) if parts[1] else len(MOCK_DATA) - 1
            chunk = MOCK_DATA[start : end + 1]

            self.send_response(206)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(MOCK_DATA)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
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
        # Start local range server on ephemeral port
        cls.mock_server = HTTPServer(("127.0.0.1", 0), RangeHttpHandler)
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

    def test_01_storage_crud(self):
        """Test task creation, updates, and filtering in SQLite."""
        task = {
            "id": "task-test-1",
            "url": "https://example.com/file.zip",
            "title": "file.zip",
            "filename": "file.zip",
            "save_path": os.path.join(self.temp_dir, "file.zip"),
            "category": "Compressed",
            "status": "queued",
        }
        self.storage.add_task(task)

        retrieved = self.storage.get_task("task-test-1")
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved["filename"], "file.zip")
        self.assertEqual(retrieved["status"], "queued")

        # Update progress
        self.storage.update_task("task-test-1", status="downloading", progress=55.5, speed=1024000)
        updated = self.storage.get_task("task-test-1")
        self.assertEqual(updated["status"], "downloading")
        self.assertAlmostEqual(updated["progress"], 55.5)
        self.assertEqual(updated["speed"], 1024000)

        # Filtering
        by_cat = self.storage.list_tasks(category="Compressed")
        self.assertEqual(len(by_cat), 1)

        by_other_cat = self.storage.list_tasks(category="Video")
        self.assertEqual(len(by_other_cat), 0)

    def test_02_utils_classification(self):
        """Test video detection, categorizing, and sanitization."""
        self.assertTrue(is_video_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_video_url("https://vimeo.com/12345678"))
        # Direct .mp4 files on general hosts use the multi-connection segmented HTTP engine
        self.assertFalse(is_video_url("https://cdn.site.com/movie.mp4"))
        self.assertFalse(is_video_url("https://cdn.site.com/archive.zip"))

        self.assertEqual(get_category_for_filename("clip.mp4"), "Video")
        self.assertEqual(get_category_for_filename("song.flac"), "Music")
        self.assertEqual(get_category_for_filename("archive.7z"), "Compressed")
        self.assertEqual(get_category_for_filename("document.pdf"), "Document")
        self.assertEqual(get_category_for_filename("installer.exe"), "Program")

        self.assertEqual(
            sanitize_filename("Day 3 - Morning | DSA: Difference Array | 23/10/2026 [1516p].mp4"),
            "Day 3 - Morning - DSA - Difference Array - 23-10-2026 [1516p].mp4"
        )
        self.assertEqual(format_bytes(1048576), "1.0 MB")

    def test_03_segment_division_and_download(self):
        """Test multi-connection segmented download against local range server."""
        url = f"http://127.0.0.1:{self.mock_port}/testfile.bin"
        save_path = os.path.join(self.temp_dir, "downloaded.bin")

        done_event = threading.Event()
        result_holder = {}

        def on_complete(tid, success, err):
            result_holder["success"] = success
            result_holder["err"] = err
            done_event.set()

        downloader = SegmentedDownloader(
            task_id="seg-task-1",
            url=url,
            save_path=save_path,
            num_connections=4,
            completion_callback=on_complete,
        )
        downloader.start_async()

        # Wait up to 5 seconds
        self.assertTrue(done_event.wait(timeout=5.0), "Download timed out")
        self.assertTrue(result_holder.get("success"), f"Download failed: {result_holder.get('err')}")
        self.assertTrue(os.path.exists(save_path))

        with open(save_path, "rb") as f:
            downloaded_bytes = f.read()

        self.assertEqual(len(downloaded_bytes), len(MOCK_DATA))
        self.assertEqual(downloaded_bytes, MOCK_DATA)

    def test_04_bridge_server_api(self):
        """Test Bridge HTTP server /ping, /enqueue, and /jobs."""
        manager = DownloadManager(downloads_folder=self.temp_dir)
        # Use port 7879 for test to avoid conflict with active app
        bridge = BridgeServer(manager=manager, port=7879)
        bridge.start()
        time.sleep(0.3)

        try:
            # Test /ping
            req = urllib.request.Request("http://127.0.0.1:7879/ping", data=b"", method="POST")
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data.get("ok"))
                self.assertEqual(data.get("daemon"), "novafetch-desktop")

            # Test /enqueue
            payload = json.dumps({
                "url": f"http://127.0.0.1:{self.mock_port}/package.zip",
                "suggestedFilename": "package.zip",
                "referrer": "https://example.com",
            }).encode("utf-8")

            req = urllib.request.Request(
                "http://127.0.0.1:7879/enqueue",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST"
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data.get("ok"))
                self.assertTrue(data.get("jobId", "").startswith("nf-"))

            # Test /jobs
            req = urllib.request.Request("http://127.0.0.1:7879/jobs", method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                jobs = json.loads(resp.read().decode("utf-8"))
                self.assertIsInstance(jobs, list)
                self.assertGreaterEqual(len(jobs), 1)

        finally:
            bridge.stop()


if __name__ == "__main__":
    unittest.main()
