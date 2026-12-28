"""
NovaFetch Segmented Download Engine
===================================
High-speed multi-connection segmented HTTP/HTTPS downloader featuring:
  - Dynamic work-stealing segmentation (IDM-style live range splitting)
  - Strict HTTP 206 Partial Content enforcement with clean single-stream fallback
  - ETag / Last-Modified resume validation & post-join checkpoint persistence
  - Global + per-task token-bucket speed limiting
  - Atomic unique-path finalization & 403/410 expired-link preservation
"""

import os
import re
import json
import time
import shutil
import tempfile
import threading
from typing import Optional, Callable, Dict, Any, List
import requests

from .utils import (
    sanitize_filename,
    get_unique_filepath,
    RateLimiter,
)


class SegmentState:
    def __init__(
        self,
        index: int,
        start: int,
        end: int,
        downloaded: int = 0,
        status: str = "queued",
    ):
        self.index = index
        self.start = start          # Absolute start offset
        self.end = end              # Absolute end offset (inclusive)
        self.downloaded = downloaded
        self.status = status        # queued, downloading, completed, failed
        self.error: Optional[str] = None

    @property
    def current(self) -> int:
        return self.start + self.downloaded

    @property
    def total_bytes(self) -> int:
        return (self.end - self.start) + 1 if self.end >= self.start else 0

    @property
    def remaining_bytes(self) -> int:
        return max(0, self.total_bytes - self.downloaded)

    @property
    def progress_pct(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.downloaded / self.total_bytes) * 100.0)

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "start": self.start,
            "current": self.current,
            "end": self.end,
            "downloaded": self.downloaded,
            "total": self.total_bytes,
            "status": self.status,
            "progress": self.progress_pct,
        }


