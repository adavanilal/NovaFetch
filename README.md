# ⚡ NovaFetch — Advanced Internet Download Manager

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-brightgreen.svg)](https://www.python.org/)
[![Chrome Extension: MV3](https://img.shields.io/badge/Chrome%20Extension-Manifest%20V3-orange.svg)](novafetch-extension/)
[![Platform: Windows 11 / 10](https://img.shields.io/badge/Platform-Windows%2011%20%2F%2010-0078D6.svg)](https://microsoft.com/windows)
[![Release: v1.2.0](https://img.shields.io/badge/Release-v1.2.0-purple.svg)](dist/)

**NovaFetch** is an independent, high-performance Internet Download Manager alternative designed for power users. It ships as a **single standalone `NovaFetch.exe`** (requiring no Python installation) paired with the `novafetch-extension/` Manifest V3 browser extension.

---

## 📸 Showcase

![NovaFetch Desktop Command Center](docs/screenshots/desktop-showcase.png)

![NovaFetch Chrome & Edge Extension Showcase](docs/screenshots/extension-showcase.png)

---

## ✨ What's New in v1.2.0

- **Pure-Python BitTorrent & Magnet Engine:** Added `.torrent` file and `magnet:?xt=urn:btih:` downloads with HTTP/UDP trackers, Mainline DHT fallback, BEP 9/10 `ut_metadata` fetching, SHA-1 piece verification, raw `info` hash slicing, choke-safe piece requeueing, block-bounds validation, and resumable piece checkpoints (`novafetch-desktop/engine/torrent_downloader.py`).
- **IDM-Style Background Confirmation Popup:** Browser-captured downloads now begin immediately in the background while showing a live confirmation modal (`confirm_dialog.py`) with inline filename/folder editing, `▾ Details`, `⏸ Start Later`, and `✕ Cancel`.
- **Page-World Stream Sniffer (`page_hook.js`):** Detects disguised HLS/DASH playlists via non-blocking 512-byte streaming peeks (`fetch`/`XHR`) with strict content-type/prefix guards so SSE, JSON, HTML, and binary streams are never buffered.
- **Security Hardening:** Authenticated the local HTTP bridge (`127.0.0.1:7878`) with a per-user `X-NovaFetch-Token` secret (`%APPDATA%\NovaFetch\bridge.token`), removed wildcard CORS, stripped `cookies` from `GET /jobs`, blocked unsafe `saveFolder` targets (e.g. Startup/System32), and re-enabled TLS verification in `yt-dlp`.
- **Reliability & Packaging Fixes:** Protected completed tasks from accidental `pause()`/`cancel()` overwrites, added single-stream ETag resume validation and transient segment retries, fixed extension dedup keys and audio/MKV filenames, added offline auto-capture safety checks, moved remote `.torrent` previews off the UI thread, removed hardcoded site strings, added `.gitattributes`, disabled UPX in PyInstaller (`upx=False`), and shipped per-user Windows installation (`Install_NovaFetch.bat` / Start Menu / Apps & Features).

## ✨ What's New in v1.1.1

- **Dark Cinematic + Colourful Bento Redesign:** Updated the desktop manager, Add Download dialog, extension popup, and floating stream bar to deep charcoal-obsidian surfaces (`#111317` / `#16181E` / `#1A1D24`) with a Command Center hero banner, 4 clickable pastel bento stat cards (Live Speed, Active, Completed, Total Tasks), and colourful category/status badges.
- **Download Integrity & HTML/200 Corruption Guards:** Rejects unexpected HTML interstitial pages (`text/html`) on binary/archive downloads, preserves `.part` checkpoints if a mid-download `200` HTML response arrives, and cleans orphan `.part`/temp files when deleting tasks.
- **Unified Brand Logo Assets:** Bundled NovaFetch logo assets across the desktop window/tray/exe (`novafetch-desktop/assets/`) and Chrome/Edge extension icons (`16px`, `48px`, `128px`).
- **Video-Only Draggable Floating Bar & Safe Messaging:** Extension floating toolbar now appears only when a real video/stream is present, supports dragging anywhere across the viewport, and handles extension reloads cleanly via `safeSendMessage`.

## ✨ What's New in v1.1.0

- **Single-Executable Dual-Mode `NovaFetch.exe`:** One PyInstaller `--onefile` executable acts as both the Desktop GUI + `127.0.0.1:7878` listener and the Chrome/Edge Native Messaging host (`--native-host` / `chrome-extension://...`), with FFmpeg (`imageio_ffmpeg`) bundled inside.
- **Zero-Config Native Host Registration:** Launching `NovaFetch.exe` automatically writes `%APPDATA%\NovaFetch\com.novafetch.host.json` (UTF-8) and registers `HKCU` Native Messaging keys for both **Google Chrome** and **Microsoft Edge**.
- **Dynamic Work-Stealing Segmentation:** Faster workers automatically split remaining byte ranges (`> 512 KB`) from slower connections mid-download, plus strict HTTP `206` verification, `ETag`/`Last-Modified` validation, and duplicate filename protection (`file (1).ext`).
- **IDM Segment Map & Checksum Verifier:** Expandable `▾ Details` drawer per download card showing live multi-segment bars, `Byte-Range Resumable` status, and built-in **SHA-256 / MD5** verification.
- **Global & Per-Task Speed Limiters:** Live token-bucket throttling (`Unlimited`, `512 KB/s`, `1 MB/s`, `5 MB/s`, or custom KB/s).
- **Multi-Queue Scheduler & Post-Queue Actions:** Configure `Main Queue` and `Synchronization / Night Queue` with concurrency limits (1–5), `HH:MM` start/stop schedules, and `Exit NovaFetch` / `Sleep PC` completion actions.
- **403 / 410 Expired Link Auto-Recovery:** Preserves `.part` progress when CDN tokens expire and adds one-click **Refresh Link** (`POST /refresh-url`) from the desktop UI or extension popup.
- **System Tray, Clipboard Monitor & `Ctrl+F` Search:** Minimize to tray (`pystray`) with live speed tooltip while keeping `127.0.0.1:7878` running, optional clipboard URL detection, and instant search.
- **Extension v1.1.0 Upgrades:** Fixed `webRequest` media sniffer & duplicate context menus, eliminated `innerHTML` XSS sinks, added **Page Links 🔗 Batch Link Grabber** (`POST /enqueue-batch`), cookie + referer forwarding, `> 10 MB` auto-capture toggle, and `Alt`/`Del` bypass key.

---

## 📦 Release Structure (`NovaFetch-v1.2.0-Windows-x64.zip`)

The release archive contains only two items at the root—no Python installation or setup scripts required:

```text
NovaFetch-v1.2.0-Windows-x64.zip
├── NovaFetch.exe           ← Dual-mode Desktop App + Native Messaging Host (FFmpeg bundled)
└── novafetch-extension/    ← Chrome / Edge Manifest V3 extension folder
```

### Quick Start (End Users — No Python Required)
1. **Extract** `NovaFetch-v1.2.0-Windows-x64.zip` to a permanent folder (e.g., `C:\Tools\NovaFetch\`).
2. **Run `NovaFetch.exe`**:
   - Opens the Desktop Download Manager and starts the authenticated local bridge at `127.0.0.1:7878`.
   - Automatically writes `%APPDATA%\NovaFetch\com.novafetch.host.json` pointing to `NovaFetch.exe` and registers both Chrome and Edge under `HKCU\Software\...\NativeMessagingHosts\com.novafetch.host`.
3. **Load the Browser Extension**:
   - Open `chrome://extensions/` or `edge://extensions/`, enable **Developer mode**, click **Load unpacked**, and select the extracted `novafetch-extension/` folder.
4. **Pair Your Extension ID** (first-time unpacked setup):
   - Copy the 32-character Extension ID shown on `chrome://extensions/` / `edge://extensions/`.
   - Click **`● Bridge 127.0.0.1:7878  [Set ID]`** in the NovaFetch top bar (or run `NovaFetch.exe --register-extension <YOUR_EXTENSION_ID>`) and paste your ID.

> **How Browser Launch Works Without `"args"`:** Chrome and Edge ignore `"args"` in `com.novafetch.host.json` and execute `"path"` directly with `chrome-extension://<id>/` as `argv[1]`. `NovaFetch.exe` detects either `--native-host` or any `chrome-extension://` argument and immediately runs in headless stdio Native Messaging mode without opening a GUI window. (When running from Python source, `native_host_setup.py` automatically generates `%APPDATA%\NovaFetch\novafetch_native_host.cmd` with `--native-host`.)

---

## 🏗️ Repository Architecture

```text
NovaFetch/
├── VERSION                      ← Single version source of truth (1.2.0)
├── Install_NovaFetch.bat        ← Source-mode Windows installer (Start Menu / Desktop / Apps)
├── NovaFetch.spec               ← PyInstaller --onefile --windowed build spec (UPX disabled)
├── novafetch-desktop/           ← Windows Desktop Application & Download Engine
│   ├── main.py                  ← Dual-mode entry point (GUI + --native-host stdio mode)
│   ├── engine/
│   │   ├── __init__.py          ← Reads VERSION dynamically
│   │   ├── app_installer.py     ← Per-user Windows installer & uninstaller
│   │   ├── native_host.py       ← GUI-free 4-byte LE stdio Native Messaging forwarder
│   │   ├── native_host_setup.py ← %APPDATA% manifest writer & Chrome/Edge HKCU registrar
│   │   ├── manager.py           ← Multi-queue scheduler, speed limits, expired-URL recovery
│   │   ├── segmented_downloader.py ← Dynamic work-stealing HTTP/HTTPS engine
│   │   ├── torrent_downloader.py ← Pure-Python BitTorrent v1 & magnet engine
│   │   ├── video_downloader.py  ← yt-dlp & FFmpeg media stream extractor
│   │   ├── listener.py          ← Token-authenticated 127.0.0.1:7878 HTTP bridge
│   │   ├── storage.py           ← WAL-mode SQLite persistence (%APPDATA%\NovaFetch\novafetch.db)
│   │   └── utils.py             ← RateLimiter, hashing, token auth, unique paths, sanitization
│   └── ui/
│       ├── __init__.py
│       ├── app.py               ← Main window, segment drawer, checksum verifier, tray & scheduler
│       ├── add_dialog.py        ← URL/magnet/.torrent inspector, quality picker & queue modal
│       └── confirm_dialog.py    ← Live background download confirmation popup
│
├── novafetch-extension/         ← Chrome/Edge Browser Extension (Manifest V3)
│   ├── manifest.json            ← Extension configuration (v1.2.0)
│   ├── page_hook.js             ← MAIN-world non-blocking HLS/DASH stream sniffer
│   ├── background.js            ← Stream sniffer, context menus, batch & refresh dispatcher
│   ├── content.js               ← In-page floating toolbar, iframe/fullscreen support & link scanner
│   ├── popup.html / popup.js    ← Stream filter tabs, Page Links batch grabber & >10 MB toggle
│   └── icons/                   ← Brand icons (16px, 48px, 128px)
│
├── novafetch-host/              ← Legacy standalone host reference & wire-format test suite
├── scripts/
│   └── package_release.py       ← Builds single-file NovaFetch.exe & release ZIP + SHA256SUMS.txt
├── tests/
│   ├── test_desktop_engine.py   ← Engine, work-stealing, CSRF, streaming & bridge tests
│   ├── test_native_and_packaging.py ← Native framing, --native-host, setup & release ZIP tests
│   └── test_torrent_engine.py   ← Bencode, raw info hash, tracker, BEP 9 & choke requeue tests
├── requirements.txt             ← Python dependencies (for development / building)
├── run_desktop.bat              ← Dev 1-click launcher from source
└── LICENSE                      ← MIT License
```

---

## 🛠️ Building from Source

```powershell
# 1. Install dependencies (including pyinstaller)
pip install -r requirements.txt pyinstaller

# 2. Run from source
python novafetch-desktop/main.py

# 3. Build single-file NovaFetch.exe + clean release ZIP + SHA256SUMS.txt
python scripts/package_release.py
```

---

## 🧪 Running Automated Tests

```powershell
# Desktop Engine, Work-Stealing, Migration & Bridge API Tests
python tests/test_desktop_engine.py -v

# Dual-Mode Native Host, Manifest Setup & Release ZIP Packaging Tests
python tests/test_native_and_packaging.py -v

# Pure-Python BitTorrent & Magnet Engine Tests
python tests/test_torrent_engine.py -v

# Legacy Host Wire-Format Tests
python novafetch-host/test_host.py

# Extension JavaScript Syntax Verification
node --check novafetch-extension/page_hook.js
node --check novafetch-extension/background.js
node --check novafetch-extension/content.js
node --check novafetch-extension/popup.js
```

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
