"""
NovaFetch Background-Active Download Confirmation Popup
=====================================================
Appears when a download is triggered from a browser / website link while the
download IMMEDIATELY runs in the background so nothing is lost if the user
forgets to click Start.

Actions:
  - ▾ Details     : Expand full URL, Queue, Mode, Category & Path metadata
  - ▶ Start       : Apply any filename/folder edits & keep downloading in background
  - ⏸ Start Later : Pause background download and keep queued for later
  - ✕ Cancel      : Abort background download and remove temp files
"""

import os
import subprocess
from tkinter import filedialog
import customtkinter as ctk
from typing import Optional, Dict, Any

try:
    from engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_asset_path,
        get_default_downloads_folder,
        is_torrent_url,
    )
except ImportError:
    from ..engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_asset_path,
        get_default_downloads_folder,
        is_torrent_url,
    )


class DownloadConfirmationPopup(ctk.CTkToplevel):
    """IDM-style live download confirmation dialog for browser-captured downloads."""

    BASE_WIDTH = 560
    BASE_HEIGHT = 345
    EXPANDED_HEIGHT = 465

    def __init__(self, parent, manager, task_id: str):
        super().__init__(parent)
        self.manager = manager
        self.task_id = task_id
        self._closed = False
        self._details_open = False
        self._completed_mode = False

        task = self.manager.get_live_task(task_id) or {}
        save_path = task.get("save_path", "")
        self._save_folder = os.path.dirname(save_path) if save_path else get_default_downloads_folder()
        self._orig_filename = task.get("filename") or os.path.basename(save_path) or "download"

        self.title("Download Started — NovaFetch")
        self.resizable(False, False)
        self._center_window(self.BASE_WIDTH, self.BASE_HEIGHT)
        self.configure(fg_color="#111317")

        # Keep visible above browser even if main window is hidden in tray
        try:
            if parent and parent.state() in ("withdrawn", "iconic"):
                self.transient(None)
        except Exception:
            pass

        self.attributes("-topmost", True)
        self.lift()
        self.after(300, lambda: not self._closed and self.attributes("-topmost", False))
        self.protocol("WM_DELETE_WINDOW", self._on_keep_running)

        ico = get_asset_path("novafetch.ico")
        if ico:
            def _set_ico():
                if not self._closed:
                    try:
                        self.iconbitmap(ico)
                    except Exception:
                        pass
            _set_ico()
            self.after(220, _set_ico)

        self._build_ui(task)
        self._poll_live_status()

    def _center_window(self, width: int, height: int) -> None:
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        x = max(20, (sw - width) // 2)
        y = max(20, (sh - height) // 2)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def _build_ui(self, task: Dict[str, Any]) -> None:
        bg_bar = "#16181E"
        bg_card = "#1A1D24"
        bg_input = "#1E222B"
        border = "#2A2E3A"
        btn_subtle = "#242936"
        btn_hover = "#31384A"

        # ── Header ────────────────────────────────────────────────────────────
        header = ctk.CTkFrame(self, fg_color=bg_bar, corner_radius=0, height=54)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        init_status = task.get("status", "queued")
        pill_text = " ● QUEUED " if init_status == "queued" else " ● DOWNLOADING IN BACKGROUND "
        pill_bg = "#1D2C44" if init_status == "queued" else "#152F27"
        pill_fg = "#7DD3FC" if init_status == "queued" else "#6EE7B7"
        self.live_pill = ctk.CTkLabel(
            header,
            text=pill_text,
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=pill_bg,
            text_color=pill_fg,
            corner_radius=6,
        )
        self.live_pill.pack(side="right", padx=16, pady=14)

        cat = task.get("category", "Other")
        icon = "🧲" if (cat == "Torrent" or is_torrent_url(task.get("url", ""))) else ("🎬" if task.get("is_video") else "⚡")
        ctk.CTkLabel(
            header,
            text=f"{icon}  Incoming Download",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
            text_color="#F8FAFC",
        ).pack(side="left", padx=18, pady=12)

        ctk.CTkFrame(self, fg_color=border, height=1, corner_radius=0).pack(fill="x", side="top")

        # ── Body ──────────────────────────────────────────────────────────────
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=12)

        # File & Save To card
        info_card = ctk.CTkFrame(
            body,
            fg_color=bg_card,
            corner_radius=12,
            border_width=1,
            border_color=border,
        )
        info_card.pack(fill="x", pady=(0, 10))

        row1 = ctk.CTkFrame(info_card, fg_color="transparent")
        row1.pack(fill="x", padx=14, pady=(12, 6))
        ctk.CTkLabel(row1, text="File:", width=62, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color="#8E96A8").pack(side="left")
        self.filename_entry = ctk.CTkEntry(
            row1,
            height=30,
            corner_radius=7,
            fg_color=bg_input,
            border_color=border,
            text_color="#F8FAFC",
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.filename_entry.insert(0, self._orig_filename)
        self.filename_entry.pack(side="left", fill="x", expand=True)

        row2 = ctk.CTkFrame(info_card, fg_color="transparent")
        row2.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(row2, text="Save To:", width=62, anchor="w", font=ctk.CTkFont(size=11, weight="bold"), text_color="#8E96A8").pack(side="left")
        self.folder_entry = ctk.CTkEntry(
            row2,
            height=30,
            corner_radius=7,
            fg_color=bg_input,
            border_color=border,
            text_color="#CBD5E1",
            font=ctk.CTkFont(size=11),
        )
        self.folder_entry.insert(0, self._save_folder)
        self.folder_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            row2,
            text="Browse...",
            width=78,
            height=30,
            corner_radius=7,
            fg_color=btn_subtle,
            hover_color=btn_hover,
            font=ctk.CTkFont(size=11),
            command=self._on_browse_folder,
        ).pack(side="right")

        # Live Background Progress Card
        prog_card = ctk.CTkFrame(
            body,
            fg_color=bg_card,
            corner_radius=12,
            border_width=1,
            border_color=border,
        )
        prog_card.pack(fill="x", pady=(0, 8))

        self.progress_bar = ctk.CTkProgressBar(
            prog_card,
            height=8,
            corner_radius=4,
            fg_color="#252A36",
            progress_color="#6366F1",
        )
        self.progress_bar.pack(fill="x", padx=14, pady=(12, 6))
        self.progress_bar.set(max(0.0, min(1.0, task.get("progress", 0.0) / 100.0)))

        stat_row = ctk.CTkFrame(prog_card, fg_color="transparent")
        stat_row.pack(fill="x", padx=14, pady=(0, 10))

        self.progress_lbl = ctk.CTkLabel(
            stat_row,
            text="Starting background transfer...",
            font=ctk.CTkFont(size=11),
            text_color="#CBD5E1",
        )
        self.progress_lbl.pack(side="left")

        self.speed_lbl = ctk.CTkLabel(
            stat_row,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#38BDF8",
        )
        self.speed_lbl.pack(side="right")

        # Expandable Details Drawer (hidden by default)
        self.details_card = ctk.CTkFrame(
            body,
            fg_color="#13161D",
            corner_radius=10,
            border_width=1,
            border_color=border,
        )
        url_str = task.get("url", "")
        disp_url = url_str if len(url_str) <= 68 else url_str[:65] + "..."
        qname = task.get("queue_name", "Main Queue")
        conns = task.get("connections", 4)
        mode_txt = "BitTorrent Swarm" if (cat == "Torrent" or is_torrent_url(url_str)) else ("Stream Extractor" if task.get("is_video") else f"Multi-Segment ({conns} conns)")

        self.details_lbl = ctk.CTkLabel(
            self.details_card,
            text=(
                f"Source:   {disp_url}\n"
                f"Category: {cat}   •   Queue: {qname}\n"
                f"Engine:   {mode_txt}   •   Task ID: {self.task_id}"
            ),
            font=ctk.CTkFont(size=11),
            text_color="#94A3B8",
            justify="left",
            anchor="w",
        )
        self.details_lbl.pack(fill="x", padx=14, pady=10)

        ctk.CTkLabel(
            body,
            text="Download already started automatically — leaving or closing keeps it running.",
            font=ctk.CTkFont(size=10),
            text_color="#8E96A8",
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        # ── Bottom Action Buttons (Details, Cancel, Start Later, Start) ───────
        ctk.CTkFrame(self, fg_color=border, height=1, corner_radius=0).pack(fill="x", side="bottom")
        footer = ctk.CTkFrame(self, fg_color=bg_bar, corner_radius=0, height=58)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)

        self.details_btn = ctk.CTkButton(
            footer,
            text="▾ Details",
            width=82,
            height=34,
            corner_radius=8,
            fg_color=btn_subtle,
            hover_color=btn_hover,
            font=ctk.CTkFont(size=11),
            command=self._toggle_details,
        )
        self.details_btn.pack(side="left", padx=(16, 6), pady=12)

        self.cancel_btn = ctk.CTkButton(
            footer,
            text="✕ Cancel",
            width=82,
            height=34,
            corner_radius=8,
            fg_color="transparent",
            border_width=1,
            border_color="#4B2230",
            text_color="#FDA4AF",
            hover_color="#9F1239",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_cancel_download,
        )
        self.cancel_btn.pack(side="left", padx=4, pady=12)

        self.start_btn = ctk.CTkButton(
            footer,
            text="▶ Start",
            width=110,
            height=34,
            corner_radius=8,
            fg_color="#10B981",
            hover_color="#059669",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_confirm_start,
        )
        self.start_btn.pack(side="right", padx=(6, 16), pady=12)

        self.later_btn = ctk.CTkButton(
            footer,
            text="⏸ Start Later",
            width=105,
            height=34,
            corner_radius=8,
            fg_color=btn_subtle,
            hover_color=btn_hover,
            text_color="#FCD34D",
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_start_later,
        )
        self.later_btn.pack(side="right", padx=4, pady=12)

    def _on_browse_folder(self) -> None:
        chosen = filedialog.askdirectory(initialdir=self.folder_entry.get().strip() or self._save_folder)
        if chosen:
            self.folder_entry.delete(0, "end")
            self.folder_entry.insert(0, chosen)

    def _toggle_details(self) -> None:
        self._details_open = not self._details_open
        if self._details_open:
            self.details_card.pack(fill="x", pady=(0, 6))
            self.details_btn.configure(text="▴ Hide")
            self.geometry(f"{self.BASE_WIDTH}x{self.EXPANDED_HEIGHT}")
        else:
            self.details_card.pack_forget()
            self.details_btn.configure(text="▾ Details")
            self.geometry(f"{self.BASE_WIDTH}x{self.BASE_HEIGHT}")

    def _apply_destination_edits(self) -> Optional[str]:
        new_name = self.filename_entry.get().strip()
        new_folder = self.folder_entry.get().strip()
        return self.manager.update_task_destination(
            self.task_id,
            filename=new_name or None,
            save_folder=new_folder or None,
        )

    def _on_confirm_start(self) -> None:
        if self._completed_mode:
            target = self._apply_destination_edits()
            if target and os.path.exists(target):
                try:
                    os.startfile(target)
                except Exception:
                    subprocess.Popen(["explorer", os.path.normpath(target)])
            self._close_popup()
            return

        self._apply_destination_edits()
        task = self.manager.get_live_task(self.task_id)
        if task and task.get("status") in ("paused", "queued"):
            self.manager.resume(self.task_id)
        self._close_popup()

    def _on_start_later(self) -> None:
        self._apply_destination_edits()
        self.manager.pause(self.task_id)
        self._close_popup()

    def _on_cancel_download(self) -> None:
        if self._completed_mode:
            self._close_popup()
            return
        self.manager.delete(self.task_id, delete_file=False)
        self._close_popup()

    def _on_keep_running(self) -> None:
        self._apply_destination_edits()
        self._close_popup()

    def _close_popup(self) -> None:
        if not self._closed:
            self._closed = True
            self.destroy()

    def _poll_live_status(self) -> None:
        if self._closed:
            return
        task = self.manager.get_live_task(self.task_id)
        if not task:
            self._close_popup()
            return

        status = task.get("status", "queued")
        dl = task.get("downloaded_bytes", 0)
        total = task.get("file_size", 0)
        pct = float(task.get("progress", 0.0))
        spd = float(task.get("speed", 0.0))
        eta = int(task.get("eta", 0) or 0)

        self.progress_bar.set(max(0.0, min(1.0, pct / 100.0)))

        if status == "completed":
            self._completed_mode = True
            self.progress_bar.configure(progress_color="#10B981")
            self.live_pill.configure(text=" ✔ DOWNLOAD COMPLETE ", fg_color="#152F27", text_color="#6EE7B7")
            size_txt = format_bytes(total or dl)
            self.progress_lbl.configure(text=f"✔ Completed • {size_txt}")
            self.speed_lbl.configure(text="100%", text_color="#34D399")
            self.start_btn.configure(text="Open File")
            self.later_btn.configure(state="disabled")
            self.cancel_btn.configure(text="Close")
            return

        if status == "error":
            self.progress_bar.configure(progress_color="#F43F5E")
            self.live_pill.configure(text=" ❌ ERROR ", fg_color="#3B1824", text_color="#FDA4AF")
            err = task.get("error_message") or "Download failed"
            self.progress_lbl.configure(text=err[:58])
            self.speed_lbl.configure(text="")
        elif status == "paused":
            self.progress_bar.configure(progress_color="#F59E0B")
            self.live_pill.configure(text=" ⏸ PAUSED ", fg_color="#332614", text_color="#FCD34D")
            self.progress_lbl.configure(text=f"Paused • {format_bytes(dl)}" + (f" of {format_bytes(total)}" if total else ""))
            self.speed_lbl.configure(text="")
        elif status == "queued":
            self.live_pill.configure(text=" ● QUEUED ", fg_color="#1D2C44", text_color="#7DD3FC")
            self.progress_lbl.configure(text="Waiting for available download slot...")
            self.speed_lbl.configure(text="")
        else:
            self.live_pill.configure(text=" ● DOWNLOADING IN BACKGROUND ", fg_color="#152F27", text_color="#6EE7B7")
            size_str = f"{format_bytes(dl)} of {format_bytes(total)} ({pct:.1f}%)" if total else f"{format_bytes(dl)} downloaded"
            self.progress_lbl.configure(text=size_str)
            eta_str = f" • {format_eta(eta)} left" if eta > 0 else ""
            self.speed_lbl.configure(text=f"⚡ {format_speed(spd)}{eta_str}" if spd > 0 else "Connecting...")

        self.after(300, self._poll_live_status)
