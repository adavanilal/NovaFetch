"""
NovaFetch Add Download Dialog
==============================
Modal for inspecting URLs, selecting video quality/format, customizing
filename, destination folder, queue, and parallel connection count.
"""

import os
import threading
from tkinter import filedialog
import customtkinter as ctk
from typing import Optional, Callable, Dict, Any, List

try:
    from engine.utils import (
        is_video_url,
        is_torrent_url,
        is_valid_download_source,
        format_bytes,
        get_default_downloads_folder,
        sanitize_filename,
        get_asset_path,
    )
    from engine.video_downloader import probe_video_info
    from engine.torrent_downloader import inspect_torrent_source
except ImportError:
    from ..engine.utils import (
        is_video_url,
        is_torrent_url,
        is_valid_download_source,
        format_bytes,
        get_default_downloads_folder,
        sanitize_filename,
        get_asset_path,
    )
    from ..engine.video_downloader import probe_video_info
    from ..engine.torrent_downloader import inspect_torrent_source


class AddDownloadDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent,
        on_add: Callable[[Dict[str, Any]], None],
        initial_url: str = "",
        queue_names: Optional[List[str]] = None,
    ):
        super().__init__(parent)
        self.on_add = on_add
        self.queue_names = queue_names or ["Main Queue", "Synchronization / Night Queue"]
        self._closed = False

        self.title("Add Download — NovaFetch")
        self.geometry("650x570")
        self.resizable(False, False)

        self.attributes("-topmost", True)
        self.after(100, lambda: not self._closed and self.attributes("-topmost", False))
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        ico = get_asset_path("novafetch.ico")
        if ico:
            try:
                self.iconbitmap(ico)
            except Exception:
                pass
            self.after(220, lambda: not self._closed and self.iconbitmap(ico))

        self.save_folder = get_default_downloads_folder()
        self.video_info: Optional[Dict[str, Any]] = None
        self._format_map: Dict[str, str] = {"Best Available (Auto)": ""}

        self._build_ui(initial_url)

    def _on_close(self) -> None:
        self._closed = True
        self.destroy()

    def _build_ui(self, initial_url: str) -> None:
        bg_canvas = "#111317"
        bg_bar = "#16181E"
        bg_card = "#1A1D24"
        bg_input = "#1E222B"
        border = "#2A2E3A"
        btn_subtle = "#242936"
        btn_hover = "#31384A"

        self.configure(fg_color=bg_canvas)

        header = ctk.CTkFrame(self, fg_color=bg_bar, corner_radius=0, height=62)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        ctk.CTkLabel(
            header,
            text=" STREAM + MULTI-SEG ",
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color="#2A1F42",
            text_color="#C4B5FD",
            corner_radius=6,
        ).pack(side="right", padx=20, pady=18)

        ctk.CTkLabel(
            header,
            text="+ Add New Download",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color="#F8FAFC",
        ).pack(side="left", padx=(20, 10), pady=15)

        ctk.CTkLabel(
            header,
            text="HTTP/HTTPS, Stream Extractor & BitTorrent",
            font=ctk.CTkFont(family="Segoe UI", size=11),
            text_color="#8E96A8",
        ).pack(side="left", pady=15)

        ctk.CTkFrame(self, fg_color=border, height=1, corner_radius=0).pack(fill="x", side="top")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=16)

        # 1. URL / Magnet / .torrent Entry
        ctk.CTkLabel(body, text="Download URL, Magnet Link, or .torrent File:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#E2E8F0").pack(anchor="w", pady=(0, 4))

        url_row = ctk.CTkFrame(body, fg_color="transparent")
        url_row.pack(fill="x", pady=(0, 10))

        self.url_entry = ctk.CTkEntry(
            url_row,
            placeholder_text="Paste http(s)://, magnet:?xt=..., or pick a .torrent file",
            height=36,
            corner_radius=8,
            fg_color=bg_input,
            border_color=border,
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=12),
        )
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        if not initial_url:
            try:
                clip = self.clipboard_get().strip()
                if is_valid_download_source(clip):
                    initial_url = clip
            except Exception:
                pass

        if initial_url:
            self.url_entry.insert(0, initial_url)

        self.probe_btn = ctk.CTkButton(
            url_row,
            text="Inspect",
            width=78,
            height=36,
            corner_radius=8,
            fg_color="#6366F1",
            hover_color="#4F46E5",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_probe_click,
        )
        self.probe_btn.pack(side="right")

        ctk.CTkButton(
            url_row,
            text="🧲 .torrent",
            width=84,
            height=36,
            corner_radius=8,
            fg_color=btn_subtle,
            hover_color=btn_hover,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_browse_torrent_click,
        ).pack(side="right", padx=(0, 6))

        # 2. Info Box
        self.info_box = ctk.CTkFrame(
            body,
            fg_color=bg_card,
            corner_radius=10,
            border_width=1,
            border_color=border,
            height=68,
        )
        self.info_box.pack(fill="x", pady=(0, 12))
        self.info_box.pack_propagate(False)

        self.info_lbl = ctk.CTkLabel(
            self.info_box,
            text="Ready. Click 'Inspect' to probe streams or 'Start Download' directly.",
            font=ctk.CTkFont(size=12),
            text_color="#8E96A8",
            wraplength=570,
            justify="left",
        )
        self.info_lbl.pack(anchor="w", padx=14, pady=10)

        # 3. Editable Filename & Quality/Format Picker
        meta_row = ctk.CTkFrame(body, fg_color="transparent")
        meta_row.pack(fill="x", pady=(0, 12))

        fname_col = ctk.CTkFrame(meta_row, fg_color="transparent")
        fname_col.pack(side="left", fill="x", expand=True, padx=(0, 10))

        ctk.CTkLabel(fname_col, text="Save Filename:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#E2E8F0").pack(anchor="w", pady=(0, 4))
        self.filename_entry = ctk.CTkEntry(
            fname_col,
            placeholder_text="Auto-detected from URL/headers",
            height=34,
            corner_radius=8,
            fg_color=bg_input,
            border_color=border,
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=12),
        )
        self.filename_entry.pack(fill="x")

        fmt_col = ctk.CTkFrame(meta_row, fg_color="transparent", width=210)
        fmt_col.pack(side="right")
        fmt_col.pack_propagate(False)

        ctk.CTkLabel(fmt_col, text="Quality / Format:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#E2E8F0").pack(anchor="w", pady=(0, 4))
        self.format_menu = ctk.CTkOptionMenu(
            fmt_col,
            values=["Best Available (Auto)"],
            height=34,
            fg_color=bg_input,
            button_color=btn_subtle,
            button_hover_color=btn_hover,
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=12),
        )
        self.format_menu.set("Best Available (Auto)")
        self.format_menu.pack(fill="x")

        # 4. Save Folder
        ctk.CTkLabel(body, text="Save To:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#E2E8F0").pack(anchor="w", pady=(0, 4))

        folder_row = ctk.CTkFrame(body, fg_color="transparent")
        folder_row.pack(fill="x", pady=(0, 14))

        self.folder_entry = ctk.CTkEntry(
            folder_row,
            height=34,
            corner_radius=8,
            fg_color=bg_input,
            border_color=border,
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=11),
        )
        self.folder_entry.insert(0, self.save_folder)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            folder_row,
            text="Browse...",
            width=88,
            height=34,
            corner_radius=8,
            fg_color=btn_subtle,
            hover_color=btn_hover,
            command=self._on_browse_click,
        ).pack(side="right")

        # 5. Connections + Queue selector
        opts_row = ctk.CTkFrame(body, fg_color="transparent")
        opts_row.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(opts_row, text="Connections:", font=ctk.CTkFont(size=12), text_color="#8E96A8").pack(side="left", padx=(0, 8))

        self.conn_slider = ctk.CTkSegmentedButton(
            opts_row,
            values=["1", "4", "8", "16"],
            height=28,
            selected_color="#6366F1",
            selected_hover_color="#4F46E5",
            fg_color=bg_input,
            unselected_color=bg_input,
            text_color="#F8FAFC",
        )
        self.conn_slider.set("4")
        self.conn_slider.pack(side="left", padx=(0, 18))

        ctk.CTkLabel(opts_row, text="Queue:", font=ctk.CTkFont(size=12), text_color="#8E96A8").pack(side="left", padx=(0, 8))
        self.queue_menu = ctk.CTkOptionMenu(
            opts_row,
            values=self.queue_names,
            height=28,
            fg_color=bg_input,
            button_color=btn_subtle,
            button_hover_color=btn_hover,
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=11),
        )
        self.queue_menu.set(self.queue_names[0])
        self.queue_menu.pack(side="left", fill="x", expand=True)

        # Bottom Actions
        ctk.CTkFrame(self, fg_color=border, height=1, corner_radius=0).pack(fill="x", side="bottom")
        actions_row = ctk.CTkFrame(self, fg_color=bg_bar, corner_radius=0, height=62)
        actions_row.pack(fill="x", side="bottom")
        actions_row.pack_propagate(False)

        ctk.CTkButton(
            actions_row,
            text="Cancel",
            width=90,
            height=36,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color=border,
            text_color="#E2E8F0",
            hover_color=btn_subtle,
            command=self._on_close,
        ).pack(side="right", padx=(10, 20), pady=13)

        ctk.CTkButton(
            actions_row,
            text="▶ Start Download",
            width=150,
            height=36,
            corner_radius=8,
            fg_color="#10B981",
            hover_color="#059669",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_start_click,
        ).pack(side="right", pady=13)

        if initial_url:
            self._check_url_type(initial_url)
            self._prefill_filename(initial_url)

    def _prefill_filename(self, url: str) -> None:
        if is_torrent_url(url):
            if url.lower().startswith(("http://", "https://")):
                # Avoid blocking the Tkinter UI thread on remote HTTP .torrent fetch
                suggested = os.path.basename(url.split("?")[0])
                if suggested:
                    self.filename_entry.delete(0, "end")
                    self.filename_entry.insert(0, sanitize_filename(os.path.splitext(suggested)[0]))
                self._on_probe_click()
                return
            try:
                info = inspect_torrent_source(url)
                if info.get("name"):
                    self.filename_entry.delete(0, "end")
                    self.filename_entry.insert(0, sanitize_filename(info["name"]))
                    return
            except Exception:
                pass
        if not is_video_url(url):
            suggested = os.path.basename(url.split("?")[0])
            if suggested and "." in suggested:
                self.filename_entry.delete(0, "end")
                self.filename_entry.insert(0, sanitize_filename(suggested))

    def _check_url_type(self, url: str) -> None:
        if is_torrent_url(url):
            self.info_lbl.configure(
                text="🧲 BitTorrent / Magnet detected. Click 'Inspect' to preview or 'Start Download' to join swarm.",
                text_color="#C4B5FD",
            )
        elif is_video_url(url):
            self.info_lbl.configure(
                text="🎬 Video Platform/Stream detected. Click 'Inspect' to pick a quality or start directly.",
                text_color="#38BDF8",
            )
        else:
            self.info_lbl.configure(
                text="📁 Direct HTTP/HTTPS file. NovaFetch will accelerate download with dynamic work-stealing segments.",
                text_color="#34D399",
            )

    def _on_browse_torrent_click(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Select .torrent File",
            filetypes=[("Torrent files", "*.torrent"), ("All files", "*.*")],
        )
        if chosen:
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, chosen)
            self._check_url_type(chosen)
            self._prefill_filename(chosen)
            self._on_probe_click()

    def _on_browse_click(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.save_folder)
        if chosen:
            self.save_folder = chosen
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, chosen)

    def _on_probe_click(self) -> None:
        url = self.url_entry.get().strip()
        if not is_valid_download_source(url):
            self.info_lbl.configure(
                text="⚠ Please enter an http(s):// URL, magnet:? link, or valid .torrent file.",
                text_color="#F87171",
            )
            return

        self.info_lbl.configure(text="Inspecting resource & available streams...", text_color="#F59E0B")
        self.probe_btn.configure(state="disabled")

        def _worker():
            if is_torrent_url(url):
                try:
                    tinfo = inspect_torrent_source(url)
                    if not self._closed:
                        self.after(0, lambda: self._update_probe_torrent(tinfo))
                except Exception as exc:
                    if not self._closed:
                        self.after(0, lambda: self._update_probe_error(str(exc)))
                return
            is_vid = is_video_url(url)
            if is_vid:
                info = probe_video_info(url)
                if not self._closed:
                    self.after(0, lambda: self._update_probe_video(info))
            else:
                suggested = sanitize_filename(os.path.basename(url.split("?")[0]) or "download")
                if not self._closed:
                    self.after(0, lambda: self._update_probe_direct(suggested))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_probe_torrent(self, info: Dict[str, Any]) -> None:
        if self._closed:
            return
        self.probe_btn.configure(state="normal")
        name = info.get("name") or "Torrent"
        if not self.filename_entry.get().strip():
            self.filename_entry.insert(0, sanitize_filename(name))
        size_txt = format_bytes(info.get("total_size", 0)) if info.get("total_size") else "Metadata via peers"
        files_txt = f"{info.get('num_files', 0)} file(s)" if info.get("num_files") else "Magnet swarm"
        self.info_lbl.configure(
            text=f"🧲 {name}\nHash: {info.get('info_hash', '')[:16]}... • {size_txt} • {files_txt} • {info.get('trackers', 0)} tracker(s)",
            text_color="#C4B5FD",
        )

    def _update_probe_error(self, msg: str) -> None:
        if self._closed:
            return
        self.probe_btn.configure(state="normal")
        self.info_lbl.configure(text=f"⚠ Inspect failed: {msg[:110]}", text_color="#F87171")

    def _update_probe_video(self, info: Dict[str, Any]) -> None:
        if self._closed:
            return
        self.probe_btn.configure(state="normal")
        title = info.get("title", "Video")
        formats = info.get("formats") or []

        self._format_map = {"Best Available (Auto)": ""}
        options = ["Best Available (Auto)"]
        for f in formats:
            label = f.get("label") or f"{f.get('resolution', '')} {f.get('ext', 'mp4').upper()}".strip()
            fmt_id = str(f.get("format_id") or "")
            if label not in self._format_map and fmt_id:
                self._format_map[label] = fmt_id
                options.append(label)

        self.format_menu.configure(values=options)
        self.format_menu.set(options[0])

        if title and not self.filename_entry.get().strip():
            self.filename_entry.insert(0, f"{title}.mp4")

        if info.get("error"):
            self.info_lbl.configure(
                text=f"⚠ Probe warning: {info['error'][:110]}",
                text_color="#F59E0B",
            )
        else:
            self.info_lbl.configure(
                text=f"🎬 {title}\nFound {max(0, len(options) - 1)} quality/audio preset(s). Choose a format below.",
                text_color="#38BDF8",
            )

    def _update_probe_direct(self, suggested: str) -> None:
        if self._closed:
            return
        self.probe_btn.configure(state="normal")
        if suggested and not self.filename_entry.get().strip():
            self.filename_entry.insert(0, suggested)
        self.info_lbl.configure(
            text=f"📁 Target: {suggested}\nMulti-connection dynamic segmented download ready.",
            text_color="#34D399",
        )

    def _on_start_click(self) -> None:
        url = self.url_entry.get().strip()
        if not is_valid_download_source(url):
            self.info_lbl.configure(
                text="⚠ Invalid source. Enter http(s)://, magnet:?xt=urn:btih:..., or pick a .torrent file.",
                text_color="#F87171",
            )
            return

        conns = int(self.conn_slider.get() or "4")
        folder = self.folder_entry.get().strip() or self.save_folder
        custom_name = self.filename_entry.get().strip() or None
        selected_fmt_label = self.format_menu.get()
        format_id = self._format_map.get(selected_fmt_label, "")
        queue_name = self.queue_menu.get() or "Main Queue"

        self.on_add({
            "url": url,
            "filename": custom_name,
            "save_folder": folder,
            "connections": conns,
            "format_id": format_id or None,
            "queue_name": queue_name,
        })
        self._on_close()
