"""
NovaFetch Windows App Installer & Uninstaller
=============================================
Installs NovaFetch as a per-user Windows application under:
  - Install folder: %LOCALAPPDATA%\\Programs\\NovaFetch
  - Start Menu:     %APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\NovaFetch
  - Desktop:        %USERPROFILE%\\Desktop\\NovaFetch.lnk (optional)
  - Apps & Features Registry: HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\NovaFetch

Works seamlessly in both frozen (`NovaFetch.exe`) mode and Python source mode
(using `pythonw.exe` + `novafetch.ico`, which launches cleanly without a console window).
"""

import os
import sys
import shutil
import subprocess
from typing import Dict, Any, Optional, Tuple

from . import __version__
from .native_host_setup import ensure_native_host_registered
from .utils import get_asset_path

APP_USER_MODEL_ID = "NovaFetch.DownloadManager.1"
UNINSTALL_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\NovaFetch"


def get_default_install_dir(install_dir: Optional[str] = None) -> str:
    if install_dir:
        return os.path.abspath(install_dir)
    local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    return os.path.join(local_app, "Programs", "NovaFetch")


def get_start_menu_dir(start_menu_root: Optional[str] = None) -> str:
    if start_menu_root:
        return os.path.abspath(start_menu_root)
    if sys.platform == "win32":
        try:
            ps = "[Environment]::GetFolderPath('Programs')"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                text=True,
                timeout=8,
                creationflags=flags,
            ).strip()
            if out:
                return os.path.abspath(out)
        except Exception:
            pass
    appdata = os.environ.get("APPDATA") or os.path.expanduser(r"~\AppData\Roaming")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs")


def get_desktop_shortcut_path(desktop_dir: Optional[str] = None) -> str:
    if desktop_dir:
        return os.path.join(desktop_dir, "NovaFetch.lnk")
    if sys.platform == "win32":
        try:
            ps = "[Environment]::GetFolderPath('Desktop')"
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                text=True,
                timeout=8,
                creationflags=flags,
            ).strip()
            if out:
                return os.path.join(os.path.abspath(out), "NovaFetch.lnk")
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Desktop", "NovaFetch.lnk")


def _notify_shell_refresh(paths: Tuple[str, ...]) -> None:
    """Notify Windows Explorer & Start Menu to refresh shortcut caches immediately."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        shell32 = ctypes.windll.shell32
        SHCNE_UPDATEDIR = 0x00001000
        SHCNE_ASSOCCHANGED = 0x08000000
        SHCNF_PATHW = 0x0005
        for p in paths:
            if p:
                shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, ctypes.c_wchar_p(p), None)
        shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, 0x0000, None, None)
    except Exception:
        pass


def _ps_quote(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _create_windows_shortcut(
    lnk_path: str,
    target_path: str,
    arguments: str = "",
    working_dir: str = "",
    icon_path: str = "",
    description: str = "NovaFetch Download Manager",
) -> bool:
    """Create a Windows .lnk shortcut using WScript.Shell COM (no third-party packages)."""
    if sys.platform != "win32":
        return False

    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    ps_script = "\n".join([
        "$ws = New-Object -ComObject WScript.Shell",
        f"$sc = $ws.CreateShortcut({_ps_quote(lnk_path)})",
        f"$sc.TargetPath = {_ps_quote(target_path)}",
        f"$sc.Arguments = {_ps_quote(arguments)}",
        f"$sc.WorkingDirectory = {_ps_quote(working_dir or os.path.dirname(target_path))}",
        f"$sc.Description = {_ps_quote(description)}",
        (f"$sc.IconLocation = {_ps_quote(icon_path + ',0')}" if icon_path else ""),
        "$sc.Save()",
    ])
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=flags,
        )
        return proc.returncode == 0 and os.path.exists(lnk_path)
    except Exception:
        return False


def resolve_launch_command(
    install_dir: str,
    main_script: Optional[str] = None,
) -> Tuple[str, str, str, str]:
    """
    Return `(target_path, arguments, working_dir, uninstall_cmd)` for shortcuts & registry.
    """
    if getattr(sys, "frozen", False):
        installed_exe = os.path.join(install_dir, "NovaFetch.exe")
        return (
            installed_exe,
            "",
            install_dir,
            f'"{installed_exe}" --uninstall',
        )

    main_py = os.path.abspath(
        main_script or os.path.join(os.path.dirname(__file__), "..", "main.py")
    )
    repo_root = os.path.abspath(os.path.join(os.path.dirname(main_py), ".."))
    py_exe = os.path.abspath(sys.executable)
    pyw_candidate = os.path.join(os.path.dirname(py_exe), "pythonw.exe")
    target_py = pyw_candidate if os.path.exists(pyw_candidate) else py_exe
    return (
        target_py,
        f'"{main_py}"',
        repo_root,
        f'"{py_exe}" "{main_py}" --uninstall',
    )


def register_uninstall_entry(
    install_dir: str,
    icon_path: str,
    uninstall_cmd: str,
    install_mode: str = "exe",
) -> bool:
    """Register NovaFetch in Windows Settings -> Apps -> Installed apps (HKCU)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_PATH, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "NovaFetch")
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, __version__)
            winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "NovaFetch")
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_dir)
            if icon_path:
                winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, icon_path)
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, uninstall_cmd)
            winreg.SetValueEx(key, "QuietUninstallString", 0, winreg.REG_SZ, uninstall_cmd)
            winreg.SetValueEx(key, "InstallMode", 0, winreg.REG_SZ, install_mode)
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        return True
    except Exception:
        return False


