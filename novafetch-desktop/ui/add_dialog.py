"""
NovaFetch Add Download Dialog
==============================
Modal for inspecting URLs, detecting video streams vs direct files,
choosing destination paths and formats, and enqueuing jobs.
"""

import os
import threading
import tkinter as tk
from tkinter import filedialog
import customtkinter as ctk
from typing import Optional, Callable, Dict, Any

try:
    from engine.utils import is_video_url, get_default_downloads_folder, sanitize_filename
    from engine.video_downloader import probe_video_info
except ImportError:
    from ..engine.utils import is_video_url, get_default_downloads_folder, sanitize_filename
    from ..engine.video_downloader import probe_video_info

class AddDownloadDialog(ctk.CTkToplevel):
    def __init__(
        self,
        parent,
        on_add: Callable[[Dict[str, Any]], None],
        initial_url: str = "",
    ):
        super().__init__(parent)
        self.on_add = on_add
        self.title("Add Download — NovaFetch")
        self.geometry("620x460")
        self.resizable(False, False)

        # Force top-level focus
        self.attributes("-topmost", True)
        self.after(100, lambda: self.attributes("-topmost", False))
        self.grab_set()

        self.save_folder = get_default_downloads_folder()
        self.video_info: Optional[Dict[str, Any]] = None

        self._build_ui(initial_url)

    def _build_ui(self, initial_url: str) -> None:
        self.configure(fg_color="#131722")

        # Header
        header = ctk.CTkFrame(self, fg_color="#1E2333", corner_radius=0, height=60)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        title_lbl = ctk.CTkLabel(
            header,
            text="Add New Download",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color="#FFFFFF",
        )
        title_lbl.pack(side="left", padx=20, pady=15)

        subtitle_lbl = ctk.CTkLabel(
            header,
            text="HTTP/HTTPS & Direct Video Downloader",
            font=ctk.CTkFont(family="Segoe UI", size=12),
            text_color="#94A3B8",
        )
        subtitle_lbl.pack(side="left", padx=5, pady=15)

        # Body container
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=25, pady=20)

        # 1. URL Entry
        url_lbl = ctk.CTkLabel(body, text="Download URL:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#E2E8F0")
        url_lbl.pack(anchor="w", pady=(0, 4))

        url_row = ctk.CTkFrame(body, fg_color="transparent")
        url_row.pack(fill="x", pady=(0, 12))

        self.url_entry = ctk.CTkEntry(
            url_row,
            placeholder_text="Paste direct link or video URL (YouTube, Vimeo, MP4, etc.)...",
            height=38,
            fg_color="#1E2333",
            border_color="#334155",
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=12),
        )
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        # Check clipboard if empty
        if not initial_url:
            try:
                clip = self.clipboard_get().strip()
                if clip.startswith(("http://", "https://")):
                    initial_url = clip
            except Exception:
                pass

        if initial_url:
            self.url_entry.insert(0, initial_url)

        self.probe_btn = ctk.CTkButton(
            url_row,
            text="Inspect",
            width=80,
            height=38,
            fg_color="#4F46E5",
            hover_color="#4338CA",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_probe_click,
        )
        self.probe_btn.pack(side="right")

        # 2. Type Badge & Info
        self.info_box = ctk.CTkFrame(body, fg_color="#1E2333", corner_radius=8, height=80)
        self.info_box.pack(fill="x", pady=(0, 14))
        self.info_box.pack_propagate(False)

        self.info_lbl = ctk.CTkLabel(
            self.info_box,
            text="Ready. Click 'Inspect' or 'Start Download' directly.",
            font=ctk.CTkFont(size=12),
            text_color="#94A3B8",
            wraplength=540,
            justify="left",
        )
        self.info_lbl.pack(anchor="w", padx=15, pady=12)

        # 3. Filename & Save Folder
        folder_lbl = ctk.CTkLabel(body, text="Save To:", font=ctk.CTkFont(size=12, weight="bold"), text_color="#E2E8F0")
        folder_lbl.pack(anchor="w", pady=(0, 4))

        folder_row = ctk.CTkFrame(body, fg_color="transparent")
        folder_row.pack(fill="x", pady=(0, 14))

        self.folder_entry = ctk.CTkEntry(
            folder_row,
            height=34,
            fg_color="#1E2333",
            border_color="#334155",
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=11),
        )
        self.folder_entry.insert(0, self.save_folder)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        browse_btn = ctk.CTkButton(
            folder_row,
            text="Browse...",
            width=80,
            height=34,
            fg_color="#334155",
            hover_color="#475569",
            command=self._on_browse_click,
        )
        browse_btn.pack(side="right")

        # 4. Connection / Segment selector
        opts_row = ctk.CTkFrame(body, fg_color="transparent")
        opts_row.pack(fill="x", pady=(0, 15))

        conn_lbl = ctk.CTkLabel(opts_row, text="Parallel Connections:", font=ctk.CTkFont(size=12), text_color="#94A3B8")
        conn_lbl.pack(side="left", padx=(0, 10))

        self.conn_slider = ctk.CTkSegmentedButton(
            opts_row,
            values=["1", "4", "8", "16"],
            height=28,
            selected_color="#4F46E5",
            selected_hover_color="#4338CA",
            fg_color="#1E2333",
            unselected_color="#1E2333",
            text_color="#F8FAFC",
        )
        self.conn_slider.set("4")
        self.conn_slider.pack(side="left")

        # Bottom Action Buttons
        actions_row = ctk.CTkFrame(self, fg_color="#1E2333", corner_radius=0, height=65)
        actions_row.pack(fill="x", side="bottom")
        actions_row.pack_propagate(False)

        cancel_btn = ctk.CTkButton(
            actions_row,
            text="Cancel",
            width=90,
            height=36,
            fg_color="transparent",
            border_width=1,
            border_color="#475569",
            text_color="#E2E8F0",
            hover_color="#334155",
            command=self.destroy,
        )
        cancel_btn.pack(side="right", padx=(10, 20), pady=14)

        start_btn = ctk.CTkButton(
            actions_row,
            text="Start Download",
            width=140,
            height=36,
            fg_color="#059669",
            hover_color="#047857",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_start_click,
        )
        start_btn.pack(side="right", pady=14)

        if initial_url:
            self._check_url_type(initial_url)

    def _check_url_type(self, url: str) -> None:
        if is_video_url(url):
            self.info_lbl.configure(
                text="🎬 Video Platform detected. NovaFetch will extract and download the best quality video stream directly.",
                text_color="#38BDF8",
            )
        else:
            self.info_lbl.configure(
                text="📁 Direct HTTP/HTTPS file. NovaFetch will accelerate download with multi-connection segmented range requests.",
                text_color="#34D399",
            )

    def _on_browse_click(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.save_folder)
        if chosen:
            self.save_folder = chosen
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, chosen)

    def _on_probe_click(self) -> None:
        url = self.url_entry.get().strip()
        if not url:
            return

        self.info_lbl.configure(text="Inspecting resource...", text_color="#F59E0B")
        self.probe_btn.configure(state="disabled")

        def _worker():
            is_vid = is_video_url(url)
            if is_vid:
                info = probe_video_info(url)
                title = info.get("title", "Video")
                self.after(0, lambda: self._update_probe_info(title, is_video=True))
            else:
                suggested = os.path.basename(url.split("?")[0]) or "download"
                self.after(0, lambda: self._update_probe_info(suggested, is_video=False))

        threading.Thread(target=_worker, daemon=True).start()

    def _update_probe_info(self, title: str, is_video: bool) -> None:
        self.probe_btn.configure(state="normal")
        if is_video:
            self.info_lbl.configure(
                text=f"🎬 Video: {title}\nReady to download high-definition stream.",
                text_color="#38BDF8",
            )
        else:
            self.info_lbl.configure(
                text=f"📁 Target: {title}\nMulti-connection segmented download supported.",
                text_color="#34D399",
            )

    def _on_start_click(self) -> None:
        url = self.url_entry.get().strip()
        if not url:
            return

        conns = int(self.conn_slider.get() or "4")
        folder = self.folder_entry.get().strip() or self.save_folder

        self.on_add({
            "url": url,
            "save_folder": folder,
            "connections": conns,
        })
        self.destroy()
