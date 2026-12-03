"""
NovaFetch Utility Functions
===========================
Formatting, file categorization, filename sanitization, URL classification,
unique path resolution, hashing, and thread-safe rate limiting.
"""

import os
import re
import sys
import time
import hashlib
import threading
from typing import Optional
from urllib.parse import urlparse, unquote

CATEGORY_EXTENSIONS = {
    "Video": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "ts", "3gp", "m2ts"},
    "Music": {"mp3", "flac", "aac", "ogg", "wav", "m4a", "wma", "opus", "alac"},
    "Compressed": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso", "dmg", "pkg"},
    "Document": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "epub", "csv"},
    "Program": {"exe", "msi", "bat", "cmd", "apk", "deb", "rpm", "AppImage", "jar"},
}

VIDEO_PLATFORMS = [
    "youtube.com", "youtu.be", "vimeo.com", "dailymotion.com",
    "twitch.tv", "tiktok.com", "twitter.com", "x.com", "instagram.com",
    "facebook.com", "reddit.com",
]


def format_bytes(num_bytes: float) -> str:
    if num_bytes <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    unit_idx = 0
    val = float(num_bytes)
    while val >= 1024.0 and unit_idx < len(units) - 1:
        val /= 1024.0
        unit_idx += 1
    return f"{val:.1f} {units[unit_idx]}" if unit_idx > 0 else f"{int(val)} B"


def format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec <= 0:
        return "0 KB/s"
    return f"{format_bytes(bytes_per_sec)}/s"


def format_eta(seconds: int) -> str:
    if seconds <= 0 or seconds > 86400 * 7:
        return "--:--"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def sanitize_filename(name: str) -> str:
    name = unquote(name)
    name = re.sub(r"[/\\]", "-", name)
    name = re.sub(r"[|:]", " - ", name)
    cleaned = re.sub(r'[<>"?*\x00-\x1f]', "", name)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip(". ")
    return cleaned or "download"


def get_unique_filepath(path: str) -> str:
    """Return `path` if unused, otherwise `stem (N).ext` to prevent overwriting."""
    if not os.path.exists(path):
        return path
    folder = os.path.dirname(path)
    base = os.path.basename(path)
    stem, ext = os.path.splitext(base)
    counter = 1
    while True:
        candidate = os.path.join(folder, f"{stem} ({counter}){ext}")
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def compute_file_hash(filepath: str, algorithm: str = "sha256") -> str:
    """Compute hex digest (sha256 or md5) of a file."""
    algo = algorithm.lower().strip()
    if algo not in ("sha256", "md5"):
        raise ValueError(f"Unsupported hash algorithm: {algorithm}")
    h = hashlib.new(algo)
    with open(filepath, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def get_category_for_filename(filename: str) -> str:
    _, ext = os.path.splitext(filename.lower())
    clean_ext = ext.lstrip(".")
    for cat, exts in CATEGORY_EXTENSIONS.items():
        if clean_ext in exts:
            return cat
    return "Other"


def is_video_platform_url(url: str) -> bool:
    """Returns True only for video streaming platforms (YouTube, Vimeo, etc.)."""
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        for platform in VIDEO_PLATFORMS:
            if platform in domain:
                return True
    except Exception:
        pass
    return False


def is_video_url(url: str) -> bool:
    if is_video_platform_url(url):
        return True
    try:
        url_lower = url.lower()
        if ".m3u8" in url_lower or ".mpd" in url_lower:
            return True
    except Exception:
        pass
    return False


def get_default_downloads_folder() -> str:
    user_profile = os.environ.get("USERPROFILE", os.path.expanduser("~"))
    downloads = os.path.join(user_profile, "Downloads")
    if not os.path.exists(downloads):
        os.makedirs(downloads, exist_ok=True)
    return downloads


def get_asset_path(filename: str) -> Optional[str]:
    """Resolve a bundled desktop asset path from source or PyInstaller _MEIPASS."""
    candidates = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidates.append(os.path.join(sys._MEIPASS, "assets", filename))
    candidates.append(
        os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "assets", filename))
    )
    for path in candidates:
        if os.path.exists(path):
            return path
    return None


class RateLimiter:
    """Thread-safe token-bucket rate limiter (bytes/sec; 0 = unlimited)."""

    def __init__(self, bytes_per_sec: int = 0):
        self._lock = threading.Lock()
        self._rate = max(0, int(bytes_per_sec))
        self._tokens = float(self._rate)
        self._last_time = time.monotonic()

    @property
    def rate(self) -> int:
        with self._lock:
            return self._rate

    def set_rate(self, bytes_per_sec: int) -> None:
        with self._lock:
            self._rate = max(0, int(bytes_per_sec))
            self._tokens = float(self._rate)
            self._last_time = time.monotonic()

    def consume(
        self,
        num_bytes: int,
        stop_event: Optional[threading.Event] = None,
        pause_event: Optional[threading.Event] = None,
    ) -> None:
        if num_bytes <= 0:
            return
        while True:
            if stop_event and stop_event.is_set():
                return
            if pause_event and pause_event.is_set():
                return

            with self._lock:
                rate = self._rate
                if rate <= 0:
                    return
                now = time.monotonic()
                elapsed = max(0.0, now - self._last_time)
                self._last_time = now
                # Cap burst at 1 second of tokens
                self._tokens = min(float(rate), self._tokens + elapsed * rate)
                if self._tokens >= num_bytes:
                    self._tokens -= num_bytes
                    return
                needed = num_bytes - self._tokens
                wait_time = min(0.25, needed / float(rate))

            time.sleep(wait_time)