class SegmentedDownloader:
    MIN_SPLIT_BYTES = 512 * 1024  # 512 KB threshold for work stealing

    def __init__(
        self,
        task_id: str,
        url: str,
        save_path: str,
        num_connections: int = 4,
        headers: Optional[Dict[str, str]] = None,
        global_limiter: Optional[RateLimiter] = None,
        task_limiter: Optional[RateLimiter] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        completion_callback: Optional[Callable[[str, bool, Optional[str]], None]] = None,
    ):
        self.task_id = task_id
        self.url = url
        self.save_path = save_path
        self.final_path = save_path
        self.final_filename = os.path.basename(save_path)

        temp_dir = os.path.join(tempfile.gettempdir(), "NovaFetch_temp")
        os.makedirs(temp_dir, exist_ok=True)
        self.meta_path = os.path.join(temp_dir, f"{task_id}.novafetch")
        self.part_path = os.path.join(temp_dir, f"{task_id}.part")

        self.num_connections = max(1, min(num_connections, 16))
        self.custom_headers = headers or {}
        self.global_limiter = global_limiter
        self.task_limiter = task_limiter
        self.progress_callback = progress_callback
        self.completion_callback = completion_callback

        self.file_size = 0
        self.accepts_ranges = False
        self.etag: Optional[str] = None
        self.last_modified: Optional[str] = None
        self.segments: List[SegmentState] = []

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._abort_workers = threading.Event()
        self._lock = threading.Lock()
        self._active_threads: List[threading.Thread] = []

        self._fallback_single_stream = False
        self._expired_error: Optional[str] = None
        self._fatal_error: Optional[str] = None

        self.downloaded_bytes = 0
        self.speed = 0.0
        self.eta = 0
        self._last_speed_time = time.time()
        self._last_speed_bytes = 0

    def _is_unexpected_html(self, content_type: str) -> bool:
        """Detect HTML error/landing/CAPTCHA pages when expecting a binary/media file."""
        ct = (content_type or "").lower()
        if "text/html" not in ct and "application/xhtml" not in ct:
            return False
        ext = os.path.splitext(self.save_path)[1].lower()
        return ext not in ("", ".html", ".htm", ".xhtml", ".php", ".asp", ".aspx")

    def pause(self) -> None:
        self._pause_event.set()
        self._abort_workers.set()

    def cancel(self) -> None:
        # Never set _pause_event on cancel so _run reports "Cancelled" cleanly
        self._stop_event.set()
        self._abort_workers.set()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def start_async(self) -> threading.Thread:
        t = threading.Thread(target=self._run, name=f"Downloader-{self.task_id}", daemon=True)
        t.start()
        return t

    def _cleanup_temp_files(self) -> None:
        for p in (self.meta_path, self.part_path):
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
                    "last_modified": self.last_modified,
                    "accepts_ranges": self.accepts_ranges,
                    "segments": [s.to_dict() for s in self.segments],
                }
            tmp_meta = self.meta_path + ".tmp"
            with open(tmp_meta, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_meta, self.meta_path)
        except Exception:
            pass

    def _load_checkpoint(self) -> bool:
        if not os.path.exists(self.meta_path) or not os.path.exists(self.part_path):
            return False
        try:
            with open(self.meta_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            if data.get("file_size") != self.file_size:
                return False

            # Validate ETag / Last-Modified when server provides them
            saved_etag = data.get("etag")
            if self.etag and saved_etag and self.etag != saved_etag:
                self._cleanup_temp_files()
                return False

            saved_lm = data.get("last_modified")
            if self.last_modified and saved_lm and self.last_modified != saved_lm:
                self._cleanup_temp_files()
                return False

            loaded_segments = []
            for s in data.get("segments", []):
                seg = SegmentState(
                    index=s["index"],
                    start=s["start"],
                    end=s["end"],
                    downloaded=s["downloaded"],
                    status="completed" if s["downloaded"] >= ((s["end"] - s["start"]) + 1) else "queued",
                )
                loaded_segments.append(seg)

            if not loaded_segments:
                return False

            self.segments = loaded_segments
            self.downloaded_bytes = sum(s.downloaded for s in self.segments)
            self._last_speed_bytes = self.downloaded_bytes
            return True
        except Exception:
            return False

    def _probe_server(self) -> None:
        """Inspect headers to determine range support, Content-Length, ETag, and filename."""
        req_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
            **self.custom_headers,
        }
        try:
            resp = requests.head(self.url, headers=req_headers, allow_redirects=True, timeout=15)
            try:
                status = resp.status_code
                headers = dict(resp.headers)
            finally:
                resp.close()

            if status in (403, 410):
                self._expired_error = f"LINK_EXPIRED: HTTP {status}"
                return

            if status >= 400 or "content-length" not in {k.lower() for k in headers}:
                test_headers = {**req_headers, "Range": "bytes=0-0"}
                with requests.get(self.url, headers=test_headers, stream=True, timeout=15) as r2:
                    if r2.status_code in (403, 410):
                        self._expired_error = f"LINK_EXPIRED: HTTP {r2.status_code}"
                        return
                    status = r2.status_code
                    headers = dict(r2.headers)

            lower_headers = {k.lower(): v for k, v in headers.items()}
            if self._is_unexpected_html(lower_headers.get("content-type", "")):
                if os.path.exists(self.meta_path) or os.path.exists(self.part_path):
                    self._expired_error = "LINK_EXPIRED: Server returned HTML page instead of file (link expired)"
                else:
                    self._fatal_error = "Server returned an HTML page instead of the target file"
                return

            self.etag = lower_headers.get("etag")
            self.last_modified = lower_headers.get("last-modified")
            cr = lower_headers.get("content-range", "")
            ar = lower_headers.get("accept-ranges", "").lower()

            if cr and "/" in cr:
                total_str = cr.split("/")[-1].strip()
                if total_str.isdigit():
                    self.file_size = int(total_str)
                    self.accepts_ranges = True
            elif "content-length" in lower_headers:
                cl = lower_headers["content-length"].strip()
                if cl.isdigit():
                    self.file_size = int(cl)
                    self.accepts_ranges = ("bytes" in ar) or (status == 206)

            cd = lower_headers.get("content-disposition", "")
            if cd and "filename" in cd.lower():
                m = re.search(r'filename\*?=(?:UTF-8\'\')?["\']?([^"\';\r\n]+)', cd, re.IGNORECASE)
                if m:
                    extracted = sanitize_filename(m.group(1))
                    parent = os.path.dirname(self.save_path)
                    self.save_path = os.path.join(parent, extracted)
                    self.final_filename = extracted
        except Exception:
            pass

    def _apply_rate_limits(self, chunk_len: int) -> None:
        if self.task_limiter and self.task_limiter.rate > 0:
            self.task_limiter.consume(chunk_len, self._stop_event, self._abort_workers)
        if self.global_limiter and self.global_limiter.rate > 0:
            self.global_limiter.consume(chunk_len, self._stop_event, self._abort_workers)

    def _run(self) -> None:
        try:
            self._probe_server()

            if self._expired_error:
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, self._expired_error)
                return

            if self._fatal_error:
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, self._fatal_error)
                return

            if self.is_stopped():
                self._cleanup_temp_files()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "Cancelled")
                return

            if self.is_paused():
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "Paused")
                return

            if self.accepts_ranges and self.file_size > 0 and self.num_connections > 1:
                self._run_segmented()

                if (
                    self._fallback_single_stream
                    and self.downloaded_bytes == 0
                    and not self._expired_error
                    and not self._fatal_error
                    and not self.is_stopped()
                    and not self.is_paused()
                ):
                    self._cleanup_temp_files()
                    with self._lock:
                        self.segments = []
                        self.downloaded_bytes = 0
                        self.accepts_ranges = False
                        self._abort_workers.clear()
                    self._run_single_stream()
            else:
                self._run_single_stream()

            if self.is_stopped():
                self._cleanup_temp_files()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "Cancelled")
                return

            if self._expired_error:
                self._save_checkpoint()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, self._expired_error)
                return

            if self._fatal_error:
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, self._fatal_error)
                return

            if self.is_paused():
                self._save_checkpoint()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, "Paused")
                return

            # Integrity check before promoting .part -> final destination
            if self.segments:
                with self._lock:
                    failed = [s for s in self.segments if s.status != "completed" or s.downloaded != s.total_bytes]
                    total_dl = sum(s.downloaded for s in self.segments)
                if failed or (self.file_size > 0 and total_dl != self.file_size):
                    err_detail = failed[0].error if failed and failed[0].error else "Incomplete or failed segment(s)"
                    self._save_checkpoint()
                    if self.completion_callback:
                        self.completion_callback(self.task_id, False, err_detail)
                    return

            if os.path.exists(self.part_path):
                actual_size = os.path.getsize(self.part_path)
                if self.file_size > 0 and actual_size != self.file_size:
                    self._save_checkpoint()
                    if self.completion_callback:
                        self.completion_callback(
                            self.task_id,
                            False,
                            f"File size mismatch: expected {self.file_size} bytes, got {actual_size} bytes",
                        )
                    return

                os.makedirs(os.path.dirname(self.save_path), exist_ok=True)
                with self._lock:
                    desired_path = self.save_path
                target_path = get_unique_filepath(desired_path)
                shutil.move(self.part_path, target_path)
                self.final_path = target_path
                self.final_filename = os.path.basename(target_path)
                self._cleanup_temp_files()

            if self.progress_callback:
                self._emit_progress(force=True)

            if self.completion_callback:
                self.completion_callback(self.task_id, True, None)

        except Exception as exc:
            if self._expired_error:
                self._save_checkpoint()
                if self.completion_callback:
                    self.completion_callback(self.task_id, False, self._expired_error)
                return
            if self.completion_callback:
                self.completion_callback(self.task_id, False, str(exc))

    def _steal_work(self) -> Optional[SegmentState]:
        """IDM-style work stealing: split largest active segment (> MIN_SPLIT_BYTES) in half."""
        with self._lock:
            best_seg: Optional[SegmentState] = None
            best_rem = 0
            for seg in self.segments:
                if seg.status == "downloading":
                    rem = seg.remaining_bytes
                    if rem > best_rem:
                        best_rem = rem
                        best_seg = seg

            if not best_seg or best_rem <= self.MIN_SPLIT_BYTES:
                return None

            half = best_rem // 2
            split_point = best_seg.current + half
            if split_point <= best_seg.current or split_point > best_seg.end:
                return None

            old_end = best_seg.end
            best_seg.end = split_point - 1

            new_seg = SegmentState(
                index=len(self.segments),
                start=split_point,
                end=old_end,
                downloaded=0,
                status="downloading",
            )
            self.segments.append(new_seg)
            return new_seg

    def _run_segmented(self) -> None:
        """Divide into N ranges and run dynamic work-stealing workers."""
        os.makedirs(os.path.dirname(self.save_path), exist_ok=True)

        resumed = self._load_checkpoint()
        if not resumed:
            with open(self.part_path, "wb") as f:
                f.seek(self.file_size - 1)
                f.write(b"\0")

            actual_conns = min(self.num_connections, max(1, self.file_size))
            chunk_size = self.file_size // actual_conns
            self.segments = []
            for i in range(actual_conns):
                start = i * chunk_size
                end = (start + chunk_size - 1) if (i < actual_conns - 1) else (self.file_size - 1)
                self.segments.append(SegmentState(i, start, end))

        initial_segments = [s for s in self.segments if s.downloaded < s.total_bytes]
        for s in self.segments:
            if s.downloaded >= s.total_bytes:
                s.status = "completed"

        threads: List[threading.Thread] = []
        for segment in initial_segments:
            segment.status = "downloading"
            t = threading.Thread(target=self._worker_loop, args=(segment,), daemon=True)
            threads.append(t)
            t.start()

        self._active_threads = threads

        while any(t.is_alive() for t in threads):
            if self.is_stopped() or self.is_paused() or self._abort_workers.is_set():
                break
            self._emit_progress()
            time.sleep(0.25)

        for t in threads:
            t.join(timeout=5.0)

        self._emit_progress(force=True)

    def _worker_loop(self, initial_segment: SegmentState) -> None:
        seg: Optional[SegmentState] = initial_segment
        retries_used: Dict[int, int] = {}
        while seg is not None:
            ok = self._download_segment(seg)
            if not ok:
                if (
                    self.is_stopped()
                    or self.is_paused()
                    or self._abort_workers.is_set()
                    or self._expired_error
                    or self._fallback_single_stream
                ):
                    return
                attempts = retries_used.get(seg.index, 0)
                if attempts < 2 and seg.status == "failed" and not str(seg.error or "").startswith("HTTP 4"):
                    retries_used[seg.index] = attempts + 1
                    time.sleep(0.4 * (attempts + 1))
                    continue
                return
            seg = self._steal_work()

    def _download_segment(self, segment: SegmentState) -> bool:
        chunk_buf_size = 64 * 1024  # 64 KB

        with self._lock:
            current_offset = segment.current
            seg_end = segment.end
            if current_offset > seg_end:
                segment.status = "completed"
                return True
            segment.status = "downloading"

        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Range": f"bytes={current_offset}-{seg_end}",
            **self.custom_headers,
        }

        try:
            with requests.get(self.url, headers=headers, stream=True, timeout=20) as resp:
                if resp.status_code in (403, 410):
                    segment.status = "failed"
                    segment.error = f"HTTP {resp.status_code}"
                    self._expired_error = f"LINK_EXPIRED: HTTP {resp.status_code}"
                    self._abort_workers.set()
                    return False

                if resp.status_code == 200:
                    # Only fall back to single-stream before any bytes are downloaded and if not HTML
                    if self._is_unexpected_html(resp.headers.get("Content-Type", "")):
                        segment.status = "failed"
                        segment.error = "Server returned HTML page (link expired)"
                        self._expired_error = "LINK_EXPIRED: Server returned HTML page instead of file"
                        self._abort_workers.set()
                        return False
                    with self._lock:
                        already_started = self.downloaded_bytes > 0
                    if already_started or os.path.exists(self.meta_path):
                        segment.status = "failed"
                        segment.error = "HTTP 200 mid-download (link expired)"
                        self._expired_error = "LINK_EXPIRED: Server returned HTTP 200 mid-download"
                        self._abort_workers.set()
                        return False

                    segment.status = "failed"
                    segment.error = "Range ignored (HTTP 200)"
                    self._fallback_single_stream = True
                    self._abort_workers.set()
                    return False

                if resp.status_code != 206:
                    segment.status = "failed"
                    segment.error = f"HTTP {resp.status_code}"
                    return False

                if self._is_unexpected_html(resp.headers.get("Content-Type", "")):
                    segment.status = "failed"
                    segment.error = "Server returned HTML page (link expired)"
                    self._expired_error = "LINK_EXPIRED: Server returned HTML page instead of file"
                    self._abort_workers.set()
                    return False

                with open(self.part_path, "r+b") as f:
                    f.seek(current_offset)
                    for chunk in resp.iter_content(chunk_size=chunk_buf_size):
                        if self.is_stopped() or self.is_paused() or self._abort_workers.is_set():
                            return False
                        if not chunk:
                            continue

                        with self._lock:
                            allowed = (segment.end - segment.current) + 1
                            if allowed <= 0:
                                segment.status = "completed"
                                return True
                            if len(chunk) > allowed:
                                chunk = chunk[:allowed]

                        f.write(chunk)
                        chunk_len = len(chunk)

                        with self._lock:
                            segment.downloaded += chunk_len
                            self.downloaded_bytes += chunk_len
                            done_now = segment.downloaded >= segment.total_bytes

                        self._apply_rate_limits(chunk_len)

                        if done_now:
                            with self._lock:
                                segment.status = "completed"
                            return True

            with self._lock:
                if segment.downloaded >= segment.total_bytes:
                    segment.status = "completed"
                    return True
                segment.status = "failed"
                segment.error = "Stream ended prematurely"
                return False
        except Exception as exc:
            with self._lock:
                segment.status = "failed"
                segment.error = str(exc)
            return False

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
            etag_ok = True
            if os.path.exists(self.meta_path):
                try:
                    with open(self.meta_path, "r", encoding="utf-8") as mf:
                        saved = json.load(mf)
                    if self.etag and saved.get("etag") and saved["etag"] != self.etag:
                        etag_ok = False
                    if self.last_modified and saved.get("last_modified") and saved["last_modified"] != self.last_modified:
                        etag_ok = False
                    if self.file_size > 0 and saved.get("file_size") and saved["file_size"] != self.file_size:
                        etag_ok = False
                except Exception:
                    etag_ok = False
            if etag_ok:
                start_byte = os.path.getsize(self.part_path)
                if start_byte > 0 and (self.file_size == 0 or start_byte < self.file_size):
                    headers["Range"] = f"bytes={start_byte}-"
                    mode = "ab"
                    self.downloaded_bytes = start_byte
            else:
                self._cleanup_temp_files()

        with requests.get(self.url, headers=headers, stream=True, timeout=30) as resp:
            if resp.status_code in (403, 410):
                self._expired_error = f"LINK_EXPIRED: HTTP {resp.status_code}"
                raise RuntimeError(self._expired_error)

            if resp.status_code == 200 and mode == "ab":
                # Server ignored Range resume; restart cleanly from 0
                mode = "wb"
                start_byte = 0
                self.downloaded_bytes = 0

            if resp.status_code not in (200, 206):
                raise RuntimeError(f"Server returned status {resp.status_code}")

            if self._is_unexpected_html(resp.headers.get("Content-Type", "")):
                if start_byte > 0 or os.path.exists(self.meta_path):
                    self._expired_error = "LINK_EXPIRED: Server returned HTML page instead of file"
                    raise RuntimeError(self._expired_error)
                raise RuntimeError("Server returned an HTML page instead of the target file")

            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                expected_total = int(cl) + start_byte
                if self.file_size > 0 and expected_total != self.file_size:
                    if start_byte > 0 or os.path.exists(self.meta_path):
                        self._expired_error = "LINK_EXPIRED: File size changed on server (link expired)"
                        raise RuntimeError(self._expired_error)
                    raise RuntimeError(
                        f"Server Content-Length mismatch: expected {self.file_size}, got {expected_total}"
                    )
                if not self.file_size:
                    self.file_size = expected_total

            with open(self.part_path, mode) as f:
                for chunk in resp.iter_content(chunk_size=64 * 1024):
                    if self.is_stopped() or self.is_paused():
                        return
                    if not chunk:
                        continue
                    f.write(chunk)
                    chunk_len = len(chunk)
                    with self._lock:
                        self.downloaded_bytes += chunk_len
                    self._apply_rate_limits(chunk_len)
                    self._emit_progress()

            if self.file_size > 0 and self.downloaded_bytes != self.file_size:
                raise RuntimeError(
                    f"Incomplete download: received {self.downloaded_bytes} of {self.file_size} bytes"
                )

    def _emit_progress(self, force: bool = False) -> None:
        now = time.time()
        elapsed = now - self._last_speed_time
        if not force and elapsed < 0.4:
            return

        with self._lock:
            dl = self.downloaded_bytes
            segs = [s.to_dict() for s in self.segments]

        if elapsed >= 0.25:
            delta = max(0, dl - self._last_speed_bytes)
            current_rate = delta / elapsed
            self.speed = (0.7 * self.speed) + (0.3 * current_rate) if self.speed > 0 else current_rate
            self._last_speed_time = now
            self._last_speed_bytes = dl

        if self.file_size > 0 and self.speed > 0:
            remaining = max(0, self.file_size - dl)
            self.eta = int(remaining / self.speed)
        else:
            self.eta = 0

        pct = min(100.0, (dl / self.file_size * 100.0)) if self.file_size > 0 else 0.0

        if self.progress_callback:
            self.progress_callback({
                "task_id": self.task_id,
                "downloaded_bytes": dl,
                "file_size": self.file_size,
                "progress": pct,
                "speed": self.speed,
                "eta": self.eta,
                "accepts_ranges": self.accepts_ranges,
                "etag": self.etag or "",
                "last_modified": self.last_modified or "",
                "segments": segs,
            })
