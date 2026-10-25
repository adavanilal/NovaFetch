"""
NovaFetch Local HTTP Bridge Server
==================================
Listens on 127.0.0.1:7878 for download payloads forwarded by the
Native Messaging host or Chrome extension.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse
from typing import Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .manager import DownloadManager

class NovaFetchRequestHandler(BaseHTTPRequestHandler):
    manager: Optional["DownloadManager"] = None

    def log_message(self, fmt, *args):
        # Silent or log to file
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-NovaFetch-Host")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-NovaFetch-Host")
        self.end_headers()

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/ping":
            self._send_json({"ok": True, "daemon": "novafetch-desktop", "version": 1})
            return

        if path == "/enqueue":
            length = int(self.headers.get("Content-Length", 0))
            if length == 0:
                self._send_json({"ok": False, "error": "empty_body"}, 400)
                return

            raw = self.rfile.read(length)
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json({"ok": False, "error": "malformed_json"}, 400)
                return

            url = body.get("url", "").strip()
            if not url.startswith(("http://", "https://")):
                self._send_json({"ok": False, "error": "invalid_url"}, 400)
                return

            if self.manager:
                task_id = self.manager.enqueue(
                    url=url,
                    filename=body.get("suggestedFilename") or None,
                    referrer=body.get("referrer", ""),
                    cookies=body.get("cookies", ""),
                    user_agent=body.get("userAgent", ""),
                    format_id=body.get("formatId") or None,
                )
                self._send_json({"ok": True, "jobId": task_id, "source": "desktop-app"})
            else:
                self._send_json({"ok": False, "error": "manager_not_ready"}, 503)
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/jobs":
            if self.manager:
                tasks = self.manager.storage.list_tasks()
                self._send_json(tasks)
            else:
                self._send_json([])
            return

        if path.startswith("/jobs/"):
            job_id = path[len("/jobs/"):]
            if self.manager:
                task = self.manager.storage.get_task(job_id)
                if task:
                    self._send_json(task)
                    return
            self._send_json({"ok": False, "error": "not_found"}, 404)
            return

        self._send_json({"ok": False, "error": "not_found"}, 404)


class BridgeServer:
    def __init__(self, manager: "DownloadManager", host: str = "127.0.0.1", port: int = 7878):
        self.manager = manager
        self.host = host
        self.port = port
        self.server: Optional[HTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        handler_cls = NovaFetchRequestHandler
        handler_cls.manager = self.manager
        try:
            self.server = HTTPServer((self.host, self.port), handler_cls)
            self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self._thread.start()
        except OSError as e:
            # Port might already be in use or bound
            pass

    def stop(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
