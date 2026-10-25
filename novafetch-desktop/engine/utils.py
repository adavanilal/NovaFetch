"""
NovaFetch Utility Functions
===========================
Formatting, file categorization, filename sanitization, and URL classification.
"""

import os
import re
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
    "facebook.com", "reddit.com"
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
    # Replace slashes with dash so dates like 23/10/2026 become 23-10-2026
    name = re.sub(r'[/\\]', '-', name)
    # Replace pipes and colons with clean separator
    name = re.sub(r'[|:]', ' - ', name)
    # Remove remaining Windows forbidden chars: <>"?*
    cleaned = re.sub(r'[<>"?*\x00-\x1f]', '', name)
    # Collapse spaces and duplicate dashes
    cleaned = re.sub(r'\s+', ' ', cleaned)
    cleaned = re.sub(r'-{2,}', '-', cleaned).strip(". ")
    return cleaned or "download"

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
    # Standard Windows Downloads folder
    user_profile = os.environ.get("USERPROFILE", os.path.expanduser("~"))
    downloads = os.path.join(user_profile, "Downloads")
    if not os.path.exists(downloads):
        os.makedirs(downloads, exist_ok=True)
    return downloads
