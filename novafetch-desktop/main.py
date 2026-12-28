#!/usr/bin/env python3
"""
NovaFetch — Internet Download Manager
=====================================
Dual-mode entry point for NovaFetch:
  1. Native Messaging Host mode (`--native-host` or `chrome-extension://` arg):
     Communicates via Chrome/Edge stdio framing with zero GUI initialization.
  2. Desktop GUI + HTTP Listener mode (default):
     Auto-registers the Native Messaging host manifest/registry and launches the UI.
"""

import os
import sys
import json
import ctypes
import urllib.request
from typing import Optional

# Ensure project desktop root is on sys.path both from source and frozen builds
if not getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    if BASE_DIR not in sys.path:
        sys.path.insert(0, BASE_DIR)

SINGLE_INSTANCE_MUTEX_NAME = "Local\\NovaFetch_Desktop_SingleInstance_v1"
_MUTEX_HANDLE: Optional[int] = None


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        from engine.app_installer import APP_USER_MODEL_ID
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _is_native_host_invocation(argv: list[str]) -> bool:
    for arg in argv[1:]:
        if arg == "--native-host" or arg.startswith("chrome-extension://"):
            return True
    return False


def _notify_running_instance(url_arg: Optional[str] = None, bridge_url: str = "http://127.0.0.1:7878") -> bool:
    """Ask an already-running NovaFetch GUI instance to focus itself (and optionally enqueue URL)."""
    from engine.utils import is_valid_download_source, get_or_create_bridge_token
    auth_headers = {
        "Content-Type": "application/json",
        "X-NovaFetch-Token": get_or_create_bridge_token(),
    }
    focused = False
    try:
        req = urllib.request.Request(
            f"{bridge_url}/focus",
            data=b"{}",
            headers=auth_headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            focused = bool(data.get("ok"))
    except Exception:
        focused = False

    if url_arg and is_valid_download_source(url_arg):
        try:
            payload = json.dumps({"url": url_arg}).encode("utf-8")
            req = urllib.request.Request(
                f"{bridge_url}/enqueue",
                data=payload,
                headers=auth_headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0):
                pass
        except Exception:
            pass
    return focused


def acquire_single_instance_lock() -> bool:
    """
    Ensure only one NovaFetch GUI instance runs at a time on Windows.
    Returns True if this process owns the lock, False if another instance exists.
    """
    global _MUTEX_HANDLE
    if sys.platform != "win32":
        return True
    try:
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX_NAME)
        last_err = ctypes.windll.kernel32.GetLastError()
        _MUTEX_HANDLE = handle
        ERROR_ALREADY_EXISTS = 183
        if last_err == ERROR_ALREADY_EXISTS:
            return False
        return True
    except Exception:
        return True


def _show_message(title: str, text: str) -> None:
    if sys.platform == "win32":
        try:
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)
            return
        except Exception:
            pass
    print(f"{title}: {text}")


def main() -> None:
    if _is_native_host_invocation(sys.argv):
        from engine.native_host import run_native_host
        sys.exit(run_native_host())

    if "--register-extension" in sys.argv[1:]:
        idx = sys.argv.index("--register-extension")
        ext_id = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else ""
        from engine.native_host_setup import ensure_native_host_registered
        res = ensure_native_host_registered(extension_id=ext_id or None)
        sys.exit(0 if res.get("ok") else 1)

    if "--install" in sys.argv[1:]:
        from engine.app_installer import install_app
        res = install_app()
        if "--silent" not in sys.argv[1:]:
            _show_message(
                "NovaFetch Installed",
                f"NovaFetch installed successfully!\n\nFolder: {res.get('install_dir')}\nAdded to Start Menu, Desktop, and Installed Apps.",
            )
        sys.exit(0 if res.get("ok") else 1)

    if "--uninstall" in sys.argv[1:]:
        from engine.app_installer import uninstall_app
        res = uninstall_app()
        if "--silent" not in sys.argv[1:]:
            _show_message(
                "NovaFetch Uninstalled",
                "NovaFetch shortcuts and Installed Apps entry have been removed.",
            )
        sys.exit(0 if res.get("ok") else 1)

    _set_windows_app_id()

    if "--allow-multi" not in sys.argv[1:] and not acquire_single_instance_lock():
        from engine.utils import is_valid_download_source
        url_arg = next((a for a in sys.argv[1:] if is_valid_download_source(a)), None)
        _notify_running_instance(url_arg=url_arg)
        sys.exit(0)

    from engine.native_host_setup import ensure_native_host_registered
    ensure_native_host_registered()

    from ui.app import NovaFetchApp
    app = NovaFetchApp()
    from engine.utils import is_valid_download_source
    initial_cli = next((a for a in sys.argv[1:] if is_valid_download_source(a)), None)
    if initial_cli:
        app.after(300, lambda: app._open_add_dialog(initial_url=initial_cli))
    app.mainloop()


if __name__ == "__main__":
    main()
