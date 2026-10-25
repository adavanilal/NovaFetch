#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys, io
# Force UTF-8 output on Windows so box-drawing chars don't crash cp1252
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

"""
NovaFetch Host Test Suite - Slice S1
======================================
Tests the native messaging host in isolation WITHOUT Chrome or the daemon.
Simulates exactly what Chrome does: writes a length-prefixed JSON message to
stdin and reads the length-prefixed JSON response from stdout.

Run:
    python test_host.py

All tests print PASS / FAIL and exit with code 0 if all pass, 1 otherwise.
"""

import struct
import json
import subprocess
import sys
import os

HOST_PY = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
PYTHON  = sys.executable


# ── Wire-protocol helpers (mirrors Chrome's framing) ─────────────────────────

def frame(payload: dict) -> bytes:
    body = json.dumps(payload).encode("utf-8")
    return struct.pack("<I", len(body)) + body


def unframe(data: bytes) -> dict | None:
    if len(data) < 4:
        return None
    length = struct.unpack("<I", data[:4])[0]
    body   = data[4:4 + length]
    return json.loads(body.decode("utf-8"))


def call_host(payload: dict, timeout: int = 10) -> dict | str:
    """Spawn the host, send one message, return the parsed JSON response."""
    try:
        result = subprocess.run(
            [PYTHON, HOST_PY],
            input=frame(payload),
            capture_output=True,
            timeout=timeout,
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


# ── Individual test cases ─────────────────────────────────────────────────────

TESTS = []

def test(name):
    """Decorator to register a test function."""
    def decorator(fn):
        TESTS.append((name, fn))
        return fn
    return decorator


@test("S1-A: ping action returns ok=true and echoes action name")
def test_ping():
    resp = call_host({"action": "ping"})
    assert isinstance(resp, dict),             f"Expected dict, got: {resp}"
    assert resp.get("ok") is True,             f"ok not True: {resp}"
    assert resp.get("echo") == "ping",         f"echo field wrong: {resp}"
    assert "hostVersion" in resp,              f"hostVersion missing: {resp}"


@test("S1-B: unknown action returns ok=false with error field")
def test_unknown_action():
    resp = call_host({"action": "fly_to_moon"})
    assert isinstance(resp, dict),             f"Expected dict, got: {resp}"
    assert resp.get("ok") is False,            f"Expected ok=false: {resp}"
    assert "error" in resp,                    f"error field missing: {resp}"


@test("S1-C: enqueue with valid URL returns ok=true and a jobId")
def test_enqueue_valid_url():
    resp = call_host({
        "action": "enqueue",
        "url": "https://speed.hetzner.de/100MB.bin",
        "referrer": "https://speed.hetzner.de",
        "suggestedFilename": "100MB.bin",
    })
    assert isinstance(resp, dict),             f"Expected dict, got: {resp}"
    assert resp.get("ok") is True,             f"ok not True: {resp}"
    assert "jobId" in resp,                    f"jobId missing: {resp}"
    job_id = resp["jobId"]
    assert len(job_id) > 0,                   f"jobId is empty: {resp}"
    # Daemon is unlikely to be running; the host should gracefully fall back
    source = resp.get("source", "")
    assert source in ("daemon", "simulated"),  f"Unexpected source: {resp}"


@test("S1-D: enqueue with invalid (non-http) URL returns ok=false")
def test_enqueue_invalid_url():
    resp = call_host({
        "action": "enqueue",
        "url": "ftp://example.com/file.zip",
    })
    assert isinstance(resp, dict),             f"Expected dict, got: {resp}"
    assert resp.get("ok") is False,            f"Expected ok=false: {resp}"
    assert resp.get("error") == "invalid_url", f"Wrong error code: {resp}"


@test("S1-E: enqueue with empty URL returns ok=false")
def test_enqueue_empty_url():
    resp = call_host({"action": "enqueue", "url": ""})
    assert isinstance(resp, dict),             f"Expected dict, got: {resp}"
    assert resp.get("ok") is False,            f"Expected ok=false for empty URL: {resp}"


@test("S1-F: response is correctly length-prefixed (wire format check)")
def test_wire_format():
    payload = {"action": "ping"}
    body    = json.dumps(payload).encode("utf-8")
    framed  = struct.pack("<I", len(body)) + body

    result = subprocess.run(
        [PYTHON, HOST_PY],
        input=framed,
        capture_output=True,
        timeout=10,
    )
    raw = result.stdout
    assert len(raw) >= 4,                      f"Response too short: {raw!r}"
    declared_len = struct.unpack("<I", raw[:4])[0]
    actual_body  = raw[4:]
    assert declared_len == len(actual_body),   (
        f"Length prefix mismatch: header says {declared_len}, "
        f"actual body is {len(actual_body)} bytes"
    )
    parsed = json.loads(actual_body.decode("utf-8"))
    assert parsed.get("ok") is True,           f"Unexpected body: {parsed}"


# ── Runner ────────────────────────────────────────────────────────────────────

def run_tests():
    passed = 0
    failed = 0
    sep = "-" * 60
    print(f"\n{sep}")
    print(f"  NovaFetch Host Test Suite - Slice S1")
    print(f"  Host: {HOST_PY}")
    print(f"{sep}\n")

    for name, fn in TESTS:
        try:
            fn()
            print(f"  [PASS]  {name}")
            passed += 1
        except AssertionError as exc:
            print(f"  [FAIL]  {name}")
            print(f"          {exc}")
            failed += 1
        except Exception as exc:
            print(f"  [ERR ]  {name}")
            print(f"          {exc}")
            failed += 1

    total = passed + failed
    print(f"\n{sep}")
    print(f"  Results: {passed}/{total} passed", end="")
    if failed:
        print(f"  ({failed} failed)")
    else:
        print("  -- All tests passed!")
    print(f"{sep}\n")
    return failed == 0


if __name__ == "__main__":
    ok = run_tests()
    sys.exit(0 if ok else 1)
