# NovaFetch

[![License: MIT](https://img.shields.io/badge/License-MIT-black.svg)](LICENSE)
[![Version: 2.0.0](https://img.shields.io/badge/Release-v2.0.0-1f232b.svg)](dist/)
[![Stack: Tauri v2 + Rust](https://img.shields.io/badge/Desktop-Tauri%20v2%20%2B%20Rust-1f232b.svg)](novafetch-tauri/)
[![Extension: MV3](https://img.shields.io/badge/Extension-Manifest%20V3-1f232b.svg)](novafetch-extension/)

**NovaFetch** is a minimal, high-speed Windows download manager with a **Smoked Obsidian Liquid Glass** interface across both the native **Tauri v2 (Rust + WebView2)** desktop app and the **Chrome / Edge Manifest V3** extension.

---

## Showcase

![NovaFetch v2.0 Desktop App — Smoked Obsidian Liquid Glass](docs/screenshots/desktop-showcase.png)

![NovaFetch v2.0 Browser Extension — In-Page Stream Bar & Liquid Glass Popup](docs/screenshots/extension-showcase.png)

---

## Highlights (`v2.0.0`)

- **Tiny & Instant Native Desktop App:** `6.76 MB` `NovaFetch.exe` (+ `0.15 MB` `WebView2Loader.dll`), `~3.26 MB` release ZIP (down from `81.7 MB` in Python `v1.2.0`), and `~82 ms` Native Messaging cold-start with zero temp unpacking.
- **Unified Liquid Glass Design System:** Smoked obsidian frosted panels, cursor-tracked specular sheen, architectural hair-line grid, monochrome pearl-white pill actions, concentric **Orbital Radar** visualizer, and matching icon/logo across desktop, tray, exe, extension popup, and in-page floating bar.
- **Multi-Segment HTTP/HTTPS Engine:** Async `reqwest` (Windows SChannel TLS) with dynamic work-stealing (`> 512 KB` range splits), strict HTTP `206` validation, `ETag`/`Last-Modified` resume checks, HTML interstitial & `403`/`410` expired-link guards, transient retries, and token-bucket rate limiting.
- **Pure-Rust BitTorrent v1 & Magnet Engine:** Raw `info` slice SHA-1 hashing, hex & Base32 magnet parsing, HTTP/UDP (BEP 15) trackers, Mainline DHT (BEP 5) fallback, BEP 9/10 `ut_metadata` fetch, choke-safe piece requeueing, block-bounds validation, and resumable checkpoints.
- **Stream Extraction (`yt-dlp` + `ffmpeg`):** Auto-detects `yt-dlp` and `ffmpeg` sidecars (bundled, `%APPDATA%\NovaFetch\bin\`, Python Scripts, or `PATH`) with TLS verification enabled.
- **Authenticated Local Bridge:** `axum` loopback server (`127.0.0.1:7878`) requiring a per-user `X-NovaFetch-Token` (`%APPDATA%\NovaFetch\bridge.token`), no wildcard CORS, cookie redaction on `/jobs`, and `saveFolder` safety checks.
- **Browser Extension (`novafetch-extension/`):** Matching smoked-glass popup & draggable in-page floating bar, non-blocking 512-byte streaming HLS/DASH sniffer (`page_hook.js`), batch link grabber (`magnet:?` included), `>10 MB` auto-capture threshold toggle, `Alt`/`Del` bypass, and offline desktop guard.
- **Power Utilities:** Persisted SQLite queues & `HH:MM` schedules (compatible with v1.x `%APPDATA%\NovaFetch\novafetch.db`), native SHA-256/MD5 checksum verifier, clipboard monitor, drag-and-drop URL/magnet intake, system tray, and one-click `magnet:` protocol handler registration.

---

## Quick Start

1. Extract `dist/NovaFetch-v2.0.0-Windows-x64.zip` to a permanent folder (keep **`WebView2Loader.dll`** next to **`NovaFetch.exe`**).
2. Run **`NovaFetch.exe`** — automatically registers the Chrome/Edge Native Messaging host (`%APPDATA%\NovaFetch\com.novafetch.host.json`).
3. In `chrome://extensions/` or `edge://extensions/`, enable **Developer mode** → **Load unpacked** → select the extracted `novafetch-extension/` folder.
4. Copy the 32-character Extension ID and paste it inside **Settings → Browser extension pairing** in NovaFetch.

*(To auto-launch at Windows login, place a shortcut to `NovaFetch.exe` in `shell:startup`.)*

---

## Repository Structure

```text
NovaFetch/
├── VERSION                      # 2.0.0
├── assets/                      # Canonical Liquid Glass logo (SVG, ICO, PNG)
├── novafetch-tauri/             # Desktop app (Tauri v2 + Rust + React 19 + Tailwind v4)
│   ├── src/                     # Minimal Liquid Glass UI components
│   └── src-tauri/src/           # downloader, torrent, video, bridge, native_host, storage, manager
├── novafetch-extension/         # Chrome / Edge Manifest V3 extension (matching Liquid Glass theme)
│   ├── manifest.json            # v2.0.0
│   ├── page_hook.js             # MAIN-world streaming HLS/DASH sniffer
│   ├── background.js            # Stream sniffer, context menus & native host dispatcher
│   ├── content.js               # Floating Liquid Glass stream bar & link scanner
│   ├── popup.html / popup.js    # Smoked-glass popup & batch grabber
│   └── icons/                   # Unified Liquid Glass icons
├── scripts/
│   └── generate_logo.py         # Regenerates SVG/ICO/PNG across assets/, Tauri, and extension
└── LICENSE                      # MIT License
```

> The legacy Python v1.x desktop app (`novafetch-desktop/`, `novafetch-host/`, PyInstaller scripts) was retired in v2.0 and remains preserved in git history at tag **`v1.2.0`**.

---

## Building from Source

```powershell
# Regenerate unified logo assets (optional)
python scripts/generate_logo.py

# Build frontend
cd novafetch-tauri
npm install
npm run build

# Run Rust tests
$env:RUSTFLAGS = "-C link-self-contained=yes"
$env:CARGO_TARGET_DIR = "$env:USERPROFILE\.cargo-target\novafetch"
cd src-tauri
rustup run stable-x86_64-pc-windows-gnu cargo test --lib

# Build release NovaFetch.exe
cd ..
$env:PATH = "$env:USERPROFILE\.rustup\toolchains\stable-x86_64-pc-windows-gnu\bin;$env:PATH"
npx tauri build --no-bundle --ci
```

---

## License

[MIT License](LICENSE)
