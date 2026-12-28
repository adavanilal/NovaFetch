# NovaFetch v2.0 (Tauri v2 + Rust + WebView2)

Minimalistic, native Windows rewrite of the NovaFetch desktop app.

- **Binary:** `6.74 MB` (`NovaFetch.exe`) + `0.15 MB` (`WebView2Loader.dll`)
- **Release ZIP:** `3.23 MB` (`dist/NovaFetch-v2.0.0-Windows-x64.zip`, vs `81.7 MB` for Python v1.2.0)
- **Native Host Startup:** `~82 ms` (zero temp unpacking; synchronous `--native-host` / `chrome-extension://` mode)
- **Extension Compatibility:** Reuses `../novafetch-extension/` directly with `X-NovaFetch-Token` auth (`%APPDATA%\NovaFetch\bridge.token`)
- **Data Compatibility:** Reuses `%APPDATA%\NovaFetch\novafetch.db` (WAL SQLite) with automatic v1.x schema migration + persisted queue schedules and settings

## Architecture

- `src/` — Minimal React 19 + TypeScript + Tailwind v4 UI (`Dark` / `Light` themes, `tabular-nums`, slide-over Inspector drawer with live segment bar, checksum verifier, expired-link recovery, New Download modal with drag-and-drop, Queues modal, Settings modal, incoming background-download toast).
- `src-tauri/src/` — Async Rust backend:
  - `downloader.rs` — Multi-connection `reqwest` (Windows SChannel TLS) segmented engine with dynamic work-stealing, ETag/Last-Modified resume validation, HTML/200/403 guards, retries, and token-bucket rate limiters.
  - `torrent.rs` — Pure-Rust BitTorrent v1 engine (bencode with raw `info` hash slicing, hex/base32 magnets, HTTP/UDP BEP 15 trackers, BEP 5 DHT fallback, BEP 9/10 `ut_metadata`, choke-safe piece requeue, block validation, SHA-1 piece verification, resumable checkpoints).
  - `video.rs` — `yt-dlp` + `ffmpeg` sidecar discovery & streaming progress parser (TLS verification enabled).
  - `bridge.rs` — `axum` local bridge on `127.0.0.1:7878` (public `/ping`, token-authenticated everything else, cookie redaction on `/jobs`, no wildcard CORS, `saveFolder` guard).
  - `native_host.rs` — Zero-GUI 4-byte LE stdio Native Messaging bridge + Chrome/Edge HKCU registrar + `magnet:` protocol handler registrar.
  - `storage.rs` — Bundled `rusqlite` WAL database (shared schema with v1.x + `queues` and `settings` tables).
  - `manager.rs` — Central scheduler, persisted queues, live snapshot push (`250 ms` IPC events), and tray/completion actions.

## Development & Build

```powershell
# Frontend type-check & build
cd novafetch-tauri
npm install
npm run build

# Rust tests (use a space-free CARGO_TARGET_DIR on Windows GNU due to windres)
$env:RUSTFLAGS = "-C link-self-contained=yes"
$env:CARGO_TARGET_DIR = "$env:USERPROFILE\.cargo-target\novafetch"
cd src-tauri
rustup run stable-x86_64-pc-windows-gnu cargo test --lib

# Production build (without installer download)
cd ..
$env:PATH = "$env:USERPROFILE\.rustup\toolchains\stable-x86_64-pc-windows-gnu\bin;$env:PATH"
npx tauri build --no-bundle --ci
```
