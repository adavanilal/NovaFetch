#!/usr/bin/env python3
"""
NovaFetch Native Messaging Host
================================
Bridges Chrome/Edge/Firefox extensions to the NovaFetch daemon via the
Chrome Native Messaging protocol:

  Wire format (both directions):
    [uint32-LE: N bytes] [N bytes of UTF-8 JSON]

Supported actions:
  - ping
  - enqueue
  - enqueue_batch
  - refresh_url
"""

import sys
import json
import struct
import os
import urllib.request
import urllib.error
import logging

# ── Windows binary-mode fix ──────────────────────────────────────────────────
# CRITICAL: Chrome Native Messaging requires raw binary stdio on Windows.
# Without this, Python's text-mode stdin/stdout translates \r\n and corrupts
# the 4-byte length prefix.
if sys.platform == "win32":
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

# ── Constants ─────────────────────────────────────────────────────────────────
DAEMON_URL = os.environ.get("NOVAFETCH_DAEMON_URL", "http://127.0.0.1:7878").rstrip("/")
ENQUEUE_PATH = "/enqueue"
ENQUEUE_BATCH_PATH = "/enqueue-batch"
REFRESH_URL_PATH = "/refresh-url"
PING_PATH = "/ping"
HOST_VERSION = 2
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host.log")

# ── Logging (file only — stdout is reserved for protocol data) ────────────────
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
)
log = logging.getLogger("novafetch-host")


# ── Protocol helpers ──────────────────────────────────────────────────────────

def read_message() -> dict | None:
    """
    Read one Native Messaging message from stdin.
    Returns the parsed JSON dict, or None if stdin is closed / EOF.
    """
    raw_len = sys.stdin.buffer.read(4)
    if len(raw_len) < 4:
        log.info("stdin closed (EOF on length header)")
        return None
    msg_len = struct.unpack("<I", raw_len)[0]
    raw_body = sys.stdin.buffer.read(msg_len)
    if len(raw_body) < msg_len:
        log.warning("Truncated message body: expected %d, got %d", msg_len, len(raw_body))
        return None
    log.debug("Read message (%d bytes)", msg_len)
    return json.loads(raw_body.decode("utf-8"))


def send_message(payload: dict) -> None:
    """Write one Native Messaging message to stdout."""
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(body)))
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()
    log.debug("Sent response (%d bytes)", len(body))


# ── Daemon communication ──────────────────────────────────────────────────────

def _read_bridge_token() -> str:
    env_tok = os.environ.get("NOVAFETCH_BRIDGE_TOKEN", "").strip()
    if env_tok:
        return env_tok
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    tok_path = os.path.join(base, "NovaFetch", "bridge.token")
    try:
        if os.path.isfile(tok_path):
            with open(tok_path, "r", encoding="utf-8") as f:
                return f.read().strip()
    except OSError:
        pass
    return ""


def call_daemon(path: str, payload: dict, timeout: int = 5) -> dict:
    """
    POST JSON payload to the NovaFetch daemon and return its JSON response.
    Raises urllib.error.URLError / HTTPError if the daemon is not reachable or errors.
    """
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-NovaFetch-Host": str(HOST_VERSION)}
    token = _read_bridge_token()
    if token:
        headers["X-NovaFetch-Token"] = token
    req = urllib.request.Request(
        url=DAEMON_URL + path,
        data=body,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _daemon_offline_error(exc: Exception) -> dict:
    log.warning("NovaFetch daemon unreachable: %s", exc)
    return {
        "ok": False,
        "error": "daemon_offline",
        "detail": "NovaFetch Desktop is offline. Please open NovaFetch Desktop and try again.",
    }


# ── Action handlers ───────────────────────────────────────────────────────────

def handle_ping(msg: dict) -> dict:
    """Ping host and also probe desktop daemon reachability."""
    daemon_online = False
    daemon_version = None
    try:
        daemon_resp = call_daemon(PING_PATH, {}, timeout=2)
        daemon_online = bool(daemon_resp.get("ok"))
        daemon_version = daemon_resp.get("version")
    except Exception:
        daemon_online = False

    return {
        "ok": True,
        "echo": msg.get("action", "ping"),
        "hostVersion": HOST_VERSION,
        "daemonOnline": daemon_online,
        "daemonVersion": daemon_version,
    }


def _normalize_enqueue_item(msg: dict) -> dict:
    return {
        "url": msg.get("url", "").strip(),
        "referrer": msg.get("referrer", ""),
        "cookies": msg.get("cookies", ""),
        "userAgent": msg.get("userAgent", ""),
        "suggestedFilename": msg.get("suggestedFilename", ""),
        "formatId": msg.get("formatId", ""),
        "queueName": msg.get("queueName", ""),
        "requestedBy": "browser-extension",
    }


def _is_supported_source(url: str) -> bool:
    low = url.strip().lower()
    return low.startswith(("http://", "https://")) or (low.startswith("magnet:?") and "xt=urn:btih:" in low)


def handle_enqueue(msg: dict) -> dict:
    """Validate the download payload and forward it to the NovaFetch daemon."""
    url = msg.get("url", "").strip()
    if not _is_supported_source(url):
        return {"ok": False, "error": "invalid_url", "detail": "URL must be http://, https://, or magnet:?btih"}

    job_payload = _normalize_enqueue_item(msg)

    try:
        response = call_daemon(ENQUEUE_PATH, job_payload)
        log.info("Daemon accepted job: %s", response)
        if not response.get("ok"):
            return {"ok": False, "error": response.get("error", "daemon_rejected")}
        return {"ok": True, "jobId": response.get("jobId", ""), "source": "daemon"}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"daemon_http_{exc.code}", "detail": str(exc)}
    except Exception as exc:
        return _daemon_offline_error(exc)


