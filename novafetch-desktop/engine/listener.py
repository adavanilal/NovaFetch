"""
NovaFetch Local HTTP Bridge Server
==================================
Listens on 127.0.0.1:7878 for download, batch, and refresh-url payloads
forwarded by the Native Messaging host or browser extension.
"""

import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from typing import Optional, Callable, TYPE_CHECKING

from . import __version__
from .utils import (
    is_valid_download_source,
    get_or_create_bridge_token,
    is_safe_save_folder,
)

if TYPE_CHECKING:
    from .manager import DownloadManager

MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MB


class NovaFetchRequestHandler(BaseHTTPRequestHandler):
    manager: Optional["DownloadManager"] = None
    on_focus: Optional[Callable[[], None]] = None
    on_enqueue: Optional[Callable[[str], None]] = None
    auth_token: str = ""

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _is_authorized(self) -> bool:
        expected = self.auth_token or ""
        if not expected:
            return False
        provided = (self.headers.get("X-NovaFetch-Token") or "").strip()
        if not provided:
            return False
        return hmac.compare_digest(provided, expected)

    @staticmethod
    def _redact_task(task: dict) -> dict:
        redacted = dict(task)
        redacted.pop("cookies", None)
        return redacted

    def _read_json_body(self) -> Optional[dict]:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            self._send_json({"ok": False, "error": "invalid_content_length"}, 400)
            return None

        if length <= 0:
            return {}
        if length > MAX_BODY_BYTES:
            self._send_json({"ok": False, "error": "payload_too_large"}, 413)
            return None

        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                self._send_json({"ok": False, "error": "malformed_json"}, 400)
                return None
            return data
        except Exception:
            self._send_json({"ok": False, "error": "malformed_json"}, 400)
            return None

    def do_OPTIONS(self):
        # Reject cross-origin browser preflights; only local native clients may call the bridge.
        self.send_response(403)
        self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/ping":
            self._send_json({"ok": True, "daemon": "novafetch-desktop", "version": __version__})
            return

        if not self._is_authorized():
            self._send_json({"ok": False, "error": "unauthorized"}, 401)
            return

        if path == "/focus":
            focused = False
            if self.on_focus is not None:
                try:
                    self.on_focus()
                    focused = True
                except Exception:
                    focused = False
            self._send_json({"ok": True, "focused": focused, "version": __version__})
            return

        if not self.manager:
            self._send_json({"ok": False, "error": "manager_not_ready"}, 503)
            return

        body = self._read_json_body()
        if body is None:
            return

        if path == "/enqueue":
            if not body:
                self._send_json({"ok": False, "error": "empty_body"}, 400)
                return
            url = str(body.get("url", "")).strip()
            if not is_valid_download_source(url):
                self._send_json({"ok": False, "error": "invalid_url"}, 400)
                return

            raw_folder = body.get("saveFolder") or None
            if raw_folder is not None and not is_safe_save_folder(str(raw_folder)):
                self._send_json({"ok": False, "error": "invalid_save_folder"}, 400)
                return

            try:
                connections = int(body.get("connections", 4) or 4)
                speed_limit = int(body.get("speedLimit", 0) or 0)
            except (ValueError, TypeError):
                self._send_json({"ok": False, "error": "invalid_params"}, 400)
                return

            task_id = self.manager.enqueue(
                url=url,
                filename=body.get("suggestedFilename") or None,
                save_folder=raw_folder,
                num_connections=connections,
                referrer=body.get("referrer", ""),
                cookies=body.get("cookies", ""),
                user_agent=body.get("userAgent", ""),
                format_id=body.get("formatId") or None,
                is_video=body.get("isVideo"),
                queue_name=body.get("queueName") or "Main Queue",
                speed_limit=speed_limit,
            )
            if self.on_enqueue is not None:
                try:
                    self.on_enqueue(task_id)
                except Exception:
                    pass
            self._send_json({"ok": True, "jobId": task_id, "source": "desktop-app"})
            return

        if path == "/enqueue-batch":
            items = body.get("items")
            if not isinstance(items, list) or not items:
                self._send_json({"ok": False, "error": "empty_batch"}, 400)
                return
            job_ids = self.manager.enqueue_batch(items, queue_name=body.get("queueName") or "Main Queue")
            if not job_ids:
                self._send_json({"ok": False, "error": "invalid_url"}, 400)
                return
            self._send_json({"ok": True, "jobIds": job_ids, "count": len(job_ids), "source": "desktop-app"})
            return

        if path == "/refresh-url":
            url = str(body.get("url", "")).strip()
            if not url.lower().startswith(("http://", "https://")):
                self._send_json({"ok": False, "error": "invalid_url"}, 400)
                return
            refreshed_id = self.manager.refresh_task_url(
                task_id=body.get("jobId") or None,
                new_url=url,
                cookies=body.get("cookies", ""),
                referrer=body.get("referrer", ""),
                user_agent=body.get("userAgent", ""),
                suggested_filename=body.get("suggestedFilename", ""),
            )
            if refreshed_id:
                self._send_json({"ok": True, "jobId": refreshed_id, "refreshed": True})
            else:
                self._send_json({"ok": False, "error": "no_matching_expired_task"}, 404)
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)

    def do_GET(self):
        path = urlparse(self.path).path

        if not self._is_authorized():
            self._send_json({"ok": False, "error": "unauthorized"}, 401)
            return

        if path == "/jobs":
            if self.manager:
                tasks = [self._redact_task(t) for t in self.manager.get_live_tasks()]
                self._send_json(tasks)
            else:
                self._send_json([])
            return

        if path.startswith("/jobs/"):
            job_id = path[len("/jobs/"):]
            if self.manager:
                task = self.manager.storage.get_task(job_id)
                if task:
                    self._send_json(self._redact_task(task))
                    return
            self._send_json({"ok": False, "error": "not_found"}, 404)
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)


class BridgeServer:
    def __init__(
        self,
        manager: "DownloadManager",
        host: str = "127.0.0.1",
        port: int = 7878,
        on_focus: Optional[Callable[[], None]] = None,
        on_enqueue: Optional[Callable[[str], None]] = None,
        auth_token: Optional[str] = None,
    ):
        self.manager = manager
        self.host = host
        self.port = port
        self.on_focus = on_focus
        self.on_enqueue = on_enqueue
        self.auth_token = auth_token if auth_token is not None else get_or_create_bridge_token()
        self.server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.is_bound: bool = False
        self.bind_error: Optional[str] = None

    def start(self) -> bool:
        # Subclass per server instance so multiple BridgeServers in tests don't collide on class attribute
        manager_ref = self.manager
        focus_ref = staticmethod(self.on_focus) if self.on_focus else None
        enqueue_ref = staticmethod(self.on_enqueue) if self.on_enqueue else None
        token_ref = self.auth_token

        class _BoundHandler(NovaFetchRequestHandler):
            manager = manager_ref
            on_focus = focus_ref
            on_enqueue = enqueue_ref
            auth_token = token_ref

        try:
            self.server = ThreadingHTTPServer((self.host, self.port), _BoundHandler)
            self.port = self.server.server_port
            self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self._thread.start()
            self.is_bound = True
            self.bind_error = None
            return True
        except OSError as exc:
            self.is_bound = False
            self.bind_error = str(exc)
            return False

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        self.is_bound = False
