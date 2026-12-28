"""
NovaFetch Download Manager Core
===============================
Coordinates active tasks, multi-queue scheduling, speed limiting,
live in-memory state with throttled SQLite persistence, and expired-link recovery.
"""

import os
import json
import uuid
import time
import tempfile
import threading
from datetime import datetime
from typing import Dict, Any, Optional, List, Callable

from .storage import Storage
from .utils import (
    sanitize_filename,
    get_category_for_filename,
    is_video_url,
    is_torrent_url,
    is_valid_download_source,
    get_default_downloads_folder,
    RateLimiter,
)
from .segmented_downloader import SegmentedDownloader
from .video_downloader import VideoDownloader
from .torrent_downloader import TorrentDownloader, parse_magnet_uri, parse_torrent_bytes


DEFAULT_QUEUES = {
    "Main Queue": {
        "active": True,
        "max_concurrent": 3,
        "start_time": "",
        "stop_time": "",
        "completion_action": "Do Nothing",
    },
    "Synchronization / Night Queue": {
        "active": False,
        "max_concurrent": 2,
        "start_time": "",
        "stop_time": "",
        "completion_action": "Do Nothing",
    },
}


class DownloadManager:
    DB_PROGRESS_INTERVAL = 2.0

    def __init__(
        self,
        max_concurrent: int = 3,
        downloads_folder: Optional[str] = None,
        db_path: Optional[str] = None,
        completion_action_handler: Optional[Callable[[str, str], None]] = None,
    ):
        self.storage = Storage(db_path=db_path)
        self.storage.reset_downloading_to_paused()

        self.max_concurrent = max_concurrent
        self.downloads_folder = downloads_folder or get_default_downloads_folder()
        self.completion_action_handler = completion_action_handler

        self.global_limiter = RateLimiter(0)
        self._task_limiters: Dict[str, RateLimiter] = {}

        self.queues: Dict[str, Dict[str, Any]] = {
            name: dict(cfg) for name, cfg in DEFAULT_QUEUES.items()
        }
        self.queues["Main Queue"]["max_concurrent"] = max(1, min(5, max_concurrent))
        self._queue_had_work: Dict[str, bool] = {name: False for name in self.queues}
        self._last_schedule_trigger: Dict[str, str] = {}

        self._active_downloaders: Dict[str, Any] = {}
        self._active_queues: Dict[str, str] = {}  # task_id -> queue_name
        self._live_state: Dict[str, Dict[str, Any]] = {}
        self._last_db_write: Dict[str, float] = {}
        self._lock = threading.RLock()

        self._update_callbacks: List[Callable[[str, Dict[str, Any]], None]] = []
        self._global_callbacks: List[Callable[[], None]] = []

        self._running = True
        self._wake_event = threading.Event()
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop, name="NovaFetch-Scheduler", daemon=True
        )
        self._scheduler_thread.start()

    # ── Callbacks & Live State ────────────────────────────────────────────────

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

    # ── Speed Limiting ────────────────────────────────────────────────────────

    def set_global_speed_limit(self, bytes_per_sec: int) -> None:
        self.global_limiter.set_rate(max(0, int(bytes_per_sec)))

    def get_global_speed_limit(self) -> int:
        return self.global_limiter.rate

    def set_task_speed_limit(self, task_id: str, bytes_per_sec: int) -> None:
        rate = max(0, int(bytes_per_sec))
        with self._lock:
            limiter = self._task_limiters.setdefault(task_id, RateLimiter(rate))
            limiter.set_rate(rate)
        self.storage.update_task(task_id, speed_limit=rate)

    # ── Queue Management & Scheduling ─────────────────────────────────────────

    def get_queue_names(self) -> List[str]:
        return list(self.queues.keys())

    def get_queue_config(self, queue_name: str) -> Dict[str, Any]:
        with self._lock:
            return dict(self.queues.get(queue_name, self.queues["Main Queue"]))

    def configure_queue(
        self,
        queue_name: str,
        max_concurrent: Optional[int] = None,
        start_time: Optional[str] = None,
        stop_time: Optional[str] = None,
        completion_action: Optional[str] = None,
        active: Optional[bool] = None,
    ) -> None:
        with self._lock:
            cfg = self.queues.setdefault(
                queue_name,
                {
                    "active": False,
                    "max_concurrent": 2,
                    "start_time": "",
                    "stop_time": "",
                    "completion_action": "Do Nothing",
                },
            )
            if max_concurrent is not None:
                cfg["max_concurrent"] = max(1, min(5, int(max_concurrent)))
            if start_time is not None:
                cfg["start_time"] = start_time.strip()
            if stop_time is not None:
                cfg["stop_time"] = stop_time.strip()
            if completion_action is not None:
                cfg["completion_action"] = completion_action
            if active is not None:
                cfg["active"] = bool(active)
                if active:
                    self._queue_had_work[queue_name] = True
        self._wake_event.set()
        self._notify_global()

    def start_queue(self, queue_name: str) -> None:
        self.configure_queue(queue_name, active=True)

    def stop_queue(self, queue_name: str) -> None:
        with self._lock:
            if queue_name in self.queues:
                self.queues[queue_name]["active"] = False
            active_in_queue = [
                tid for tid, qn in self._active_queues.items() if qn == queue_name
            ]
        for tid in active_in_queue:
            self.pause(tid)
        self._notify_global()

    def _check_schedule_windows(self) -> None:
        now = datetime.now()
        now_hhmm = now.strftime("%H:%M")
        stamp = now.strftime("%Y-%m-%d %H:%M")
        to_pause: List[Any] = []
        with self._lock:
            for qname, cfg in self.queues.items():
                st = cfg.get("start_time", "")
                sp = cfg.get("stop_time", "")
                if st and now_hhmm == st and not cfg["active"]:
                    key = f"start:{qname}"
                    if self._last_schedule_trigger.get(key) != stamp:
                        self._last_schedule_trigger[key] = stamp
                        cfg["active"] = True
                        self._queue_had_work[qname] = True
                if sp and now_hhmm == sp and cfg["active"]:
                    key = f"stop:{qname}"
                    if self._last_schedule_trigger.get(key) != stamp:
                        self._last_schedule_trigger[key] = stamp
                        cfg["active"] = False
                        tids = [tid for tid, q in self._active_queues.items() if q == qname]
                        for tid in tids:
                            dl = self._active_downloaders.get(tid)
                            if dl and hasattr(dl, "pause"):
                                to_pause.append(dl)
        for dl in to_pause:
            dl.pause()

    # ── Task Lifecycle ────────────────────────────────────────────────────────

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
        queue_name: str = "Main Queue",
        speed_limit: int = 0,
    ) -> str:
        task_id = f"nf-{uuid.uuid4().hex[:10]}"
        url = url.strip()
        qname = queue_name if queue_name in self.queues else "Main Queue"

        is_torr = is_torrent_url(url)
        is_sub = (not is_torr) and (
            url.lower().endswith((".vtt", ".srt", ".ttml"))
            or any(k in url.lower() for k in [".vtt?", ".srt?", "api/timedtext"])
        )
        if is_torr or is_sub:
            auto_is_video = False
        else:
            auto_is_video = is_video if (is_video is not None) else is_video_url(url)

        target_folder = save_folder or self.downloads_folder
        if is_torr:
            suggested = filename or ""
            if not suggested and url.lower().startswith("magnet:?"):
                try:
                    suggested = parse_magnet_uri(url)["name"]
                except Exception:
                    suggested = "Torrent Download"
            if not suggested:
                local_t = url[7:] if url.lower().startswith("file://") else url
                if os.path.isfile(local_t):
                    try:
                        with open(local_t, "rb") as tf:
                            suggested = parse_torrent_bytes(tf.read())["name"]
                    except Exception:
                        suggested = os.path.splitext(os.path.basename(local_t))[0]
                else:
                    suggested = os.path.splitext(os.path.basename(url.split("?")[0]))[0] or "Torrent Download"
            suggested = sanitize_filename(suggested)
            detected_cat = category or "Torrent"
        else:
            suggested = filename or os.path.basename(url.split("?")[0]) or "download"
            suggested = sanitize_filename(suggested)
            detected_cat = category or (
                "Document"
                if is_sub
                else ("Video" if auto_is_video else get_category_for_filename(suggested))
            )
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
            "connections": max(1, min(16, int(num_connections))),
            "category": detected_cat,
            "referrer": referrer,
            "cookies": cookies,
            "user_agent": user_agent,
            "format_id": format_id or "",
            "error_message": "",
            "queue_name": qname,
            "speed_limit": max(0, int(speed_limit)),
            "accepts_ranges": 0,
        }

        self.storage.add_task(task)
        if speed_limit > 0:
            with self._lock:
                self._task_limiters[task_id] = RateLimiter(speed_limit)
        with self._lock:
            self._queue_had_work[qname] = True

        self._wake_event.set()
        self._notify_global()
        return task_id

    def enqueue_batch(
        self,
        items: List[Dict[str, Any]],
        queue_name: str = "Main Queue",
    ) -> List[str]:
        job_ids: List[str] = []
        for item in items:
            url = str(item.get("url", "")).strip()
            if not is_valid_download_source(url):
                continue
            tid = self.enqueue(
                url=url,
                filename=item.get("suggestedFilename") or item.get("filename") or None,
                save_folder=item.get("save_folder") or None,
                num_connections=item.get("connections", 4),
                referrer=item.get("referrer", ""),
                cookies=item.get("cookies", ""),
                user_agent=item.get("userAgent", ""),
                format_id=item.get("formatId") or None,
                queue_name=item.get("queueName") or queue_name,
            )
            job_ids.append(tid)
        return job_ids

    def pause(self, task_id: str) -> None:
        task = self.storage.get_task(task_id)
        if not task or task.get("status") not in ("queued", "downloading"):
            return
        with self._lock:
            downloader = self._active_downloaders.get(task_id)
            live = self._live_state.get(task_id, {})
            if live:
                live["speed"] = 0.0
                live["status"] = "paused"
        if downloader and hasattr(downloader, "pause"):
            downloader.pause()
        elif downloader and hasattr(downloader, "cancel"):
            downloader.cancel()
        self.storage.update_task(task_id, status="paused", speed=0.0)
        self._notify_global()

    def resume(self, task_id: str) -> None:
        task = self.storage.get_task(task_id)
        if task and task["status"] in ("paused", "error", "cancelled", "expired"):
            self.storage.update_task(task_id, status="queued", error_message="")
            with self._lock:
                self._queue_had_work[task.get("queue_name") or "Main Queue"] = True
            self._wake_event.set()
            self._notify_global()

    def refresh_task_url(
        self,
        task_id: Optional[str],
        new_url: str,
        cookies: str = "",
        referrer: str = "",
        user_agent: str = "",
        suggested_filename: str = "",
    ) -> Optional[str]:
        """Update an expired task's URL/auth headers while preserving saved .part/.novafetch bytes."""
        new_url = new_url.strip()
        if not new_url.startswith(("http://", "https://")):
            return None

        target_task = self.storage.get_task(task_id) if task_id else None
        if not target_task:
            # Auto-match latest expired task by referrer, filename, or single expired task
            expired = self.storage.list_tasks(status="expired")
            if not expired:
                return None
            for t in expired:
                if referrer and t.get("referrer") and t["referrer"] == referrer:
                    target_task = t
                    break
                if suggested_filename and t.get("filename") == sanitize_filename(suggested_filename):
                    target_task = t
                    break
            if not target_task:
                target_task = expired[0]

        tid = target_task["id"]
        # Update .novafetch checkpoint URL so SegmentedDownloader resumes seamlessly
        meta_path = os.path.join(tempfile.gettempdir(), "NovaFetch_temp", f"{tid}.novafetch")
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                meta["url"] = new_url
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(meta, f, indent=2)
            except Exception:
                pass

        updates: Dict[str, Any] = {
            "url": new_url,
            "status": "queued",
            "error_message": "",
        }
        if cookies:
            updates["cookies"] = cookies
        if referrer:
            updates["referrer"] = referrer
        if user_agent:
            updates["user_agent"] = user_agent

        self.storage.update_task(tid, **updates)
        with self._lock:
            self._queue_had_work[target_task.get("queue_name") or "Main Queue"] = True
        self._wake_event.set()
        self._notify_global()
        return tid

    def cancel(self, task_id: str) -> None:
        task = self.storage.get_task(task_id)
        with self._lock:
            downloader = self._active_downloaders.pop(task_id, None)
            self._active_queues.pop(task_id, None)
            self._live_state.pop(task_id, None)
        if downloader:
            downloader.cancel()
        if task and task.get("status") != "completed":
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
        # Clean up any leftover .part/.novafetch staging files even if task was paused/errored
        temp_dir = os.path.join(tempfile.gettempdir(), "NovaFetch_temp")
        for suffix in (".part", ".novafetch", ".novafetch.tmp", ".torrent", ".nf_torrent.json", ".nf_torrent.json.tmp"):
            tp = os.path.join(temp_dir, f"{task_id}{suffix}")
            if os.path.exists(tp):
                try:
                    os.remove(tp)
                except Exception:
                    pass
        with self._lock:
            self._task_limiters.pop(task_id, None)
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

    def get_live_tasks(
        self,
        status: Optional[str] = None,
        category: Optional[str] = None,
        query: Optional[str] = None,
        queue_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Merge persisted SQLite rows with live in-memory progress/segments."""
        tasks = self.storage.list_tasks(
            status=status,
            category=category,
            query=query,
            queue_name=queue_name,
        )
        with self._lock:
            for t in tasks:
                live = self._live_state.get(t["id"])
                if live and t["status"] == "downloading":
                    t.update(live)
        return tasks

    def get_live_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Fetch a single task merged with live in-memory progress."""
        task = self.storage.get_task(task_id)
        if not task:
            return None
        with self._lock:
            live = self._live_state.get(task_id)
            if live and task["status"] == "downloading":
                task.update(live)
        return task

    def update_task_destination(
        self,
        task_id: str,
        filename: Optional[str] = None,
        save_folder: Optional[str] = None,
    ) -> Optional[str]:
        """Update target filename/folder even while downloading in background (or move if finished)."""
        import shutil
        from .utils import get_unique_filepath

        task = self.storage.get_task(task_id)
        if not task:
            return None

        old_path = task.get("save_path", "")
        cur_folder = os.path.dirname(old_path) if old_path else self.downloads_folder
        cur_name = task.get("filename") or os.path.basename(old_path) or "download"

        new_folder = os.path.abspath(save_folder.strip()) if (save_folder and save_folder.strip()) else cur_folder
        new_name = sanitize_filename(filename.strip()) if (filename and filename.strip()) else cur_name
        try:
            os.makedirs(new_folder, exist_ok=True)
        except OSError:
            return old_path
        new_path = os.path.join(new_folder, new_name)

        if os.path.normcase(old_path) == os.path.normcase(new_path):
            return old_path

        with self._lock:
            dl = self._active_downloaders.get(task_id)
            if dl is not None:
                dl_lock = getattr(dl, "_lock", None)
                if dl_lock is not None:
                    with dl_lock:
                        if hasattr(dl, "save_path"):
                            dl.save_path = new_path
                elif hasattr(dl, "save_path"):
                    dl.save_path = new_path
                if hasattr(dl, "save_dir"):
                    dl.save_dir = new_folder
                if hasattr(dl, "filename_template"):
                    dl.filename_template = new_name
                if hasattr(dl, "save_folder"):
                    dl.save_folder = new_folder
            live = self._live_state.get(task_id)
            if live is not None:
                live["save_path"] = new_path
                live["filename"] = new_name
                live["title"] = new_name

        # If task already completed on disk while popup was open, move file cleanly
        if task.get("status") == "completed" and old_path and os.path.exists(old_path):
            dest = get_unique_filepath(new_path)
            try:
                shutil.move(old_path, dest)
                new_path = dest
                new_name = os.path.basename(dest)
            except Exception:
                return old_path

        self.storage.update_task(
            task_id,
            save_path=new_path,
            filename=new_name,
            title=new_name,
        )
        self._notify_global()
        return new_path

    def get_stats(self, tasks: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        all_tasks = tasks if tasks is not None else self.get_live_tasks()
        active = sum(1 for t in all_tasks if t["status"] == "downloading")
        queued = sum(1 for t in all_tasks if t["status"] == "queued")
        completed = sum(1 for t in all_tasks if t["status"] == "completed")
        total_speed = sum(t.get("speed", 0.0) for t in all_tasks if t["status"] == "downloading")
        return {
            "active": active,
            "queued": queued,
            "completed": completed,
            "total_speed": total_speed,
            "total_tasks": len(all_tasks),
        }

    def shutdown(self, timeout: float = 3.0) -> None:
        """Cleanly pause active workers, flush checkpoints, and stop scheduler."""
        self._running = False
        self._wake_event.set()
        with self._lock:
            active = list(self._active_downloaders.items())
        for tid, dl in active:
            if hasattr(dl, "pause"):
                dl.pause()
            self.storage.update_task(tid, status="paused", speed=0.0)

        # Wait briefly for worker threads to flush .novafetch checkpoints
        deadline = time.time() + timeout
        for _, dl in active:
            threads = getattr(dl, "_active_threads", [])
            for th in threads:
                remaining = max(0.05, deadline - time.time())
                if th.is_alive():
                    th.join(timeout=remaining)

        if self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=1.0)

    # ── Scheduler Loop ────────────────────────────────────────────────────────

    def _scheduler_loop(self) -> None:
        while self._running:
            try:
                self._check_schedule_windows()
                self._check_queue()
            except Exception:
                pass
            self._wake_event.wait(timeout=0.75)
            self._wake_event.clear()

    def _check_queue(self) -> None:
        queued_tasks = self.storage.list_tasks(status="queued")

        with self._lock:
            # Count active tasks per queue
            active_per_queue: Dict[str, int] = {q: 0 for q in self.queues}
            for tid, qname in self._active_queues.items():
                active_per_queue[qname] = active_per_queue.get(qname, 0) + 1

            to_start: List[Dict[str, Any]] = []
            for task in queued_tasks:
                qname = task.get("queue_name") or "Main Queue"
                if qname not in self.queues:
                    qname = "Main Queue"
                cfg = self.queues[qname]
                if not cfg.get("active", False):
                    continue
                if active_per_queue.get(qname, 0) < cfg.get("max_concurrent", 3):
                    if task["id"] not in self._active_downloaders:
                        active_per_queue[qname] = active_per_queue.get(qname, 0) + 1
                        to_start.append(task)

            # Check if any active queue with prior work just drained completely
            queued_by_queue = {q: 0 for q in self.queues}
            for task in queued_tasks:
                qn = task.get("queue_name") or "Main Queue"
                queued_by_queue[qn] = queued_by_queue.get(qn, 0) + 1

            completed_actions = []
            for qname, cfg in self.queues.items():
                if (
                    self._queue_had_work.get(qname)
                    and active_per_queue.get(qname, 0) == 0
                    and queued_by_queue.get(qname, 0) == 0
                ):
                    self._queue_had_work[qname] = False
                    action = cfg.get("completion_action", "Do Nothing")
                    if action and action != "Do Nothing":
                        completed_actions.append((qname, action))

        for task in to_start:
            self._start_task(task)

        for qname, action in completed_actions:
            if self.completion_action_handler:
                try:
                    self.completion_action_handler(qname, action)
                except Exception:
                    pass

    def _start_task(self, task: Dict[str, Any]) -> None:
        task_id = task["id"]
        qname = task.get("queue_name") or "Main Queue"
        if qname not in self.queues:
            qname = "Main Queue"
        is_video = bool(task.get("is_video", 0))

        headers = {}
        if task.get("cookies"):
            headers["Cookie"] = task["cookies"]
        if task.get("referrer"):
            headers["Referer"] = task["referrer"]
        if task.get("user_agent"):
            headers["User-Agent"] = task["user_agent"]

        with self._lock:
            task_limiter = self._task_limiters.setdefault(
                task_id, RateLimiter(task.get("speed_limit", 0))
            )

        def on_progress(data: Dict[str, Any]) -> None:
            now = time.time()
            live_patch = {
                "downloaded_bytes": data.get("downloaded_bytes", 0),
                "file_size": data.get("file_size", 0),
                "progress": data.get("progress", 0.0),
                "speed": data.get("speed", 0.0),
                "eta": data.get("eta", 0),
                "filename": data.get("filename", task["filename"]),
                "segments": data.get("segments", []),
                "accepts_ranges": 1 if data.get("accepts_ranges") else 0,
            }
            if data.get("title"):
                live_patch["title"] = data["title"]
            if data.get("save_path"):
                live_patch["save_path"] = data["save_path"]

            with self._lock:
                self._live_state[task_id] = live_patch
                last_write = self._last_db_write.get(task_id, 0.0)
                should_persist = (now - last_write) >= self.DB_PROGRESS_INTERVAL
                if should_persist:
                    self._last_db_write[task_id] = now

            if should_persist:
                db_updates = {
                    k: v
                    for k, v in live_patch.items()
                    if k != "segments"
                }
                if data.get("etag"):
                    db_updates["etag"] = data["etag"]
                if data.get("last_modified"):
                    db_updates["last_modified"] = data["last_modified"]
                self.storage.update_task(task_id, **db_updates)

            self._notify_task_update(task_id, data)

        def on_complete(tid: str, success: bool, err_msg: Optional[str]) -> None:
            with self._lock:
                downloader = self._active_downloaders.pop(tid, None)
                self._active_queues.pop(tid, None)
                live = self._live_state.pop(tid, {})
                self._last_db_write.pop(tid, None)

            # Check if task was already deleted while running
            if self.storage.get_task(tid) is None:
                self._wake_event.set()
                self._notify_global()
                return

            if success:
                updates: Dict[str, Any] = {
                    "status": "completed",
                    "progress": 100.0,
                    "speed": 0.0,
                    "eta": 0,
                    "error_message": "",
                }
                if live.get("file_size"):
                    updates["file_size"] = live["file_size"]
                    updates["downloaded_bytes"] = live["file_size"]
                if downloader:
                    if hasattr(downloader, "final_path") and downloader.final_path:
                        updates["save_path"] = downloader.final_path
                        if os.path.isfile(downloader.final_path):
                            actual_bytes = os.path.getsize(downloader.final_path)
                            updates["file_size"] = actual_bytes
                            updates["downloaded_bytes"] = actual_bytes
                    if hasattr(downloader, "final_filename") and downloader.final_filename:
                        updates["filename"] = downloader.final_filename
                    if hasattr(downloader, "video_title") and downloader.video_title:
                        updates["title"] = downloader.video_title
                    if hasattr(downloader, "accepts_ranges"):
                        updates["accepts_ranges"] = 1 if downloader.accepts_ranges else 0
                self.storage.update_task(tid, **updates)
            elif err_msg == "Paused":
                updates = {"status": "paused", "speed": 0.0}
                if live:
                    updates["downloaded_bytes"] = live.get("downloaded_bytes", 0)
                    updates["file_size"] = live.get("file_size", 0)
                    updates["progress"] = live.get("progress", 0.0)
                self.storage.update_task(tid, **updates)
            elif err_msg == "Cancelled":
                self.storage.update_task(tid, status="cancelled", speed=0.0)
            elif err_msg and err_msg.startswith("LINK_EXPIRED:"):
                updates = {
                    "status": "expired",
                    "error_message": "Link Expired (Refresh Required)",
                    "speed": 0.0,
                }
                if live:
                    updates["downloaded_bytes"] = live.get("downloaded_bytes", 0)
                    updates["file_size"] = live.get("file_size", 0)
                    updates["progress"] = live.get("progress", 0.0)
                self.storage.update_task(tid, **updates)
            elif err_msg and "Unsupported URL" in err_msg and is_video:
                self.storage.update_task(tid, is_video=0, status="queued", error_message="")
                self._wake_event.set()
                self._notify_global()
                return
            else:
                self.storage.update_task(
                    tid,
                    status="error",
                    error_message=err_msg or "Unknown error",
                    speed=0.0,
                )

            self._wake_event.set()
            self._notify_global()

        self.storage.update_task(task_id, status="downloading", error_message="")
        self._notify_global()

        if is_torrent_url(task["url"]):
            save_folder = os.path.dirname(task["save_path"]) or self.downloads_folder
            downloader = TorrentDownloader(
                task_id=task_id,
                source=task["url"],
                save_folder=save_folder,
                global_limiter=self.global_limiter,
                task_limiter=task_limiter,
                progress_callback=on_progress,
                completion_callback=on_complete,
            )
        elif is_video:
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
                global_limiter=self.global_limiter,
                task_limiter=task_limiter,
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
                global_limiter=self.global_limiter,
                task_limiter=task_limiter,
                progress_callback=on_progress,
                completion_callback=on_complete,
            )

        with self._lock:
            self._active_downloaders[task_id] = downloader
            self._active_queues[task_id] = qname

        downloader.start_async()
