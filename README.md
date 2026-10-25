# ⚡ NovaFetch — Advanced Internet Download Manager

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python: 3.10+](https://img.shields.io/badge/Python-3.10%2B-brightgreen.svg)](https://www.python.org/)
[![Chrome Extension: MV3](https://img.shields.io/badge/Chrome%20Extension-Manifest%20V3-orange.svg)](novafetch-extension/)
[![Platform: Windows 11 / 10](https://img.shields.io/badge/Platform-Windows%2011%20%2F%2010-0078D6.svg)](https://microsoft.com/windows)
[![Release: v1.0.0](https://img.shields.io/badge/Release-v1.0.0-purple.svg)](dist/)

**NovaFetch** is an independent, high-performance Internet Download Manager alternative designed for power users. It combines a multi-connection segmented HTTP acceleration engine with an in-depth video stream extractor, full browser integration via Chrome Native Messaging, and a modern Windows 11 dark-mode user interface.

---

## 🌟 Key Features

### 🚀 High-Speed Segmented HTTP/HTTPS Engine
- **1 to 16 Parallel Connections:** Accelerates downloads by dividing files into concurrent byte-range chunks.
- **Dynamic Sparse File Assembly:** Direct seek-and-write assembly ensures instant file allocation without post-download stitching delays.
- **Resilient Pause & Resume:** Checkpoint state stored in real-time, allowing interrupted downloads to resume from the exact byte offset.

### 🎬 Universal Video & Stream Sniffer
- **YouTube, HLS & DASH Extractor:** Full support for YouTube, Vimeo, BunnyCDN, LMS portals (e.g. 100xDevs, Coursera), Twitch, and direct `.m3u8` / `.mpd` playlists.
- **Multiple Download Types:**
  - 📺 **Video Qualities:** 2160p (4K), 1440p (2K), 1080p (Full HD), 720p, 480p, 360p, 240p
  - 🎵 **Audio Extraction:** High-quality 128/160kbps M4A / MP3 extraction
  - 💬 **Subtitles:** VTT, SRT, and TTML closed captions
  - 📦 **Direct Links:** Archives (`.zip`, `.rar`, `.7z`), executables, documents (`.pdf`), and media files
- **Automatic Fallback:** Seamlessly shifts between the video extractor and multi-part HTTP downloader depending on server capabilities.

### 🧹 Pristine Downloads Folder (Zero Clutter)
- **Hidden Staging Directory:** All intermediate chunks, `.part`, `.ytdl`, and unmerged audio/video tracks are isolated inside `%TEMP%\NovaFetch_temp`.
- **Atomic Move on Completion:** The user's `Downloads` folder only ever receives the final, cleanly merged file.

### 🌐 Chrome / Edge Extension (Manifest V3)
- **Floating Video Action Bar:** Automatically floats over active HTML5 video players (YouTube, Vimeo, LMS portals) displaying a live stream count.
- **In-Page Stream Picker:** Interactive dropdown menu to pick your desired resolution or audio stream with one click.
- **Categorized Popup:** Tabbed browser popup (`All`, `Video 🎬`, `Audio 🎵`, `Subtitles 💬`) for quick filtering.
- **Right-Click Context Menus:**
  - *Download link with NovaFetch*
  - *Download video/audio with NovaFetch*
  - *Download image with NovaFetch*

### 🖥️ Windows 11 Dark-Mode GUI
- **CustomTkinter UI:** Sleek modern interface with category sidebars, real-time download speeds, interactive progress bars, and ETA calculations.
- **One-Click File Launch:**
  - **Open:** Instant playback with default Windows media players (properly handles paths with spaces and symbols).
  - **Folder (Reveal in Explorer):** Highlights the file directly inside Windows File Explorer.
  - **Copy URL:** Instant clipboard copy with feedback.
- **Persistent SQLite Storage:** Task history, statuses, and metadata saved across application restarts.

---

## 🏗️ Repository Architecture

```
NovaFetch/
├── novafetch-desktop/           ← Windows Desktop Application & Download Engine
│   ├── main.py                  ← Desktop GUI launcher & app bootstrap
│   ├── engine/
│   │   ├── manager.py           ← Task scheduling, concurrency limiter, speed/ETA calculations
│   │   ├── segmented_downloader.py ← Multi-threaded byte-range HTTP/HTTPS engine
│   │   ├── video_downloader.py  ← yt-dlp & FFmpeg media stream extractor
│   │   ├── listener.py          ← Embedded 127.0.0.1:7878 HTTP bridge for extension
│   │   ├── storage.py           ← SQLite database persistence (%APPDATA%\NovaFetch\novafetch.db)
│   │   └── utils.py             ← MIME types, format detection, path sanitization
│   └── ui/
│       ├── app.py               ← Main CustomTkinter window & download card widgets
│       └── add_dialog.py        ← URL inspection & manual download modal
│
├── novafetch-extension/         ← Chrome/Edge Browser Extension (Manifest V3)
│   ├── manifest.json            ← Extension configuration & host permissions
│   ├── background.js            ← Background service worker, stream sniffer & context menus
│   ├── content.js               ← In-page video detection & floating IDM-style toolbar
│   ├── popup.html / popup.js    ← Filterable stream popup & manual enqueue UI
│   └── icons/                   ← Brand icons (16px, 48px, 128px)
│
├── novafetch-host/              ← Chrome Native Messaging Bridge (Python)
│   ├── host.py                  ← Reads 4-byte LE length-prefixed stdio, forwards to desktop
│   ├── install.py               ← Auto-registers HKCU registry keys for Chrome & Edge
│   └── test_host.py             ← Protocol validation test suite
│
├── scripts/
│   └── package_release.py       ← Release packager (Desktop ZIP + Extension ZIP + SHA256)
├── tests/
│   └── test_desktop_engine.py   ← Automated engine integration tests
├── requirements.txt             ← Python dependencies
├── run_desktop.bat              ← 1-click launcher for Windows
└── LICENSE                      ← MIT License
```

---

## ⚡ Quick Start & Installation

### 1. Requirements
- **OS:** Windows 10 or 11 (64-bit)
- **Python:** 3.10 or higher
- **FFmpeg:** Optional but recommended for video remuxing (auto-detected if in `PATH` or via `imageio-ffmpeg`)

### 2. Install Dependencies
```powershell
pip install -r requirements.txt
```

### 3. Launch NovaFetch Desktop
Double-click `run_desktop.bat` or run:
```powershell
python novafetch-desktop/main.py
```
*The status indicator at the top will illuminate: `● Extension Bridge: 127.0.0.1:7878`.*

### 4. Install the Chrome / Edge Extension
1. Open your browser and navigate to `chrome://extensions/` (or `edge://extensions/`).
2. Toggle **Developer mode** in the top-right corner.
3. Click **Load unpacked** and select the `novafetch-extension/` directory.
4. Copy the newly generated **Extension ID** (e.g. `domjcojclakifehfaeloecpdiedpgnpn`).

### 5. Register the Native Messaging Host
In PowerShell, run:
```powershell
cd novafetch-host
python install.py --extension-id <YOUR_EXTENSION_ID>
```
*This registers the `com.novafetch.host` key into `HKCU\Software\Google\Chrome\NativeMessagingHosts` and Edge registry.*

---

## 📦 Building Releases for GitHub

NovaFetch comes with an automated release packager that generates distribution-ready archives and cryptographic hashes:

```powershell
python scripts/package_release.py
```

This generates artifacts in `dist/`:
- `NovaFetch-Desktop-v1.0.0.zip`: Standalone desktop application with `NovaFetch.bat` launcher.
- `NovaFetch-Extension-v1.0.0.zip`: Production Chrome Extension ZIP ready for GitHub Releases or Chrome Web Store.
- `SHA256SUMS.txt`: Cryptographic checksums for release integrity.

---

## 🧪 Running Automated Tests

Run the full integration test suites to verify storage, multi-connection downloads, and bridge communication:

```powershell
# Desktop Engine & Storage Tests
python tests/test_desktop_engine.py

# Chrome Native Messaging Wire-Format Tests
python novafetch-host/test_host.py
```

---

## 📄 License

This project is licensed under the [MIT License](LICENSE).
