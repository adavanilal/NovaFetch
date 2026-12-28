"""
NovaFetch Native Messaging Host Mode
====================================
Lightweight, GUI-free stdio bridge invoked by Chrome/Edge or `--native-host`.
Reads 4-byte little-endian uint32 length-prefixed UTF-8 JSON from stdin,
forwards requests to the local NovaFetch desktop daemon (127.0.0.1:7878),
and writes length-prefixed JSON responses to stdout.
"""

import os
import sys
import json
import struct
import urllib.request
import urllib.error
from typing import Optional, BinaryIO, Dict, Any

from . import __version__
from .utils import get_or_create_bridge_token

MAX_MESSAGE_BYTES = 10 * 1024 * 1024  # 10 MB safety limit
DEFAULT_DAEMON_URL = "http://127.0.0.1:7878"
HOST_VERSION = 2


def configure_binary_stdio() -> None:
    """Ensure raw binary stdio on Windows so CRLF translation cannot corrupt framing."""
    if sys.platform == "win32":
        import msvcrt
        for stream in (sys.stdin, sys.stdout):
            if stream is not None:
                try:
                    msvcrt.setmode(stream.fileno(), os.O_BINARY)
                except Exception:
                    pass


def encode_native_message(payload: Dict[str, Any]) -> bytes:
    """Encode a dict into Chrome Native Messaging wire format ([4B LE len][JSON])."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return struct.pack("<I", len(body)) + body


def read_native_message(stream: Optional[BinaryIO] = None) -> Optional[Dict[str, Any]]:
    """
    Read one length-prefixed JSON message from `stream` (defaults to sys.stdin.buffer).
    Returns None on clean EOF. Raises ValueError on invalid length or malformed JSON.
    """
    src = stream if stream is not None else getattr(sys.stdin, "buffer", None)
    if src is None:
        return None

    raw_len = src.read(4)
    if not raw_len:
        return None
    if len(raw_len) < 4:
        raise ValueError("Truncated native message length header")

    msg_len = struct.unpack("<I", raw_len)[0]
    if msg_len == 0 or msg_len > MAX_MESSAGE_BYTES:
        raise ValueError(f"Invalid native message length: {msg_len}")

    chunks = []
    remaining = msg_len
    while remaining > 0:
        chunk = src.read(remaining)
        if not chunk:
            raise ValueError(f"Truncated native message body (expected {msg_len} bytes)")
        chunks.append(chunk)
        remaining -= len(chunk)

    raw_body = b"".join(chunks)
    parsed = json.loads(raw_body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("Native message JSON root must be an object")
    return parsed


def write_native_message(payload: Dict[str, Any], stream: Optional[BinaryIO] = None) -> None:
    """Write one length-prefixed JSON response to `stream` (defaults to sys.stdout.buffer)."""
    dst = stream if stream is not None else getattr(sys.stdout, "buffer", None)
    if dst is None:
        return
    dst.write(encode_native_message(payload))
    dst.flush()


def _post_json(url: str, payload: Dict[str, Any], timeout: float = 5.0) -> Dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-NovaFetch-Host": str(HOST_VERSION),
            "X-NovaFetch-Token": get_or_create_bridge_token(),
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def handle_native_payload(
    payload: Dict[str, Any],
    daemon_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Dispatch a single Native Messaging payload against the local desktop listener."""
    base_url = (daemon_url or os.environ.get("NOVAFETCH_DAEMON_URL", DEFAULT_DAEMON_URL)).rstrip("/")
    action = str(payload.get("action", "")).strip()

    if action == "ping":
        daemon_online = False
        daemon_version = None
        try:
            resp = _post_json(f"{base_url}/ping", {}, timeout=1.5)
            daemon_online = bool(resp.get("ok"))
            daemon_version = resp.get("version")
        except Exception:
            daemon_online = False
        return {
            "ok": True,
            "bridge": "127.0.0.1:7878",
            "version": __version__,
            "hostVersion": HOST_VERSION,
            "daemonOnline": daemon_online,
            "daemonVersion": daemon_version,
        }

    route_map = {
        "enqueue": "/enqueue",
        "enqueue_batch": "/enqueue-batch",
        "refresh_url": "/refresh-url",
    }
    if not action and "url" in payload:
        action = "enqueue"

    route = route_map.get(action)
    if not route:
        return {"ok": False, "error": f"unknown_action: {action}"}

    if action == "enqueue":
        url = str(payload.get("url", "")).strip()
        low = url.lower()
        if not (low.startswith(("http://", "https://")) or (low.startswith("magnet:?") and "xt=urn:btih:" in low)):
            return {"ok": False, "error": "invalid_url"}
    elif action == "enqueue_batch":
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            return {"ok": False, "error": "empty_batch"}
    elif action == "refresh_url":
        url = str(payload.get("url", "")).strip()
        if not url.lower().startswith(("http://", "https://")):
            return {"ok": False, "error": "invalid_url"}

    try:
        return _post_json(f"{base_url}{route}", payload, timeout=5.0)
    except urllib.error.HTTPError as exc:
        try:
            err_body = json.loads(exc.read().decode("utf-8"))
            if isinstance(err_body, dict):
                return err_body
        except Exception:
            pass
        return {"ok": False, "error": f"Desktop bridge returned HTTP {exc.code}"}
    except (urllib.error.URLError, TimeoutError, OSError):
        return {
            "ok": False,
            "error": "NovaFetch Desktop is not running on 127.0.0.1:7878",
        }


def run_native_host(
    stdin_stream: Optional[BinaryIO] = None,
    stdout_stream: Optional[BinaryIO] = None,
    daemon_url: Optional[str] = None,
) -> int:
    """
    Execute one Native Messaging request/response cycle (or stream until EOF).
    Returns process exit code 0 on clean handling.
    """
    configure_binary_stdio()
    try:
        payload = read_native_message(stdin_stream)
        if payload is None:
            return 0
        response = handle_native_payload(payload, daemon_url=daemon_url)
        write_native_message(response, stdout_stream)
        return 0
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        try:
            write_native_message({"ok": False, "error": f"malformed_request: {exc}"}, stdout_stream)
        except Exception:
            pass
        return 0
    except (BrokenPipeError, OSError):
        return 0
