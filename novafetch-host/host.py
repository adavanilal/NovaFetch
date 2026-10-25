#!/usr/bin/env python3
"""
NovaFetch Native Messaging Host
================================
Bridges Chrome/Edge/Firefox extensions to the NovaFetch daemon via the
Chrome Native Messaging protocol:

  Wire format (both directions):
    [uint32-LE: N bytes] [N bytes of UTF-8 JSON]

The host:
  1. Reads one JSON message from stdin.
  2. POSTs it to the NovaFetch daemon at 127.0.0.1:7878/enqueue.
  3. Writes the daemon's JSON response to stdout.
  4. Exits (one-shot mode, matching sendNativeMessage semantics).

Usage (test mode without daemon):
  python host.py --ping-only
"""

import sys
import json
import struct
import os
import urllib.request
import urllib.error
import uuid
import logging

# ── Windows binary-mode fix ──────────────────────────────────────────────────
# CRITICAL: Chrome Native Messaging requires raw binary stdio on Windows.
# Without this, Python's text-mode stdin/stdout translates \r\n and corrupts
# the 4-byte length prefix.
if sys.platform == "win32":
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(),  os.O_BINARY)
    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

# ── Constants ─────────────────────────────────────────────────────────────────
DAEMON_URL   = "http://127.0.0.1:7878"
ENQUEUE_PATH = "/enqueue"
PING_PATH    = "/ping"
HOST_VERSION = 1
LOG_FILE     = os.path.join(os.path.dirname(__file__), "host.log")

# ── Logging (file only — stdout is reserved for protocol data) ────────────────
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.DEBUG,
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
    msg_len = struct.unpack("<I", raw_len)[0]   # little-endian uint32
    raw_body = sys.stdin.buffer.read(msg_len)
    if len(raw_body) < msg_len:
        log.warning("Truncated message body: expected %d, got %d", msg_len, len(raw_body))
        return None
    log.debug("Read message (%d bytes): %s", msg_len, raw_body[:200])
    return json.loads(raw_body.decode("utf-8"))


def send_message(payload: dict) -> None:
    """
    Write one Native Messaging message to stdout.
    """
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(body)))
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()
    log.debug("Sent response (%d bytes): %s", len(body), body[:200])


# ── Daemon communication ──────────────────────────────────────────────────────

def call_daemon(path: str, payload: dict, timeout: int = 5) -> dict:
    """
    POST JSON payload to the NovaFetch daemon and return its JSON response.
    Raises urllib.error.URLError if the daemon is not reachable.
    """
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=DAEMON_URL + path,
        data=body,
        headers={"Content-Type": "application/json", "X-NovaFetch-Host": str(HOST_VERSION)},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


# ── Action handlers ───────────────────────────────────────────────────────────

def handle_ping(msg: dict) -> dict:
    """Echo handler — tests the host without needing the daemon."""
    return {
        "ok": True,
        "echo": msg.get("action", "ping"),
        "hostVersion": HOST_VERSION,
    }


def handle_enqueue(msg: dict) -> dict:
    """
    Validate the download payload and forward it to the NovaFetch daemon.
    Falls back to a simulated success response if the daemon is offline
    (useful for extension development without a running daemon).
    """
    url = msg.get("url", "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "invalid_url", "detail": "URL must start with http:// or https://"}

    job_payload = {
        "url":               url,
        "referrer":          msg.get("referrer", ""),
        "cookies":           msg.get("cookies", ""),
        "userAgent":         msg.get("userAgent", ""),
        "suggestedFilename": msg.get("suggestedFilename", ""),
        "formatId":          msg.get("formatId", ""),
        "requestedBy":       "browser-extension",
    }

    try:
        response = call_daemon(ENQUEUE_PATH, job_payload)
        log.info("Daemon accepted job: %s", response)
        return {"ok": True, "jobId": response.get("jobId", ""), "source": "daemon"}
    except Exception as exc:
        # Daemon offline — return a simulated job ID so the extension can still
        # test the full pipeline end-to-end without a running daemon.
        simulated_id = f"sim-{uuid.uuid4().hex[:8]}"
        log.warning("Daemon unreachable (%s); returning simulated job ID %s", exc, simulated_id)
        return {
            "ok": True,
            "jobId": simulated_id,
            "source": "simulated",
            "warning": "NovaFetch daemon not running — job was not persisted",
        }


# ── Dispatch ──────────────────────────────────────────────────────────────────

ACTION_HANDLERS = {
    "ping":    handle_ping,
    "enqueue": handle_enqueue,
}


def dispatch(msg: dict) -> dict:
    action = msg.get("action", "")
    handler = ACTION_HANDLERS.get(action)
    if handler is None:
        return {"ok": False, "error": "unknown_action", "detail": f"No handler for action '{action}'"}
    return handler(msg)


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    # Allow --ping-only CLI mode for quick host testing without Chrome
    if "--ping-only" in sys.argv:
        import sys as _sys
        test_payload = {"action": "ping"}
        body = json.dumps(test_payload).encode("utf-8")
        # Simulate reading from stdin by writing directly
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
