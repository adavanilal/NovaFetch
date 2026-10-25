"""
NovaFetch Segmented Download Engine
===================================
High-speed multi-connection segmented HTTP/HTTPS downloader with
byte-range validation, resume checkpoints, and direct sparse-write assembly.
"""

import os
import re
import json
import time
import shutil
import tempfile
import threading
from typing import Optional, Callable, Dict, Any, List
from urllib.parse import urlparse, unquote
import requests

from .utils import sanitize_filename, format_bytes, format_speed

class SegmentState:
    def __init__(self, index: int, start: int, end: int, downloaded: int = 0):
        self.index = index
        self.start = start          # Absolute start offset
        self.end = end              # Absolute end offset (inclusive)
        self.downloaded = downloaded
        self.status = "queued"      # queued, downloading, completed, failed
        self.error: Optional[str] = None

    @property
    def total_bytes(self) -> int:
        return (self.end - self.start) + 1 if self.end >= self.start else 0

    @property
    def progress_pct(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.downloaded / self.total_bytes) * 100.0)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "start": self.start,
            "end": self.end,
            "downloaded": self.downloaded,
            "total": self.total_bytes,
            "status": self.status,
            "progress": self.progress_pct,
        }


class SegmentedDownloader:
    def __init__(
        self,
        task_id: str,
        url: str,
        save_path: str,
        num_connections: int = 4,
        headers: Optional[Dict[str, str]] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        completion_callback: Optional[Callable[[str, bool, Optional[str]], None]] = None,
    ):
        self.task_id = task_id
        self.url = url
        self.save_path = save_path
        temp_dir = os.path.join(tempfile.gettempdir(), "NovaFetch_temp")
        os.makedirs(temp_dir, exist_ok=True)
        self.meta_path = os.path.join(temp_dir, f"{task_id}.novafetch")
        self.part_path = os.path.join(temp_dir, f"{task_id}.part")
        self.num_connections = max(1, min(num_connections, 16))
        self.custom_headers = headers or {}
        self.progress_callback = progress_callback
        self.completion_callback = completion_callback

        self.file_size = 0
        self.accepts_ranges = False
        self.etag: Optional[str] = None
        self.segments: List[SegmentState] = []

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._lock = threading.Lock()
        self._active_threads: List[threading.Thread] = []

        self.downloaded_bytes = 0
        self.speed = 0.0
        self.eta = 0
        self._last_speed_time = time.time()
        self._last_speed_bytes = 0

    def pause(self) -> None:
        self._pause_event.set()
        self._save_checkpoint()

    def cancel(self) -> None:
        self._stop_event.set()
        self._pause_event.set()
        self._cleanup_temp_files()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def start_async(self) -> threading.Thread:
        t = threading.Thread(target=self._run, name=f"Downloader-{self.task_id}", daemon=True)
        t.start()
        return t

    def _cleanup_temp_files(self) -> None:
        for p in [self.meta_path, self.part_path]:
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

    def _save_checkpoint(self) -> None:
        try:
            with self._lock:
                data = {
                    "task_id": self.task_id,
                    "url": self.url,
                    "file_size": self.file_size,
                    "etag": self.etag,
                    "accepts_ranges": self.accepts_ranges,
                    "segments": [s.to_dict() for s in self.segments],
                }
            with open(self.meta_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
        except Exception:
            pass

    def _load_checkpoint(self) -> bool:
        if not os.path.exists(self.meta_path) or not os.path.exists(self.part_path):
            return False
        try:
            with open(self.meta_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("url") != self.url or data.get("file_size") != self.file_size:
                return False
            self.segments = [
                SegmentState(
                    index=s["index"],
                    start=s["start"],
                    end=s["end"],
                    downloaded=s["downloaded"],
                )
                for s in data.get("segments", [])
            ]
            self.downloaded_bytes = sum(s.downloaded for s in self.segments)
            return True
        except Exception:
            return False

    def _probe_server(self) -> None:
        """Inspect headers to determine range support, Content-Length, and filename."""
        req_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            **self.custom_headers,
        }
        try:
            resp = requests.head(self.url, headers=req_headers, allow_redirects=True, timeout=15)
            # If server forbids HEAD or doesn't return headers, try 1-byte GET
            if resp.status_code >= 400 or "content-length" not in resp.headers:
                test_headers = {**req_headers, "Range": "bytes=0-0"}
                resp = requests.get(self.url, headers=test_headers, stream=True, timeout=15)

            self.etag = resp.headers.get("ETag")
            cr = resp.headers.get("Content-Range")
            ar = resp.headers.get("Accept-Ranges", "").lower()

            if cr and "/" in cr:
                # E.g. bytes 0-0/123456
                total_str = cr.split("/")[-1].strip()
                if total_str.isdigit():
                    self.file_size = int(total_str)
                    self.accepts_ranges = True
            elif "content-length" in resp.headers:
                self.file_size = int(resp.headers["content-length"])
                self.accepts_ranges = ("bytes" in ar) or (resp.status_code == 206)

            # Check filename in Content-Disposition if not already specified
            cd = resp.headers.get("Content-Disposition", "")
            if cd and "filename=" in cd:
                m = re.search(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';\r\n]+)', cd, re.IGNORECASE)
                if m:
                    extracted = sanitize_filename(m.group(1))
                    parent = os.path.dirname(self.save_path)
                    self.save_path = os.path.join(parent, extracted)
        except Exception as exc:
            pass

    def _run(self) -> None:
        try:
            self._probe_server()

            if self.is_stopped() or self.is_paused():
                return

            if self.accepts_ranges and self.file_size > 0 and self.num_connections > 1:
                self._run_segmented()
            else:
                self._run_single_stream()

            if self.is_paused():
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "Paused")
                return

            if self.is_stopped():
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "Cancelled")
                return

            # Finalize: move completed .part file to user's destination save_path
            if os.path.exists(self.part_path):
                os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
                if os.path.exists(self.save_path):
                    try:
                        os.remove(self.save_path)
                    except Exception:
                        pass
                shutil.move(self.part_path, self.save_path)
                self._cleanup_temp_files()

            if self.completion_callback:
                self.completion_callback(self.task_id, True, None)

        except Exception as exc:
            if self.completion_callback:
                self.completion_callback(self.task_id, False, str(exc))

    def _run_segmented(self) -> None:
        """Divide into N ranges and download concurrently with direct file seeks."""
        os.makedirs(os.path.dirname(self.save_path), exist_ok=True)

        resumed = self._load_checkpoint()
        if not resumed:
            # Pre-allocate sparse/zeroed part file
            with open(self.part_path, "wb") as f:
                f.seek(self.file_size - 1)
                f.write(b"\0")

            chunk_size = self.file_size // self.num_connections
            self.segments = []
            for i in range(self.num_connections):
                start = i * chunk_size
                end = (start + chunk_size - 1) if (i < self.num_connections - 1) else (self.file_size - 1)
                self.segments.append(SegmentState(i, start, end))

        threads = []
        for segment in self.segments:
            if segment.downloaded >= segment.total_bytes:
                segment.status = "completed"
                continue
            t = threading.Thread(target=self._worker, args=(segment,), daemon=True)
            threads.append(t)
            t.start()

        self._active_threads = threads

        # Monitor loop
        while any(t.is_alive() for t in threads):
            if self.is_stopped() or self.is_paused():
                break
            self._update_metrics()
            time.sleep(0.3)

        for t in threads:
            t.join(timeout=1.0)

        self._update_metrics()

    def _worker(self, segment: SegmentState) -> None:
        segment.status = "downloading"
        chunk_buf_size = 64 * 1024  # 64 KB

        current_offset = segment.start + segment.downloaded
        if current_offset > segment.end:
            segment.status = "completed"
            return

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Range": f"bytes={current_offset}-{segment.end}",
            **self.custom_headers,
        }

        try:
            with requests.get(self.url, headers=headers, stream=True, timeout=20) as resp:
                if resp.status_code not in (200, 206):
                    segment.status = "failed"
                    segment.error = f"HTTP {resp.status_code}"
                    return

                with open(self.part_path, "r+b") as f:
                    f.seek(current_offset)
                    for chunk in resp.iter_content(chunk_size=chunk_buf_size):
                        if self.is_stopped() or self.is_paused():
                            return
                        if not chunk:
                            continue
                        f.write(chunk)
                        chunk_len = len(chunk)
                        segment.downloaded += chunk_len
                        with self._lock:
                            self.downloaded_bytes += chunk_len

            segment.status = "completed"
        except Exception as exc:
            segment.status = "failed"
            segment.error = str(exc)

    def _run_single_stream(self) -> None:
        """Fallback single-stream streaming download."""
        os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            **self.custom_headers,
        }

        mode = "wb"
        start_byte = 0
        if os.path.exists(self.part_path) and self.accepts_ranges:
            start_byte = os.path.getsize(self.part_path)
            if start_byte > 0:
                headers["Range"] = f"bytes={start_byte}-"
                mode = "ab"
                self.downloaded_bytes = start_byte

        with requests.get(self.url, headers=headers, stream=True, timeout=30) as resp:
            if resp.status_code not in (200, 206):
                raise RuntimeError(f"Server returned status {resp.status_code}")

            if not self.file_size:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    self.file_size = int(cl) + start_byte

            with open(self.part_path, mode) as f:
                for chunk in resp.iter_content(chunk_size=64 * 1024):
                    if self.is_stopped() or self.is_paused():
                        return
                    if not chunk:
                        continue
                    f.write(chunk)
                    chunk_len = len(chunk)
                    self.downloaded_bytes += chunk_len
                    self._update_metrics()

    def _update_metrics(self) -> None:
        now = time.time()
        elapsed = now - self._last_speed_time
        if elapsed >= 0.5:
            delta = self.downloaded_bytes - self._last_speed_bytes
            current_rate = delta / elapsed
            # Smooth speed with moving average
            self.speed = (0.7 * self.speed) + (0.3 * current_rate) if self.speed > 0 else current_rate
            self._last_speed_time = now
            self._last_speed_bytes = self.downloaded_bytes

            if self.file_size > 0 and self.speed > 0:
                remaining = max(0, self.file_size - self.downloaded_bytes)
                self.eta = int(remaining / self.speed)
            else:
                self.eta = 0

            pct = (self.downloaded_bytes / self.file_size * 100.0) if self.file_size > 0 else 0.0

            if self.progress_callback:
                self.progress_callback({
                    "task_id": self.task_id,
                    "downloaded_bytes": self.downloaded_bytes,
                    "file_size": self.file_size,
                    "progress": pct,
                    "speed": self.speed,
                    "eta": self.eta,
                    "segments": [s.to_dict() for s in self.segments],
                })