def unregister_uninstall_entry() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_PATH)
        return True
    except FileNotFoundError:
        return True
    except Exception:
        return False


def is_app_installed(start_menu_root: Optional[str] = None) -> bool:
    """Return True if NovaFetch is registered in HKCU Uninstall or Start Menu."""
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_PATH):
                return True
        except Exception:
            pass
    lnk = os.path.join(get_start_menu_dir(start_menu_root), "NovaFetch.lnk")
    return os.path.exists(lnk)


def install_app(
    install_dir: Optional[str] = None,
    start_menu_root: Optional[str] = None,
    desktop_dir: Optional[str] = None,
    create_desktop_shortcut: bool = True,
    main_script: Optional[str] = None,
) -> Dict[str, Any]:
    """Install NovaFetch per-user with Start Menu/Desktop shortcuts & Installed Apps entry."""
    dest_dir = get_default_install_dir(install_dir)
    os.makedirs(dest_dir, exist_ok=True)

    icon_src = get_asset_path("novafetch.ico")
    icon_dest = os.path.join(dest_dir, "novafetch.ico")
    if icon_src and os.path.exists(icon_src):
        if os.path.abspath(icon_src).lower() != os.path.abspath(icon_dest).lower():
            shutil.copy2(icon_src, icon_dest)
    elif not os.path.exists(icon_dest):
        icon_dest = ""

    mode = "exe" if getattr(sys, "frozen", False) else "source"
    if mode == "exe":
        src_exe = os.path.abspath(sys.executable)
        dest_exe = os.path.join(dest_dir, "NovaFetch.exe")
        if src_exe.lower() != dest_exe.lower() and os.path.exists(src_exe):
            shutil.copy2(src_exe, dest_exe)
        ext_src = os.path.join(os.path.dirname(src_exe), "novafetch-extension")
        ext_dest = os.path.join(dest_dir, "novafetch-extension")
        if os.path.isdir(ext_src) and os.path.abspath(ext_src).lower() != os.path.abspath(ext_dest).lower():
            shutil.copytree(ext_src, ext_dest, dirs_exist_ok=True)

    target_path, arguments, working_dir, uninstall_cmd = resolve_launch_command(
        dest_dir, main_script=main_script
    )

    sm_dir = get_start_menu_dir(start_menu_root)
    sm_shortcut = os.path.join(sm_dir, "NovaFetch.lnk")
    # Remove legacy subfolder if present from earlier version
    legacy_sm_subdir = os.path.join(sm_dir, "NovaFetch")
    if os.path.isdir(legacy_sm_subdir):
        shutil.rmtree(legacy_sm_subdir, ignore_errors=True)

    desk_shortcut = get_desktop_shortcut_path(desktop_dir)

    sm_ok = _create_windows_shortcut(
        sm_shortcut,
        target_path=target_path,
        arguments=arguments,
        working_dir=working_dir,
        icon_path=icon_dest,
        description=f"NovaFetch v{__version__} — Advanced Download Manager",
    )

    desk_ok = False
    if create_desktop_shortcut:
        desk_ok = _create_windows_shortcut(
            desk_shortcut,
            target_path=target_path,
            arguments=arguments,
            working_dir=working_dir,
            icon_path=icon_dest,
            description=f"NovaFetch v{__version__} — Advanced Download Manager",
        )

    reg_ok = register_uninstall_entry(dest_dir, icon_dest, uninstall_cmd, install_mode=mode)
    _notify_shell_refresh((sm_dir, os.path.dirname(desk_shortcut)))

    # Also ensure native messaging points to the right host binary/script
    try:
        ensure_native_host_registered()
    except Exception:
        pass

    return {
        "ok": True,
        "mode": mode,
        "install_dir": dest_dir,
        "start_menu_shortcut": sm_shortcut if sm_ok else None,
        "desktop_shortcut": desk_shortcut if desk_ok else None,
        "registry": reg_ok,
    }


def uninstall_app(
    install_dir: Optional[str] = None,
    start_menu_root: Optional[str] = None,
    desktop_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """Remove Start Menu/Desktop shortcuts, Apps registry key, and non-locked installed files."""
    dest_dir = get_default_install_dir(install_dir)
    sm_dir = get_start_menu_dir(start_menu_root)
    sm_shortcut = os.path.join(sm_dir, "NovaFetch.lnk")
    legacy_sm_subdir = os.path.join(sm_dir, "NovaFetch")
    desk_shortcut = get_desktop_shortcut_path(desktop_dir)

    if os.path.exists(sm_shortcut):
        try:
            os.remove(sm_shortcut)
        except OSError:
            pass
    if os.path.isdir(legacy_sm_subdir):
        shutil.rmtree(legacy_sm_subdir, ignore_errors=True)
    if os.path.exists(desk_shortcut):
        try:
            os.remove(desk_shortcut)
        except OSError:
            pass

    reg_ok = unregister_uninstall_entry()
    _notify_shell_refresh((sm_dir, os.path.dirname(desk_shortcut)))

    if os.path.isdir(dest_dir):
        try:
            shutil.rmtree(dest_dir, ignore_errors=True)
        except Exception:
            pass

    return {
        "ok": True,
        "install_dir": dest_dir,
        "registry_removed": reg_ok,
    }
