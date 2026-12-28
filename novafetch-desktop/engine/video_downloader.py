"""
NovaFetch Video Downloader Engine
=================================
High-speed stream extractor and video downloader powered by yt-dlp.
Handles YouTube, Vimeo, Twitch, Twitter, TikTok, HLS/DASH, and direct media streams.
"""

import os
import re
import shutil
import tempfile
import threading
from typing import Optional, Callable, Dict, Any

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

from .utils import sanitize_filename, get_unique_filepath, RateLimiter


def get_ffmpeg_path() -> Optional[str]:
    """Find system ffmpeg or bundled imageio_ffmpeg binary."""
    p = shutil.which("ffmpeg")
    if p and os.path.exists(p):
        return p
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return None


def probe_video_info(url: str) -> Dict[str, Any]:
    if not yt_dlp:
        return {"title": "Media Download", "duration": 0, "thumbnail": "", "formats": []}

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": False,
        "noplaylist": True,
    }
    ff = get_ffmpeg_path()
    if ff:
        ydl_opts["ffmpeg_location"] = ff

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                return {"title": "Video", "duration": 0, "thumbnail": "", "formats": []}

            title = sanitize_filename(info.get("title", "Video"))
            thumbnail = info.get("thumbnail", "")
            duration = info.get("duration", 0)

            formats = []
            seen_res = set()
            for f in info.get("formats", []):
                height = f.get("height")
                ext = f.get("ext", "mp4")
                if height and height not in seen_res and ext in ("mp4", "webm"):
                    seen_res.add(height)
                    formats.append({
                        "format_id": str(f.get("format_id") or f"{height}p"),
                        "resolution": f"{height}p",
                        "ext": ext,
                        "label": f"{height}p {ext.upper()}",
                        "filesize": f.get("filesize") or f.get("filesize_approx") or 0,
                    })

            formats.sort(
                key=lambda x: int(x["resolution"].rstrip("p")) if x["resolution"].rstrip("p").isdigit() else 0,
                reverse=True,
            )

            # Always include audio-only extraction option
            formats.append({
                "format_id": "bestaudio",
                "resolution": "Audio",
                "ext": "m4a",
                "label": "Audio M4A (HQ)",
                "filesize": 0,
            })

            return {
                "title": title,
                "thumbnail": thumbnail,
                "duration": duration,
                "uploader": info.get("uploader", ""),
                "formats": formats,
            }
    except Exception as exc:
        return {"title": "Video Download", "error": str(exc), "formats": []}


