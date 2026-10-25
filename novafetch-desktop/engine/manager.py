"""
NovaFetch Download Manager Core
===============================
Coordinates active tasks, concurrency limits, queues, segmented and video engines.
"""

import os
import uuid
import threading
import time
from typing import Dict, Any, Optional, List, Callable

from .storage import Storage
from .utils import (
    sanitize_filename,
    get_category_for_filename,
    is_video_url,
    get_default_downloads_folder,
)
from .segmented_downloader import SegmentedDownloader
from .video_downloader import VideoDownloader, probe_video_info

class DownloadManager:
    def __init__(self, max_concurrent: int = 3, downloads_folder: Optional[str] = None):
        self.storage = Storage()
        self.max_concurrent = max_concurrent
        self.downloads_folder = downloads_folder or get_default_downloads_folder()

        self._active_downloaders: Dict[str, Any] = {}
        self._lock = threading.Lock()
        self._update_callbacks: List[Callable[[str, Dict[str, Any]], None]] = []
        self._global_callbacks: List[Callable[[], None]] = []

        # Start background queue scheduler
        self._running = True
        self._scheduler_thread = threading.Thread(target=self._scheduler_loop, daemon=True)
        self._scheduler_thread.start()

    def register_update_callback(self, cb: Callable[[str, Dict[str, Any]], None]) -> None:
        self._update_callbacks.append(cb)

    def register_global_callback(self, cb: Callable[[], None]) -> None:
        self._global_callbacks.append(cb)

    def _notify_task_update(self, task_id: str, data: Dict[str, Any]) -> None:
        for cb in self._update_callbacks:
            try:
                cb(task_id, data)
            except Exception:
                pass

    def _notify_global(self) -> None:
        for cb in self._global_callbacks:
            try:
                cb()
            except Exception:
                pass

    def enqueue(
        self,
        url: str,
        filename: Optional[str] = None,
        save_folder: Optional[str] = None,
        category: Optional[str] = None,
        num_connections: int = 4,
        referrer: str = "",
        cookies: str = "",
        user_agent: str = "",
        format_id: Optional[str] = None,
        is_video: Optional[bool] = None,
    ) -> str:
        task_id = f"nf-{uuid.uuid4().hex[:10]}"
        url = url.strip()

        # Automatic detection of video vs regular file vs subtitle
        is_sub = url.lower().endswith((".vtt", ".srt", ".ttml")) or any(k in url.lower() for k in [".vtt?", ".srt?", "api/timedtext"])
        if is_sub:
            auto_is_video = False
            detected_cat = "Document"
        else:
            auto_is_video = is_video if (is_video is not None) else is_video_url(url)
            detected_cat = category or ("Video" if auto_is_video else get_category_for_filename(suggested_name := filename or os.path.basename(url.split("?")[0])))

        target_folder = save_folder or self.downloads_folder

        # Determine filename and title
        suggested = filename or os.path.basename(url.split("?")[0]) or "download"
        suggested = sanitize_filename(suggested)
        if not category:
            detected_cat = "Document" if is_sub else ("Video" if auto_is_video else get_category_for_filename(suggested))

        save_path = os.path.join(target_folder, suggested)

        task = {
            "id": task_id,
            "url": url,
            "title": suggested,
            "filename": suggested,
            "save_path": save_path,
            "file_size": 0,
            "downloaded_bytes": 0,
            "progress": 0.0,
            "speed": 0.0,
            "eta": 0,
            "status": "queued",
            "is_video": 1 if auto_is_video else 0,
            "connections": num_connections,
            "category": detected_cat,
            "referrer": referrer,
            "cookies": cookies,
            "user_agent": user_agent,
            "format_id": format_id or "",
            "error_message": "",
        }

        self.storage.add_task(task)
        self._notify_global()
        return task_id

    def pause(self, task_id: str) -> None:
        with self._lock:
            downloader = self._active_downloaders.get(task_id)
            if downloader and hasattr(downloader, "pause"):
                downloader.pause()
            elif downloader and hasattr(downloader, "cancel"):
                downloader.cancel()
        self.storage.update_task(task_id, status="paused", speed=0.0)
        self._notify_global()

    def resume(self, task_id: str) -> None:
        task = self.storage.get_task(task_id)
        if task and task["status"] in ("paused", "error", "cancelled"):
            self.storage.update_task(task_id, status="queued", error_message="")
            self._notify_global()

    def cancel(self, task_id: str) -> None:
        with self._lock:
            downloader = self._active_downloaders.pop(task_id, None)
            if downloader:
                downloader.cancel()
        self.storage.update_task(task_id, status="cancelled", speed=0.0)
        self._notify_global()

    def delete(self, task_id: str, delete_file: bool = False) -> None:
        self.cancel(task_id)
        task = self.storage.get_task(task_id)
        if task and delete_file and task.get("save_path"):
            p = task["save_path"]
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        self.storage.delete_task(task_id)
        self._notify_global()

    def pause_all(self) -> None:
        with self._lock:
            active_ids = list(self._active_downloaders.keys())
        for tid in active_ids:
            self.pause(tid)

    def resume_all(self) -> None:
        tasks = self.storage.list_tasks(status="paused")
        for t in tasks:
            self.resume(t["id"])

    def get_stats(self) -> Dict[str, Any]:
        tasks = self.storage.list_tasks()
        active = sum(1 for t in tasks if t["status"] == "downloading")
        queued = sum(1 for t in tasks if t["status"] == "queued")
        completed = sum(1 for t in tasks if t["status"] == "completed")
        total_speed = sum(t["speed"] for t in tasks if t["status"] == "downloading")
        return {
            "active": active,
            "queued": queued,
            "completed": completed,
            "total_speed": total_speed,
            "total_tasks": len(tasks),
        }

    def _scheduler_loop(self) -> None:
        while self._running:
            try:
                self._check_queue()
            except Exception:
                pass
            time.sleep(1.0)

    def _check_queue(self) -> None:
        with self._lock:
            active_count = len(self._active_downloaders)
            slots_free = self.max_concurrent - active_count

        if slots_free <= 0:
            return

        queued_tasks = self.storage.list_tasks(status="queued")
        for task in queued_tasks[:slots_free]:
            self._start_task(task)

    def _start_task(self, task: Dict[str, Any]) -> None:
        task_id = task["id"]
        is_video = bool(task.get("is_video", 0))

        headers = {}
        if task.get("cookies"):
            headers["Cookie"] = task["cookies"]
        if task.get("referrer"):
            headers["Referer"] = task["referrer"]
        if task.get("user_agent"):
            headers["User-Agent"] = task["user_agent"]

        def on_progress(data: Dict[str, Any]) -> None:
            updates = {
                "downloaded_bytes": data.get("downloaded_bytes", 0),
                "file_size": data.get("file_size", 0),
                "progress": data.get("progress", 0.0),
                "speed": data.get("speed", 0.0),
                "eta": data.get("eta", 0),
                "filename": data.get("filename", task["filename"]),
            }
            if "title" in data and data["title"]:
                updates["title"] = data["title"]
            if "save_path" in data and data["save_path"]:
                updates["save_path"] = data["save_path"]
            self.storage.update_task(task_id, **updates)
            self._notify_task_update(task_id, data)

        def on_complete(tid: str, success: bool, err_msg: Optional[str]) -> None:
            with self._lock:
                downloader = self._active_downloaders.pop(tid, None)

            if success:
                updates = {
                    "status": "completed",
                    "progress": 100.0,
                    "speed": 0.0,
                    "eta": 0,
                }
                if downloader:
                    if hasattr(downloader, "final_path") and downloader.final_path:
                        updates["save_path"] = downloader.final_path
                    if hasattr(downloader, "final_filename") and downloader.final_filename:
                        updates["filename"] = downloader.final_filename
                    if hasattr(downloader, "video_title") and downloader.video_title:
                        updates["title"] = downloader.video_title
                self.storage.update_task(tid, **updates)
            elif err_msg == "Paused":
                self.storage.update_task(tid, status="paused", speed=0.0)
            elif err_msg == "Cancelled":
                self.storage.update_task(tid, status="cancelled", speed=0.0)
            elif err_msg and "Unsupported URL" in err_msg and is_video:
                # Automatically fall back to segmented HTTP downloader
                self.storage.update_task(tid, is_video=0, status="queued", error_message="")
                self._notify_global()
                return
            else:
                self.storage.update_task(
                    tid,
                    status="error",
                    error_message=err_msg or "Unknown error",
                    speed=0.0,
                )
            self._notify_global()

        self.storage.update_task(task_id, status="downloading")
        self._notify_global()

        if is_video:
            chosen_format = task.get("format_id")
            if chosen_format:
                if chosen_format.isdigit():
                    chosen_format = f"{chosen_format}+bestaudio/best"
                elif chosen_format.endswith("p") and chosen_format[:-1].isdigit():
                    h = chosen_format[:-1]
                    chosen_format = f"bestvideo[height<={h}]+bestaudio/best[height<={h}]/best"
            downloader = VideoDownloader(
                task_id=task_id,
                url=task["url"],
                save_dir=os.path.dirname(task["save_path"]),
                filename_template=task.get("filename"),
                format_id=chosen_format or None,
                headers=headers,
                progress_callback=on_progress,
                completion_callback=on_complete,
            )
        else:
            downloader = SegmentedDownloader(
                task_id=task_id,
                url=task["url"],
                save_path=task["save_path"],
                num_connections=task.get("connections", 4),
                headers=headers,
                progress_callback=on_progress,
                completion_callback=on_complete,
            )

        with self._lock:
            self._active_downloaders[task_id] = downloader

        downloader.start_async()
