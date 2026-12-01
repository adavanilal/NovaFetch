#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NovaFetch Host Test Suite - v1.1.0
==================================
Tests the native messaging host wire format, offline error reporting,
and live daemon forwarding (enqueue, enqueue_batch, refresh_url).
"""

import io
import os
import sys
import json
import struct
import threading
import subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

HOST_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
PYTHON = sys.executable


def frame(payload: dict) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    return struct.pack("<I", len(body)) + body


def unframe(data: bytes) -> dict | None:
    if len(data) < 4:
        return None
    length = struct.unpack("<I", data[:4])[0]
    body = data[4:4 + length]
    return json.loads(body.decode("utf-8"))


def call_host(payload: dict, daemon_url: str = "http://127.0.0.1:59999", timeout: int = 10) -> dict | str:
    env = os.environ.copy()
    env["NOVAFETCH_DAEMON_URL"] = daemon_url
    try:
        result = subprocess.run(
            [PYTHON, HOST_PY],
            input=frame(payload),
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace")
            return f"HOST_EXIT_ERROR({result.returncode}): {stderr.strip()}"
        response = unframe(result.stdout)
        if response is None:
            return f"EMPTY_RESPONSE stdout={result.stdout!r}"
        return response
    except subprocess.TimeoutExpired:
        return "TIMEOUT"
    except Exception as exc:
        return f"EXCEPTION: {exc}"


class _MockDaemonHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        if self.path == "/ping":
            resp = {"ok": True, "version": "1.1.0"}
        elif self.path == "/enqueue":
            resp = {"ok": True, "jobId": "nf-mock123"}
        elif self.path == "/enqueue-batch":
            items = body.get("items", [])
            resp = {"ok": True, "jobIds": [f"nf-b{i}" for i in range(len(items))]}
        elif self.path == "/refresh-url":
            resp = {"ok": True, "jobId": body.get("jobId") or "nf-refreshed"}
        else:
            resp = {"ok": False, "error": "not_found"}
        raw = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


TESTS = []


def test(name):
    def decorator(fn):
        TESTS.append((name, fn))
        return fn
    return decorator


@test("S1-A: ping action returns ok=true, hostVersion, and daemonOnline")
def test_ping():
    resp = call_host({"action": "ping"})
    assert isinstance(resp, dict), f"Expected dict, got: {resp}"
    assert resp.get("ok") is True, f"ok not True: {resp}"
    assert resp.get("echo") == "ping", f"echo field wrong: {resp}"
    assert "hostVersion" in resp, f"hostVersion missing: {resp}"
    assert resp.get("daemonOnline") is False, f"Expected offline daemon: {resp}"


@test("S1-B: unknown action returns ok=false with error field")
def test_unknown_action():
    resp = call_host({"action": "fly_to_moon"})
    assert isinstance(resp, dict), f"Expected dict, got: {resp}"
    assert resp.get("ok") is False, f"Expected ok=false: {resp}"
    assert "error" in resp, f"error field missing: {resp}"


@test("S1-C: enqueue when daemon offline returns ok=false (daemon_offline)")
def test_enqueue_offline():
    resp = call_host({
        "action": "enqueue",
        "url": "https://speed.hetzner.de/100MB.bin",
        "suggestedFilename": "100MB.bin",
    })
    assert isinstance(resp, dict), f"Expected dict, got: {resp}"
    assert resp.get("ok") is False, f"Expected ok=false when offline: {resp}"
    assert resp.get("error") == "daemon_offline", f"Expected daemon_offline: {resp}"


@test("S1-D: enqueue with invalid (non-http) URL returns ok=false")
def test_enqueue_invalid_url():
    resp = call_host({"action": "enqueue", "url": "ftp://example.com/file.zip"})
    assert isinstance(resp, dict), f"Expected dict, got: {resp}"
    assert resp.get("ok") is False, f"Expected ok=false: {resp}"
    assert resp.get("error") == "invalid_url", f"Wrong error code: {resp}"


@test("S1-E: enqueue with empty URL returns ok=false")
def test_enqueue_empty_url():
    resp = call_host({"action": "enqueue", "url": ""})
    assert isinstance(resp, dict), f"Expected dict, got: {resp}"
    assert resp.get("ok") is False, f"Expected ok=false for empty URL: {resp}"


@test("S1-F: response is correctly length-prefixed (wire format check)")
def test_wire_format():
    payload = {"action": "ping"}
    body = json.dumps(payload).encode("utf-8")
    framed = struct.pack("<I", len(body)) + body
    env = os.environ.copy()
    env["NOVAFETCH_DAEMON_URL"] = "http://127.0.0.1:59999"

    result = subprocess.run([PYTHON, HOST_PY], input=framed, capture_output=True, timeout=10, env=env)
    raw = result.stdout
    assert len(raw) >= 4, f"Response too short: {raw!r}"
    declared_len = struct.unpack("<I", raw[:4])[0]
    actual_body = raw[4:]
    assert declared_len == len(actual_body), "Length prefix mismatch"
    parsed = json.loads(actual_body.decode("utf-8"))
    assert parsed.get("ok") is True, f"Unexpected body: {parsed}"


@test("S1-G: live daemon enqueue, enqueue_batch, and refresh_url succeed")
def test_live_daemon_actions():
    srv = HTTPServer(("127.0.0.1", 0), _MockDaemonHandler)
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{port}"
    try:
        r_ping = call_host({"action": "ping"}, daemon_url=url)
        assert r_ping.get("daemonOnline") is True

        r_enq = call_host({"action": "enqueue", "url": "https://example.com/a.zip"}, daemon_url=url)
        assert r_enq.get("ok") is True and r_enq.get("jobId") == "nf-mock123"

        r_batch = call_host({
            "action": "enqueue_batch",
            "items": [
                {"url": "https://example.com/1.zip"},
                {"url": "https://example.com/2.zip"},
            ],
        }, daemon_url=url)
        assert r_batch.get("ok") is True and r_batch.get("count") == 2

        r_ref = call_host({
            "action": "refresh_url",
            "jobId": "nf-exp",
            "url": "https://example.com/fresh.mp4",
        }, daemon_url=url)
        assert r_ref.get("ok") is True
    finally:
        srv.shutdown()
        srv.server_close()


def run_tests():
    passed = 0
    failed = 0
    sep = "-" * 60
    print(f"\n{sep}")
    print("  NovaFetch Host Test Suite - v1.1.0")
    print(f"  Host: {HOST_PY}")
    print(f"{sep}\n")

    for name, fn in TESTS:
        try:
            fn()
            print(f"  [PASS]  {name}")
            passed += 1
        except AssertionError as exc:
            print(f"  [FAIL]  {name}\n          {exc}")
            failed += 1
        except Exception as exc:
            print(f"  [ERR ]  {name}\n          {exc}")
            failed += 1

    total = passed + failed
    print(f"\n{sep}")
    print(f"  Results: {passed}/{total} passed", end="")
    print(f"  ({failed} failed)" if failed else "  -- All tests passed!")
    print(f"{sep}\n")
    return failed == 0


if __name__ == "__main__":
    sys.exit(0 if run_tests() else 1)