class VideoDownloader:
    def __init__(
        self,
        task_id: str,
        url: str,
        save_dir: str,
        filename_template: Optional[str] = None,
        format_id: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        global_limiter: Optional[RateLimiter] = None,
        task_limiter: Optional[RateLimiter] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        completion_callback: Optional[Callable[[str, bool, Optional[str]], None]] = None,
    ):
        self.task_id = task_id
        self.url = url
        self.save_dir = save_dir
        self.filename_template = filename_template or "%(title)s.%(ext)s"
        self.format_id = format_id or "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best/b"
        self.custom_headers = headers or {}
        self.global_limiter = global_limiter
        self.task_limiter = task_limiter
        self.progress_callback = progress_callback
        self.completion_callback = completion_callback

        self._stop_event = threading.Event()
        self._ydl = None
        self.final_filename = ""
        self.final_path = ""
        self.video_title = ""
        self._is_paused = False

    def pause(self) -> None:
        self._is_paused = True
        self._stop_event.set()

    def cancel(self) -> None:
        self._is_paused = False
        self._stop_event.set()

    def start_async(self) -> threading.Thread:
        t = threading.Thread(target=self._run, name=f"VideoDownloader-{self.task_id}", daemon=True)
        t.start()
        return t

    def _effective_ratelimit(self) -> Optional[int]:
        rates = [r for r in (
            self.global_limiter.rate if self.global_limiter else 0,
            self.task_limiter.rate if self.task_limiter else 0,
        ) if r > 0]
        return min(rates) if rates else None

    def _progress_hook(self, d: Dict[str, Any]) -> None:
        if self._stop_event.is_set():
            raise KeyboardInterrupt("Download interrupted by user")

        status = d.get("status")
        raw_filename = d.get("filename", "")
        if raw_filename:
            base = os.path.basename(raw_filename)
            self.final_filename = base
            self.final_path = os.path.abspath(raw_filename)
            title_stem, _ = os.path.splitext(base)
            if title_stem and not self.video_title:
                self.video_title = title_stem

        if status == "downloading":
            downloaded = d.get("downloaded_bytes", 0)
            total = d.get("total_bytes") or d.get("total_bytes_estimate", 0)
            speed = d.get("speed", 0.0) or 0.0
            eta = d.get("eta", 0) or 0
            pct = (downloaded / total) * 100.0 if total > 0 else 0.0

            if self.progress_callback:
                self.progress_callback({
                    "task_id": self.task_id,
                    "title": self.video_title or self.final_filename,
                    "downloaded_bytes": downloaded,
                    "file_size": total,
                    "progress": min(100.0, pct),
                    "speed": speed,
                    "eta": eta,
                    "filename": self.final_filename,
                    "save_path": self.final_path,
                })
        elif status == "finished":
            if self.progress_callback:
                self.progress_callback({
                    "task_id": self.task_id,
                    "title": self.video_title or self.final_filename,
                    "filename": self.final_filename,
                    "save_path": self.final_path,
                    "progress": 99.0,
                })

    def _run(self) -> None:
        if not yt_dlp:
            if self.completion_callback:
                self.completion_callback(self.task_id, False, "yt-dlp is not installed")
            return

        os.makedirs(self.save_dir, exist_ok=True)
        ffmpeg_exe = get_ffmpeg_path()

        if self.filename_template and self.filename_template != "%(title)s.%(ext)s":
            clean_stem = re.sub(r"\.(mp4|m3u8|webm|ts|mkv|m4a|mp3)$", "", self.filename_template, flags=re.IGNORECASE)
            clean_stem = sanitize_filename(clean_stem)
            candidate = get_unique_filepath(os.path.join(self.save_dir, f"{clean_stem}.mp4"))
            unique_stem = os.path.splitext(os.path.basename(candidate))[0]
            outtmpl = os.path.join(self.save_dir, f"{unique_stem}.%(ext)s")
            self.video_title = unique_stem
            self.final_filename = os.path.basename(candidate)
            self.final_path = candidate
        else:
            outtmpl = os.path.join(self.save_dir, "%(title)s.%(ext)s")

        chosen_format = self.format_id or ""
        is_audio_only = (
            chosen_format in ("bestaudio", "ba", "140", "251", "250", "249")
            or "audio" in chosen_format.lower()
            or (self.filename_template and self.filename_template.endswith((".mp3", ".m4a", ".aac", ".flac", ".wav")))
        )
        if is_audio_only:
            chosen_format = chosen_format if chosen_format in ("bestaudio", "ba", "140", "251") else "bestaudio/best"
        elif not ffmpeg_exe:
            chosen_format = "best[ext=mp4]/best/b"
        elif chosen_format:
            if not chosen_format.endswith(("/best", "/best/b", "/b")):
                chosen_format = f"{chosen_format}/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best/b"

        temp_staging_dir = os.path.join(tempfile.gettempdir(), "NovaFetch_temp")
        os.makedirs(temp_staging_dir, exist_ok=True)

        ydl_opts: Dict[str, Any] = {
            "format": chosen_format,
            "outtmpl": outtmpl,
            "paths": {
                "home": self.save_dir,
                "temp": temp_staging_dir,
            },
            "progress_hooks": [self._progress_hook],
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
        }
        rate_limit = self._effective_ratelimit()
        if rate_limit:
            ydl_opts["ratelimit"] = rate_limit
        if ffmpeg_exe:
            ydl_opts["ffmpeg_location"] = ffmpeg_exe
        if self.custom_headers:
            filtered_headers = dict(self.custom_headers)
            from .utils import is_video_platform_url
            if is_video_platform_url(self.url):
                filtered_headers.pop("Cookie", None)
            ydl_opts["http_headers"] = filtered_headers
            if "Referer" in filtered_headers:
                ydl_opts["referer"] = filtered_headers["Referer"]

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                self._ydl = ydl
                if not self.video_title:
                    try:
                        info = ydl.extract_info(self.url, download=False)
                        if info:
                            self.video_title = sanitize_filename(info.get("title", "Video"))
                            ext = info.get("ext", "mp4")
                            unique_target = get_unique_filepath(
                                os.path.join(self.save_dir, f"{self.video_title}.{ext}")
                            )
                            unique_stem = os.path.splitext(os.path.basename(unique_target))[0]
                            self.video_title = unique_stem
                            self.final_filename = os.path.basename(unique_target)
                            self.final_path = unique_target
                            ydl.params["outtmpl"] = {"default": os.path.join(self.save_dir, f"{unique_stem}.%(ext)s")}
                            if self.progress_callback:
                                self.progress_callback({
                                    "task_id": self.task_id,
                                    "title": self.video_title,
                                    "filename": self.final_filename,
                                    "save_path": self.final_path,
                                })
                    except Exception:
                        pass

                ydl.download([self.url])

            if self.final_path and not os.path.exists(self.final_path):
                clean_target = re.sub(r"\.f\d+\.[a-zA-Z0-9]+$", "", self.final_path)
                for ext in [".mp4", ".mkv", ".webm", ".m4a", ".mp3", ""]:
                    cand = clean_target + ext
                    if cand and os.path.exists(cand):
                        self.final_path = cand
                        self.final_filename = os.path.basename(cand)
                        break

            if (not self.final_path or not os.path.exists(self.final_path)) and self.video_title:
                for ext in [".mp4", ".mkv", ".webm", ".m4a", ".mp3"]:
                    cand = os.path.join(self.save_dir, f"{self.video_title}{ext}")
                    if os.path.exists(cand):
                        self.final_path = cand
                        self.final_filename = os.path.basename(cand)
                        break

            if self.progress_callback and os.path.exists(self.final_path):
                size = os.path.getsize(self.final_path)
                self.progress_callback({
                    "task_id": self.task_id,
                    "title": self.video_title or self.final_filename,
                    "filename": self.final_filename,
                    "save_path": self.final_path,
                    "downloaded_bytes": size,
                    "file_size": size,
                    "progress": 100.0,
                })

            if self._stop_event.is_set():
                if self.completion_callback:
                    err = "Paused" if self._is_paused else "Cancelled"
                    self.completion_callback(self.task_id, False, err)
                return

            if self.completion_callback:
                self.completion_callback(self.task_id, True, None)
        except KeyboardInterrupt:
            if self.completion_callback:
                err = "Paused" if self._is_paused else "Cancelled"
                self.completion_callback(self.task_id, False, err)
        except Exception as exc:
            err_str = str(exc)
            if "403" in err_str or "410" in err_str or "Forbidden" in err_str:
                err_str = f"LINK_EXPIRED: {err_str}"
            if self.completion_callback:
                self.completion_callback(self.task_id, False, err_str)