def handle_enqueue_batch(msg: dict) -> dict:
    """Forward a batch of download items to the NovaFetch daemon."""
    raw_items = msg.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return {"ok": False, "error": "empty_batch", "detail": "No valid URLs provided"}

    valid_items = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip()
        if _is_supported_source(url):
            valid_items.append(_normalize_enqueue_item(item))

    if not valid_items:
        return {"ok": False, "error": "invalid_url", "detail": "No valid http/https/magnet URLs in batch"}

    try:
        response = call_daemon(ENQUEUE_BATCH_PATH, {"items": valid_items})
        if not response.get("ok"):
            return {"ok": False, "error": response.get("error", "daemon_rejected")}
        return {
            "ok": True,
            "jobIds": response.get("jobIds", []),
            "count": len(response.get("jobIds", [])),
            "source": "daemon",
        }
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"daemon_http_{exc.code}", "detail": str(exc)}
    except Exception as exc:
        return _daemon_offline_error(exc)


def handle_refresh_url(msg: dict) -> dict:
    """Forward a refreshed stream/CDN URL for an expired task."""
    url = msg.get("url", "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "invalid_url", "detail": "URL must start with http:// or https://"}

    payload = {
        "jobId": msg.get("jobId", ""),
        "url": url,
        "referrer": msg.get("referrer", ""),
        "cookies": msg.get("cookies", ""),
        "userAgent": msg.get("userAgent", ""),
        "suggestedFilename": msg.get("suggestedFilename", ""),
    }
    try:
        response = call_daemon(REFRESH_URL_PATH, payload)
        return response
    except urllib.error.HTTPError as exc:
        return {"ok": False, "error": f"daemon_http_{exc.code}", "detail": str(exc)}
    except Exception as exc:
        return _daemon_offline_error(exc)


# ── Dispatch ──────────────────────────────────────────────────────────────────

ACTION_HANDLERS = {
    "ping": handle_ping,
    "enqueue": handle_enqueue,
    "enqueue_batch": handle_enqueue_batch,
    "refresh_url": handle_refresh_url,
}


def dispatch(msg: dict) -> dict:
    action = msg.get("action", "")
    handler = ACTION_HANDLERS.get(action)
    if handler is None:
        return {"ok": False, "error": "unknown_action", "detail": f"No handler for action '{action}'"}
    return handler(msg)


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    if "--ping-only" in sys.argv:
        test_payload = {"action": "ping"}
        response = dispatch(test_payload)
        print(json.dumps(response, indent=2))
        return

    log.info("NovaFetch host started (pid=%d)", os.getpid())
    msg = read_message()
    if msg is None:
        log.error("No message received; exiting")
        sys.exit(1)

    log.info("Received action='%s' url='%s'", msg.get("action"), msg.get("url", ""))
    response = dispatch(msg)
    send_message(response)
    log.info("Host finished cleanly")


if __name__ == "__main__":
    main()
