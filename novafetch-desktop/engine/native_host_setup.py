"""
NovaFetch Automatic Native Messaging Host Registration
======================================================
Writes %APPDATA%\\NovaFetch\\com.novafetch.host.json (UTF-8) and registers
HKCU NativeMessagingHosts keys for both Google Chrome and Microsoft Edge.

Note on browser manifest format:
  Chrome and Edge do NOT pass an `"args"` array from com.novafetch.host.json;
  they execute `"path"` directly and pass `chrome-extension://<id>/` as argv[1].
  - In frozen `NovaFetch.exe` mode: `"path"` points directly to `NovaFetch.exe`,
    and `main.py` auto-enters Native Host mode whenever `--native-host` OR a
    `chrome-extension://` argument is present (zero wrapper files needed).
  - In Python source mode: generates `%APPDATA%\\NovaFetch\\novafetch_native_host.cmd`
    invoking `python main.py --native-host %*` and points `"path"` there.
"""

import os
import re
import sys
import json
import logging
from typing import Optional, List, Dict, Any

log = logging.getLogger("novafetch.native_setup")

HOST_NAME = "com.novafetch.host"
DEFAULT_EXTENSION_ORIGIN = "chrome-extension://domjcojclakifehfaeloecpdiedpgnpn/"
EXTENSION_ID_RE = re.compile(r"^[a-p]{32}$")
ORIGIN_RE = re.compile(r"^chrome-extension://([a-p]{32})/?$")

CHROME_REG_PATH = rf"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"
EDGE_REG_PATH = rf"Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}"


def get_app_data_dir(app_data_dir: Optional[str] = None) -> str:
    if app_data_dir:
        return app_data_dir
    base = os.environ.get("APPDATA", os.path.expanduser("~"))
    return os.path.join(base, "NovaFetch")


def get_manifest_path(app_data_dir: Optional[str] = None) -> str:
    return os.path.join(get_app_data_dir(app_data_dir), f"{HOST_NAME}.json")


def get_settings_path(app_data_dir: Optional[str] = None) -> str:
    return os.path.join(get_app_data_dir(app_data_dir), "settings.json")


def validate_extension_id(extension_id: str) -> str:
    cleaned = extension_id.strip().lower()
    if not EXTENSION_ID_RE.fullmatch(cleaned):
        raise ValueError(
            f"Invalid extension ID '{extension_id}'. "
            "Expected 32 lowercase characters in range a-p."
        )
    return cleaned


def _normalize_origins(origins: List[str]) -> List[str]:
    result: List[str] = []
    seen = set()
    for orig in origins:
        m = ORIGIN_RE.fullmatch(str(orig).strip().lower())
        if m:
            norm = f"chrome-extension://{m.group(1)}/"
            if norm not in seen:
                seen.add(norm)
                result.append(norm)
    return result


def load_allowed_origins(app_data_dir: Optional[str] = None) -> List[str]:
    """Load persisted extension origins from settings.json or existing manifest."""
    candidates: List[str] = []
    settings_path = get_settings_path(app_data_dir)
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("allowed_origins"), list):
                    candidates.extend(data["allowed_origins"])
        except Exception:
            pass

    manifest_path = get_manifest_path(app_data_dir)
    if os.path.exists(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("allowed_origins"), list):
                    candidates.extend(data["allowed_origins"])
        except Exception:
            pass

    normalized = _normalize_origins(candidates)
    return normalized or [DEFAULT_EXTENSION_ORIGIN]


def save_extension_id(extension_id: str, app_data_dir: Optional[str] = None) -> List[str]:
    """Validate and persist a Chrome/Edge extension ID in settings.json."""
    valid_id = validate_extension_id(extension_id)
    new_origin = f"chrome-extension://{valid_id}/"
    existing = load_allowed_origins(app_data_dir)
    # Put the newly specified ID first while keeping other configured IDs
    merged = _normalize_origins([new_origin] + existing)

    data_dir = get_app_data_dir(app_data_dir)
    os.makedirs(data_dir, exist_ok=True)
    settings_path = get_settings_path(data_dir)
    settings: Dict[str, Any] = {}
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    settings = loaded
        except Exception:
            pass
    settings["allowed_origins"] = merged
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    return merged


def resolve_host_executable_path(
    app_data_dir: Optional[str] = None,
    main_script: Optional[str] = None,
) -> str:
    """
    Return the executable path for com.novafetch.host.json:
      - Frozen (.exe): sys.executable directly (NovaFetch.exe)
      - Source (.py):  %APPDATA%\\NovaFetch\\novafetch_native_host.cmd wrapper
    """
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)

    data_dir = get_app_data_dir(app_data_dir)
    os.makedirs(data_dir, exist_ok=True)
    cmd_path = os.path.join(data_dir, "novafetch_native_host.cmd")
    script = main_script or os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "main.py")
    )
    with open(cmd_path, "w", encoding="utf-8") as f:
        f.write(f'@echo off\r\n"{sys.executable}" "{script}" --native-host %*\r\n')
    return cmd_path


def write_native_manifest(
    app_data_dir: Optional[str] = None,
    allowed_origins: Optional[List[str]] = None,
    main_script: Optional[str] = None,
) -> str:
    """Write UTF-8 com.novafetch.host.json into %APPDATA%\\NovaFetch\\."""
    data_dir = get_app_data_dir(app_data_dir)
    os.makedirs(data_dir, exist_ok=True)

    host_path = resolve_host_executable_path(app_data_dir=data_dir, main_script=main_script)
    origins = _normalize_origins(allowed_origins) if allowed_origins else load_allowed_origins(data_dir)
    if not origins:
        origins = [DEFAULT_EXTENSION_ORIGIN]

    manifest = {
        "name": HOST_NAME,
        "description": "NovaFetch Native Messaging Bridge",
        "path": host_path,
        "type": "stdio",
        "allowed_origins": origins,
    }

    manifest_path = get_manifest_path(data_dir)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return manifest_path


def register_windows_registry(manifest_path: str) -> Dict[str, bool]:
    """Register HKCU NativeMessagingHosts keys for Chrome and Microsoft Edge safely."""
    results = {"chrome": False, "edge": False}
    if sys.platform != "win32":
        return results

    try:
        import winreg
    except Exception as exc:
        log.warning("winreg unavailable; skipping registry registration: %s", exc)
        return results

    targets = [("chrome", CHROME_REG_PATH), ("edge", EDGE_REG_PATH)]
    for browser, key_path in targets:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.SetValueEx(key, "", 0, winreg.REG_SZ, manifest_path)
            results[browser] = True
        except Exception as exc:
            log.warning("Failed to register %s native host key (%s): %s", browser, key_path, exc)
    return results


def ensure_native_host_registered(
    extension_id: Optional[str] = None,
    app_data_dir: Optional[str] = None,
    main_script: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Generate/refresh com.novafetch.host.json in %APPDATA%\\NovaFetch\\ and
    register Chrome + Edge HKCU registry keys. Never raises on startup.
    """
    try:
        origins = (
            save_extension_id(extension_id, app_data_dir=app_data_dir)
            if extension_id
            else load_allowed_origins(app_data_dir=app_data_dir)
        )
        manifest_path = write_native_manifest(
            app_data_dir=app_data_dir,
            allowed_origins=origins,
            main_script=main_script,
        )
        reg_status = register_windows_registry(manifest_path)
        return {
            "ok": True,
            "manifest_path": manifest_path,
            "allowed_origins": origins,
            "registry": reg_status,
        }
    except Exception as exc:
        log.warning("Native messaging host auto-setup failed: %s", exc)
        return {"ok": False, "error": str(exc)}
