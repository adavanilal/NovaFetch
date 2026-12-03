#!/usr/bin/env python3
"""
NovaFetch Single-Executable Release Packager
============================================
Builds standalone single-file `NovaFetch.exe` via PyInstaller (`NovaFetch.spec`)
and packages `dist/NovaFetch-v<VERSION>-Windows-x64.zip` containing ONLY:
  - `NovaFetch.exe`
  - `novafetch-extension/`
alongside `dist/SHA256SUMS.txt`.
"""

import os
import sys
import stat
import shutil
import tempfile
import zipfile
import hashlib
import argparse
import subprocess
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = REPO_ROOT / "dist"
VERSION = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
PYI_STAGE = Path(tempfile.gettempdir()) / "NovaFetch_pyinstaller"

EXCLUDED_EXT_DIRS = {".git", "__pycache__", "tests", "node_modules"}
EXCLUDED_EXT_FILES = {".DS_Store", "Thumbs.db"}
EXCLUDED_EXT_SUFFIXES = {".pyc", ".pyo", ".pem", ".crx"}


def sha256_file(filepath: Path) -> str:
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def remove_tree(path: Path) -> None:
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


def write_version_info_file(dest: Path) -> Path:
    parts = [int(x) for x in (VERSION.split(".") + ["0", "0", "0", "0"])[:4] if x.isdigit()]
    while len(parts) < 4:
        parts.append(0)
    vtuple = tuple(parts)
    vstr = ".".join(str(x) for x in vtuple)
    content = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={vtuple},
    prodvers={vtuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo([
      StringTable(
        '040904B0',
        [
          StringStruct('CompanyName', 'NovaFetch'),
          StringStruct('FileDescription', 'NovaFetch Download Manager'),
          StringStruct('FileVersion', '{vstr}'),
          StringStruct('InternalName', 'NovaFetch'),
          StringStruct('LegalCopyright', 'MIT License - NovaFetch'),
          StringStruct('OriginalFilename', 'NovaFetch.exe'),
          StringStruct('ProductName', 'NovaFetch'),
          StringStruct('ProductVersion', '{VERSION}'),
        ]
      )
    ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""
    dest.write_text(content, encoding="utf-8")
    return dest


def build_single_exe() -> Path:
    spec_path = REPO_ROOT / "NovaFetch.spec"
    if not spec_path.exists():
        raise FileNotFoundError(f"Spec file not found: {spec_path}")

    work_dir = PYI_STAGE / "build"
    dist_dir = PYI_STAGE / "dist"
    remove_tree(work_dir)
    remove_tree(dist_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    ver_file = write_version_info_file(PYI_STAGE / "version_info.txt")
    env = os.environ.copy()
    env["NOVAFETCH_VERSION_FILE"] = str(ver_file)

    print("🔨 Building single-file NovaFetch.exe via PyInstaller...")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--workpath",
            str(work_dir),
            "--distpath",
            str(dist_dir),
            str(spec_path),
        ],
        cwd=str(REPO_ROOT),
        env=env,
        check=True,
    )

    exe_path = dist_dir / "NovaFetch.exe"
    if not exe_path.is_file():
        raise FileNotFoundError(f"Expected single-file executable not found at {exe_path}")
    print(f"   ✓ Built NovaFetch.exe: {exe_path.stat().st_size:,} bytes")
    return exe_path


def package_release_zip(
    exe_path: Path,
    out_zip: Path | None = None,
    extension_dir: Path | None = None,
) -> Path:
    """
    Create release ZIP containing ONLY:
      - NovaFetch.exe
      - novafetch-extension/
    """
    ext_src = extension_dir or (REPO_ROOT / "novafetch-extension")
    if not exe_path.is_file():
        raise FileNotFoundError(f"Executable missing: {exe_path}")
    if not ext_src.is_dir():
        raise FileNotFoundError(f"Extension directory missing: {ext_src}")

    target_zip = out_zip or (DIST_DIR / f"NovaFetch-v{VERSION}-Windows-x64.zip")
    target_zip.parent.mkdir(parents=True, exist_ok=True)

    print(f"📦 Packaging Release Archive -> {target_zip.name}...")
    with zipfile.ZipFile(target_zip, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(exe_path, "NovaFetch.exe")

        for root, dirs, files in os.walk(ext_src):
            dirs[:] = [d for d in dirs if d not in EXCLUDED_EXT_DIRS]
            for fname in files:
                if fname in EXCLUDED_EXT_FILES or fname.startswith("test_"):
                    continue
                full_path = Path(root) / fname
                if full_path.suffix.lower() in EXCLUDED_EXT_SUFFIXES:
                    continue
                if not full_path.is_file():
                    continue
                rel = full_path.relative_to(ext_src)
                arc_name = Path("novafetch-extension") / rel
                z.write(full_path, arc_name.as_posix())

    print(f"   ✓ Release archive packaged: {target_zip.stat().st_size:,} bytes")
    return target_zip


def write_checksums(archives: list[Path], out_dir: Path | None = None) -> Path:
    dest_dir = out_dir or DIST_DIR
    checksums_file = dest_dir / "SHA256SUMS.txt"
    lines = [f"{sha256_file(z)}  {z.name}" for z in archives]
    checksums_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"🔒 SHA256 Checksums written to {checksums_file.name}")
    return checksums_file


def clean_dist_dir() -> None:
    if DIST_DIR.exists():
        for entry in DIST_DIR.iterdir():
            if entry.is_dir():
                remove_tree(entry)
            else:
                try:
                    entry.unlink()
                except Exception:
                    pass
    DIST_DIR.mkdir(parents=True, exist_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=f"NovaFetch v{VERSION} Single-Exe Release Packager")
    parser.add_argument(
        "--skip-build",
        action="store_true",
        help="Reuse already-built NovaFetch.exe from staging without invoking PyInstaller",
    )
    args = parser.parse_args()

    clean_dist_dir()
    staged_exe = PYI_STAGE / "dist" / "NovaFetch.exe"
    exe_path = staged_exe if (args.skip_build and staged_exe.is_file()) else build_single_exe()

    release_zip = package_release_zip(exe_path)
    write_checksums([release_zip])

    # Clean up temporary repo-local build/ dir if any
    remove_tree(REPO_ROOT / "build")

    print(
        f"\n✅ NovaFetch v{VERSION} release ready in dist/:\n"
        f"   • {release_zip.name} ({release_zip.stat().st_size:,} bytes)\n"
        f"   • SHA256SUMS.txt"
    )


if __name__ == "__main__":
    main()
