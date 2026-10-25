#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys, io
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
"""
NovaFetch Host Installer (Windows)
====================================
Registers the NovaFetch native messaging host manifest in the Windows Registry
so Chrome (and optionally Edge) can discover and spawn host.py on demand.

Run as a normal user (HKCU — no admin required):
    python install.py [--extension-id <ID>] [--uninstall] [--edge]

After loading the extension in chrome://extensions/ (developer mode),
copy the generated extension ID and re-run:
    python install.py --extension-id abcdefghijklmnopabcdefghijklmnop
"""

import winreg
import json
import os
import sys
import argparse
import subprocess

HOST_NAME        = "com.novafetch.host"
MANIFEST_FILE    = "com.novafetch.host.json"
CHROME_REG_BASE  = r"Software\Google\Chrome\NativeMessagingHosts"
EDGE_REG_BASE    = r"Software\Microsoft\Edge\NativeMessagingHosts"
FIREFOX_HOSTS_DIR = os.path.expandvars(r"%APPDATA%\Mozilla\NativeMessagingHosts")


def get_manifest_path() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), MANIFEST_FILE))


def get_host_path() -> str:
    """Return the path used inside the manifest. On Windows the path must be
    absolute OR point to the Python interpreter with the script as argument
    because Chrome does not execute .py files directly."""
    host_py = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
    python   = sys.executable
    # Use a .bat wrapper so Chrome can invoke it directly
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "host_wrapper.bat"))


def write_wrapper_bat() -> None:
    """Create a .bat launcher Chrome can execute directly."""
    bat_path = os.path.join(os.path.dirname(__file__), "host_wrapper.bat")
    host_py  = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
    python   = sys.executable
    content  = f'@echo off\n"{python}" "{host_py}" %*\n'
    with open(bat_path, "w") as f:
        f.write(content)
    print(f"  ✓ Wrapper written: {bat_path}")


def update_manifest(extension_id: str | None) -> dict:
    manifest_path = get_manifest_path()
    with open(manifest_path) as f:
        manifest = json.load(f)

    # Update the path to point to the .bat wrapper
    manifest["path"] = get_host_path()

    if extension_id:
        manifest["allowed_origins"] = [f"chrome-extension://{extension_id}/"]
        print(f"  ✓ allowed_origins set to chrome-extension://{extension_id}/")
    else:
        print("  ⚠ No extension ID provided; allowed_origins left as placeholder")
        print("    Re-run with --extension-id <ID> after loading the extension in Chrome.")

    with open(manifest_path, "w") as f:
        json.dump(manifest, f, indent=2)
    print(f"  ✓ Manifest updated: {manifest_path}")
    return manifest


def register_browser(reg_base: str, browser_name: str, manifest_path: str) -> None:
    key_path = rf"{reg_base}\{HOST_NAME}"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            winreg.SetValueEx(key, "", 0, winreg.REG_SZ, manifest_path)
        print(f"  ✓ {browser_name} registry key written: HKCU\\{key_path}")
    except Exception as exc:
        print(f"  ✗ Failed to write {browser_name} registry key: {exc}", file=sys.stderr)


def unregister_browser(reg_base: str, browser_name: str) -> None:
    key_path = rf"{reg_base}\{HOST_NAME}"
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)
        print(f"  ✓ {browser_name} registry key removed")
    except FileNotFoundError:
        print(f"  – {browser_name} registry key not found (already removed?)")
    except Exception as exc:
        print(f"  ✗ Failed to remove {browser_name} registry key: {exc}", file=sys.stderr)


def install(args) -> None:
    print("\n── NovaFetch Host Installer ────────────────────────────────────")
    write_wrapper_bat()
    update_manifest(args.extension_id)
    manifest_path = get_manifest_path()
    register_browser(CHROME_REG_BASE, "Chrome", manifest_path)
    if args.edge:
        register_browser(EDGE_REG_BASE, "Edge", manifest_path)
    print("\n✅ Installation complete.")
    print("   Load the novafetch-extension in chrome://extensions (Developer mode → Load unpacked)")
    print("   Then re-run:  python install.py --extension-id <YOUR_EXTENSION_ID>")


def uninstall(args) -> None:
    print("\n── NovaFetch Host Uninstaller ──────────────────────────────────")
    unregister_browser(CHROME_REG_BASE, "Chrome")
    if args.edge:
        unregister_browser(EDGE_REG_BASE, "Edge")
    print("\n✅ Uninstallation complete.")


def verify() -> None:
    """Quick self-test: simulate Chrome sending a ping message."""
    print("\n── Host Self-Test (ping) ───────────────────────────────────────")
    host_py = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
    import struct, json as _json, subprocess as _sp
    payload = _json.dumps({"action": "ping"}).encode("utf-8")
    message = struct.pack("<I", len(payload)) + payload

    result = _sp.run(
        [sys.executable, host_py],
        input=message,
        capture_output=True,
        timeout=10,
    )
    stdout = result.stdout
    if len(stdout) < 4:
        print("  ✗ Host returned no data — check host.log for errors")
        return
    resp_len = struct.unpack("<I", stdout[:4])[0]
    resp_json = _json.loads(stdout[4:4+resp_len].decode("utf-8"))
    if resp_json.get("ok"):
        print(f"  ✓ Ping OK: {resp_json}")
    else:
        print(f"  ✗ Unexpected response: {resp_json}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NovaFetch Native Host Installer")
    parser.add_argument("--extension-id", help="Chrome extension ID (32 lowercase chars)")
    parser.add_argument("--uninstall",    action="store_true", help="Remove registry keys")
    parser.add_argument("--edge",         action="store_true", help="Also register for Edge")
    parser.add_argument("--verify",       action="store_true", help="Run self-test ping only")
    args = parser.parse_args()

    if args.verify:
        verify()
    elif args.uninstall:
        uninstall(args)
    else:
        install(args)
