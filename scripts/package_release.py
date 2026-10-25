#!/usr/bin/env python3
"""
NovaFetch Release Packager
==========================
Automates creation of release artifacts for GitHub:
1. novafetch-extension-v1.0.0.zip (Chrome/Edge Extension ready for Web Store or Developer Mode)
2. NovaFetch-Desktop-v1.0.0.zip (Standalone Desktop App bundle with launcher)
3. SHA256SUMS.txt (Cryptographic integrity checksums)
"""

import os
import sys
import shutil
import zipfile
import hashlib
from pathlib import Path

# Configure utf-8 stdout for Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = REPO_ROOT / "dist"

def sha256_file(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()

def package_extension():
    ext_src = REPO_ROOT / "novafetch-extension"
    out_zip = DIST_DIR / f"NovaFetch-Extension-v{VERSION}.zip"
    print(f"📦 Packaging Chrome Extension -> {out_zip.name}...")

    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(ext_src):
            for file in files:
                full_path = Path(root) / file
                arc_name = full_path.relative_to(ext_src)
                z.write(full_path, arc_name)

    print(f"   ✓ Extension packaged: {out_zip.stat().st_size:,} bytes")
    return out_zip

def remove_tree(path: Path):
    import stat
    def on_exc(func, p, exc_info):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            pass
    if path.exists():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=on_exc)
        else:
            shutil.rmtree(path, onerror=on_exc)

def package_desktop():
    out_dir = DIST_DIR / f"NovaFetch-Desktop-v{VERSION}"
    out_zip = DIST_DIR / f"NovaFetch-Desktop-v{VERSION}.zip"
    print(f"📦 Packaging Desktop App -> {out_zip.name}...")

    remove_tree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Copy desktop source
    shutil.copytree(
        REPO_ROOT / "novafetch-desktop",
        out_dir / "novafetch-desktop",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )

    # 2. Copy host bridge
    shutil.copytree(
        REPO_ROOT / "novafetch-host",
        out_dir / "novafetch-host",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "host.log")
    )

    # 3. Copy metadata
    shutil.copy2(REPO_ROOT / "requirements.txt", out_dir / "requirements.txt")
    shutil.copy2(REPO_ROOT / "LICENSE", out_dir / "LICENSE")
    shutil.copy2(REPO_ROOT / "README.md", out_dir / "README.md")

    # 4. Create convenient launchers
    launcher_bat = out_dir / "NovaFetch.bat"
    launcher_bat.write_text(
        "@echo off\r\n"
        "title NovaFetch - Advanced Download Manager\r\n"
        "cd /d \"%~dp0\"\r\n"
        "python novafetch-desktop\\main.py\r\n"
        "if %ERRORLEVEL% NEQ 0 (\r\n"
        "    echo.\r\n"
        "    echo [!] NovaFetch exited with error. Make sure dependencies are installed:\r\n"
        "    echo     pip install -r requirements.txt\r\n"
        "    pause\r\n"
        ")\r\n",
        encoding="utf-8"
    )

    install_bridge_bat = out_dir / "Install_Browser_Bridge.bat"
    install_bridge_bat.write_text(
        "@echo off\r\n"
        "title NovaFetch - Browser Bridge Installer\r\n"
        "cd /d \"%~dp0novafetch-host\"\r\n"
        "python install.py\r\n"
        "pause\r\n",
        encoding="utf-8"
    )

    # 5. Create zip archive
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(out_dir):
            for file in files:
                full_path = Path(root) / file
                arc_name = full_path.relative_to(DIST_DIR)
                z.write(full_path, arc_name)

    print(f"   ✓ Desktop bundle packaged: {out_zip.stat().st_size:,} bytes")
    return out_zip

def package_standalone_exe():
    exe_dir = DIST_DIR / "NovaFetch"
    if not (exe_dir / "NovaFetch.exe").exists():
        return None

    out_zip = DIST_DIR / f"NovaFetch-v{VERSION}-Windows-x64.zip"
    print(f"📦 Packaging Standalone Windows Exe -> {out_zip.name}...")

    host_target = exe_dir / "novafetch-host"
    if not host_target.exists():
        shutil.copytree(
            REPO_ROOT / "novafetch-host",
            host_target,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "host.log")
        )

    install_bridge_bat = exe_dir / "Install_Browser_Bridge.bat"
    install_bridge_bat.write_text(
        "@echo off\r\n"
        "title NovaFetch - Browser Bridge Installer\r\n"
        "cd /d \"%~dp0novafetch-host\"\r\n"
        "python install.py\r\n"
        "pause\r\n",
        encoding="utf-8"
    )

    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, files in os.walk(exe_dir):
            for file in files:
                full_path = Path(root) / file
                arc_name = full_path.relative_to(DIST_DIR)
                z.write(full_path, arc_name)

    print(f"   ✓ Standalone Exe release packaged: {out_zip.stat().st_size:,} bytes")
    return out_zip

def main():
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    ext_zip = package_extension()
    app_zip = package_desktop()
    exe_zip = package_standalone_exe()

    # Generate Checksums
    checksums_file = DIST_DIR / "SHA256SUMS.txt"
    zips = [ext_zip, app_zip]
    if exe_zip:
        zips.append(exe_zip)

    lines = [f"{sha256_file(z)}  {z.name}" for z in zips]
    checksums_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"🔒 SHA256 Checksums written to {checksums_file.name}")
    print("\n✅ All release artifacts built successfully in dist/:\n" + "\n".join(f"   • {l}" for l in lines))

if __name__ == "__main__":
    main()
