#!/usr/bin/env python3
"""
NovaFetch Dual-Mode Native Host & Packaging Tests
=================================================
Automated verification of:
  1. Chrome 4-byte little-endian framing encode/decode & bounds checks
  2. Dual-mode `main.py --native-host` forwarding (ping, enqueue online vs offline)
  3. Automatic manifest generation (UTF-8, valid JSON) & safe registry setup
  4. Release ZIP structure (`NovaFetch.exe` + `novafetch-extension/` only)
"""

import io
import os
import sys
import json
import struct
import zipfile
import tempfile
import subprocess
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
DESKTOP_DIR = REPO_ROOT / "novafetch-desktop"
SCRIPTS_DIR = REPO_ROOT / "scripts"

for p in (str(DESKTOP_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from engine import __version__
from engine.native_host import (
    encode_native_message,
    read_native_message,
    write_native_message,
    handle_native_payload,
    run_native_host,
    MAX_MESSAGE_BYTES,
)
from engine.native_host_setup import (
    write_native_manifest,
    save_extension_id,
    ensure_native_host_registered,
    register_windows_registry,
    validate_extension_id,
)
from engine.manager import DownloadManager
from engine.listener import BridgeServer
from engine.app_installer import install_app, uninstall_app, resolve_launch_command
import main as main_entry
import package_release


def _unframe_bytes(raw: bytes) -> dict:
    assert len(raw) >= 4, f"Expected >= 4 bytes, got {len(raw)}"
    length = struct.unpack("<I", raw[:4])[0]
    body = raw[4 : 4 + length]
    assert len(body) == length, "Truncated framed response"
    return json.loads(body.decode("utf-8"))


class TestNativeHostAndPackaging(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()

    def test_01_native_framing_roundtrip_and_validation(self):
        """Encode/decode 4-byte LE framing and reject invalid lengths."""
        sample = {"action": "ping", "extra": "utf8-✓"}
        framed = encode_native_message(sample)
        declared_len = struct.unpack("<I", framed[:4])[0]
        self.assertEqual(declared_len, len(framed) - 4)

        decoded = read_native_message(io.BytesIO(framed))
        self.assertEqual(decoded, sample)

        # Clean EOF returns None
        self.assertIsNone(read_native_message(io.BytesIO(b"")))

        # Oversized length fails safely
        oversized = struct.pack("<I", MAX_MESSAGE_BYTES + 1) + b"{}"
        with self.assertRaises(ValueError):
            read_native_message(io.BytesIO(oversized))

        # Write helper round-trip
        out = io.BytesIO()
        write_native_message({"ok": True}, out)
        self.assertEqual(_unframe_bytes(out.getvalue()), {"ok": True})

    def test_02_native_host_offline_and_online_forwarding(self):
        """--native-host handles ping, offline error, and live bridge enqueue."""
        main_py = str(DESKTOP_DIR / "main.py")
        env = os.environ.copy()
        env["NOVAFETCH_DAEMON_URL"] = "http://127.0.0.1:59997"

        # 1. Subprocess --native-host ping (offline daemon still succeeds ping)
        proc = subprocess.run(
            [sys.executable, main_py, "--native-host"],
            input=encode_native_message({"action": "ping"}),
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(proc.returncode, 0)
        ping_resp = _unframe_bytes(proc.stdout)
        self.assertTrue(ping_resp.get("ok"))
        self.assertEqual(ping_resp.get("bridge"), "127.0.0.1:7878")
        self.assertEqual(ping_resp.get("version"), __version__)
        self.assertFalse(ping_resp.get("daemonOnline"))

        # 2. Subprocess --native-host enqueue when offline returns explicit error
        proc_off = subprocess.run(
            [sys.executable, main_py, "--native-host"],
            input=encode_native_message({"action": "enqueue", "url": "https://example.com/a.zip"}),
            capture_output=True,
            timeout=10,
            env=env,
        )
        self.assertEqual(proc_off.returncode, 0)
        off_resp = _unframe_bytes(proc_off.stdout)
        self.assertFalse(off_resp.get("ok"))
        self.assertEqual(off_resp.get("error"), "NovaFetch Desktop is not running on 127.0.0.1:7878")

        # 3. Live BridgeServer forwarding via chrome-extension:// auto-detection
        db_path = os.path.join(self.temp_dir, "bridge_test.db")
        manager = DownloadManager(downloads_folder=self.temp_dir, db_path=db_path)
        bridge = BridgeServer(manager=manager, port=0)
        self.assertTrue(bridge.start())
        env["NOVAFETCH_DAEMON_URL"] = f"http://127.0.0.1:{bridge.port}"
        try:
            proc_on = subprocess.run(
                [sys.executable, main_py, "chrome-extension://domjcojclakifehfaeloecpdiedpgnpn/"],
                input=encode_native_message({
                    "action": "enqueue",
                    "url": "https://example.com/archive.zip",
                    "suggestedFilename": "archive.zip",
                }),
                capture_output=True,
                timeout=10,
                env=env,
            )
            self.assertEqual(proc_on.returncode, 0)
            on_resp = _unframe_bytes(proc_on.stdout)
            self.assertTrue(on_resp.get("ok"), on_resp)
            self.assertTrue(str(on_resp.get("jobId", "")).startswith("nf-"))
        finally:
            manager.shutdown()
            bridge.stop()

    def test_03_run_native_host_handles_malformed_json(self):
        """Malformed JSON on stdin yields structured error without raising."""
        bad_payload = struct.pack("<I", 5) + b"{bad!"
        out = io.BytesIO()
        code = run_native_host(stdin_stream=io.BytesIO(bad_payload), stdout_stream=out)
        self.assertEqual(code, 0)
        resp = _unframe_bytes(out.getvalue())
        self.assertFalse(resp.get("ok"))
        self.assertIn("malformed_request", resp.get("error", ""))

    def test_04_manifest_generation_and_safe_registry(self):
        """Test UTF-8 manifest creation, extension ID validation, and safe registry helper."""
        app_dir = os.path.join(self.temp_dir, "NovaFetchAppData")
        ext_id = "abcdefghijklmnopabcdefghijklmnop"
        self.assertEqual(validate_extension_id(ext_id.upper()), ext_id)

        with self.assertRaises(ValueError):
            validate_extension_id("invalid-id")

        # Source mode generates .cmd wrapper and valid UTF-8 JSON manifest
        origins = save_extension_id(ext_id, app_data_dir=app_dir)
        self.assertEqual(origins[0], f"chrome-extension://{ext_id}/")
        manifest_path = write_native_manifest(app_data_dir=app_dir, allowed_origins=origins)
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["name"], "com.novafetch.host")
        self.assertEqual(data["type"], "stdio")
        self.assertTrue(os.path.exists(data["path"]))
        self.assertIn(f"chrome-extension://{ext_id}/", data["allowed_origins"])

        # Frozen mode points directly to NovaFetch.exe
        with mock.patch.object(sys, "frozen", True, create=True), \
             mock.patch.object(sys, "executable", r"C:\Apps\NovaFetch\NovaFetch.exe"):
            frozen_manifest = write_native_manifest(app_data_dir=app_dir, allowed_origins=origins)
            with open(frozen_manifest, "r", encoding="utf-8") as f:
                fdata = json.load(f)
            self.assertEqual(fdata["path"], os.path.abspath(r"C:\Apps\NovaFetch\NovaFetch.exe"))

        # Safe registry wrapper catches winreg exceptions gracefully
        with mock.patch.dict(sys.modules, {"winreg": None}):
            res = register_windows_registry(manifest_path)
            self.assertEqual(res, {"chrome": False, "edge": False})

        with mock.patch("engine.native_host_setup.register_windows_registry", return_value={"chrome": True, "edge": True}):
            res = ensure_native_host_registered(extension_id=ext_id, app_data_dir=app_dir)
            self.assertTrue(res["ok"])
            self.assertEqual(res["registry"], {"chrome": True, "edge": True})

    def test_05_release_zip_contains_only_exe_and_clean_extension(self):
        """Release ZIP must contain only NovaFetch.exe and novafetch-extension/ without dev junk."""
        fake_exe = Path(self.temp_dir) / "NovaFetch.exe"
        fake_exe.write_bytes(b"MZ-DUMMY-EXE")

        ext_dir = Path(self.temp_dir) / "ext"
        (ext_dir / "icons").mkdir(parents=True)
        (ext_dir / "__pycache__").mkdir()
        (ext_dir / ".git").mkdir()
        (ext_dir / "manifest.json").write_text('{"manifest_version": 3}', encoding="utf-8")
        (ext_dir / "background.js").write_text("// bg", encoding="utf-8")
        (ext_dir / "icons" / "icon16.png").write_bytes(b"PNG")
        (ext_dir / ".DS_Store").write_bytes(b"junk")
        (ext_dir / "test_dev.js").write_text("// test", encoding="utf-8")
        (ext_dir / "__pycache__" / "junk.pyc").write_bytes(b"pyc")
        (ext_dir / ".git" / "HEAD").write_text("ref", encoding="utf-8")

        out_zip = Path(self.temp_dir) / "NovaFetch-Test.zip"
        package_release.package_release_zip(fake_exe, out_zip=out_zip, extension_dir=ext_dir)

        with zipfile.ZipFile(out_zip, "r") as z:
            names = sorted(z.namelist())

        self.assertEqual(
            names,
            [
                "NovaFetch.exe",
                "novafetch-extension/background.js",
                "novafetch-extension/icons/icon16.png",
                "novafetch-extension/manifest.json",
            ],
        )

    def test_06_single_instance_focus_bridge_and_installer(self):
        """Test /focus bridge callback, duplicate-launch forwarding, and per-user Windows installer."""
        import threading
        import urllib.request

        focused_event = threading.Event()
        db_path = os.path.join(self.temp_dir, "focus_test.db")
        manager = DownloadManager(downloads_folder=self.temp_dir, db_path=db_path)
        bridge = BridgeServer(manager=manager, port=0, on_focus=focused_event.set)
        self.assertTrue(bridge.start())
        try:
            ok = main_entry._notify_running_instance(
                url_arg="https://example.com/setup.zip",
                bridge_url=f"http://127.0.0.1:{bridge.port}",
            )
            self.assertTrue(ok)
            self.assertTrue(focused_event.wait(timeout=2.0))
            tasks = manager.get_live_tasks()
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["url"], "https://example.com/setup.zip")
        finally:
            manager.shutdown()
            bridge.stop()

        # Verify source-mode launch resolution targets pythonw.exe when available
        inst_dir = os.path.join(self.temp_dir, "Programs", "NovaFetch")
        sm_root = os.path.join(self.temp_dir, "StartMenuPrograms")
        desk_dir = os.path.join(self.temp_dir, "Desktop")
        target, args, workdir, uninst = resolve_launch_command(inst_dir)
        self.assertTrue(target.lower().endswith(("pythonw.exe", "python.exe", "novafetch.exe")))
        self.assertIn("--uninstall", uninst)

        with mock.patch("engine.app_installer.register_uninstall_entry", return_value=True), \
             mock.patch("engine.app_installer.unregister_uninstall_entry", return_value=True), \
             mock.patch("engine.app_installer.ensure_native_host_registered", return_value={"ok": True}):
            res = install_app(
                install_dir=inst_dir,
                start_menu_root=sm_root,
                desktop_dir=desk_dir,
                create_desktop_shortcut=True,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(os.path.isdir(inst_dir))
            if sys.platform == "win32":
                self.assertTrue(os.path.exists(res["start_menu_shortcut"]))
                self.assertTrue(os.path.exists(res["desktop_shortcut"]))

            ures = uninstall_app(
                install_dir=inst_dir,
                start_menu_root=sm_root,
                desktop_dir=desk_dir,
            )
            self.assertTrue(ures["ok"])
            self.assertFalse(os.path.exists(os.path.join(sm_root, "NovaFetch.lnk")))
            self.assertFalse(os.path.exists(os.path.join(desk_dir, "NovaFetch.lnk")))


if __name__ == "__main__":
    unittest.main()
