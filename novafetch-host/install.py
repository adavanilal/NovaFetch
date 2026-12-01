#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NovaFetch Host Installer (Windows)
====================================
Registers the NovaFetch native messaging host manifest in the Windows Registry
so Chrome and Edge can discover and spawn host.py on demand.

Run as a normal user (HKCU — no admin required):
    python install.py [--extension-id <ID>] [--uninstall] [--no-edge] [--verify]

After loading the extension in chrome://extensions/ or edge://extensions/,
copy the generated 32-character extension ID and run:
    python install.py --extension-id abcdefghijklmnopabcdefghijklmnop
"""

import io
import os
import re
import sys
import json
import winreg
import argparse
import subprocess

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

HOST_NAME = "com.novafetch.host"
MANIFEST_FILE = "com.novafetch.host.json"
TEMPLATE_FILE = "com.novafetch.host.template.json"
CHROME_REG_BASE = r"Software\Google\Chrome\NativeMessagingHosts"
EDGE_REG_BASE = r"Software\Microsoft\Edge\NativeMessagingHosts"
EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")


def get_manifest_path() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), MANIFEST_FILE))


def get_host_path() -> str:
    """Return the .bat launcher path Chrome/Edge execute directly."""
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "host_wrapper.bat"))


def validate_extension_id(extension_id: str) -> str:
    cleaned = extension_id.strip().lower()
    if not EXTENSION_ID_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid extension ID '{extension_id}'. "
            "Expected 32 lowercase characters in range a-p (e.g. domjcojclakifehfaeloecpdiedpgnpn)."
        )
    return cleaned


def write_wrapper_bat() -> None:
    """Create a .bat launcher Chrome/Edge can execute directly."""
    bat_path = get_host_path()
    host_py = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
    python = sys.executable
    content = f'@echo off\r\n"{python}" "{host_py}" %*\r\n'
    with open(bat_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(f"  ✓ Wrapper written: {bat_path}")


def _load_base_manifest() -> dict:
    manifest_path = get_manifest_path()
    template_path = os.path.abspath(os.path.join(os.path.dirname(__file__), TEMPLATE_FILE))
    for path in (manifest_path, template_path):
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
    return {
        "name": HOST_NAME,
        "description": "NovaFetch Native Messaging Host — bridges Chrome and Edge extensions to the NovaFetch download daemon",
        "path": "",
        "type": "stdio",
        "allowed_origins": ["chrome-extension://REPLACE_WITH_YOUR_EXTENSION_ID/"],
    }


def update_manifest(extension_id: str | None) -> dict:
    manifest = _load_base_manifest()
    manifest["name"] = HOST_NAME
    manifest["description"] = "NovaFetch Native Messaging Host — bridges Chrome and Edge extensions to the NovaFetch download daemon"
    manifest["path"] = get_host_path()
    manifest["type"] = "stdio"

    if extension_id:
        valid_id = validate_extension_id(extension_id)
        manifest["allowed_origins"] = [f"chrome-extension://{valid_id}/"]
        print(f"  ✓ allowed_origins set to chrome-extension://{valid_id}/")
    else:
        print("  ⚠ No extension ID provided; allowed_origins left unchanged/placeholder")
        print("    Re-run with --extension-id <ID> after loading the extension in Chrome/Edge.")

    manifest_path = get_manifest_path()
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
        f.write("\n")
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
    if args.extension_id:
        try:
            validate_extension_id(args.extension_id)
        except ValueError as exc:
            print(f"  ✗ {exc}", file=sys.stderr)
            sys.exit(2)

    write_wrapper_bat()
    update_manifest(args.extension_id)
    manifest_path = get_manifest_path()
    register_browser(CHROME_REG_BASE, "Chrome", manifest_path)
    if not args.no_edge:
        register_browser(EDGE_REG_BASE, "Edge", manifest_path)
    print("\n✅ Installation complete.")
    if not args.extension_id:
        print("   Load novafetch-extension in chrome://extensions or edge://extensions (Developer mode -> Load unpacked)")
        print("   Then re-run:  python install.py --extension-id <YOUR_EXTENSION_ID>")


def uninstall(args) -> None:
    print("\n── NovaFetch Host Uninstaller ──────────────────────────────────")
    unregister_browser(CHROME_REG_BASE, "Chrome")
    if not args.no_edge:
        unregister_browser(EDGE_REG_BASE, "Edge")
    print("\n✅ Uninstallation complete.")


def verify() -> None:
    """Quick self-test: simulate Chrome sending a ping message."""
    print("\n── Host Self-Test (ping) ───────────────────────────────────────")
    host_py = os.path.abspath(os.path.join(os.path.dirname(__file__), "host.py"))
    import struct
    payload = json.dumps({"action": "ping"}).encode("utf-8")
    message = struct.pack("<I", len(payload)) + payload

    result = subprocess.run(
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
    resp_json = json.loads(stdout[4:4 + resp_len].decode("utf-8"))
    if resp_json.get("ok"):
        print(f"  ✓ Ping OK: {resp_json}")
    else:
        print(f"  ✗ Unexpected response: {resp_json}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="NovaFetch Native Host Installer")
    parser.add_argument("--extension-id", help="Chrome/Edge extension ID (32 lowercase chars a-p)")
    parser.add_argument("--uninstall", action="store_true", help="Remove registry keys")
    parser.add_argument("--edge", action="store_true", help="Register for Edge (enabled by default)")
    parser.add_argument("--no-edge", action="store_true", help="Skip registering Microsoft Edge")
    parser.add_argument("--verify", action="store_true", help="Run self-test ping only")
    args = parser.parse_args()

    if args.verify:
        verify()
    elif args.uninstall:
        uninstall(args)
    else:
        install(args)
