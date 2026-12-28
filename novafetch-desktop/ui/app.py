"""
NovaFetch Desktop Application Main Window
=========================================
Modern Windows 11 dark-mode desktop UI featuring:
  - Expandable IDM-style multi-segment visual progress drawer + Checksum Verifier
  - Global & per-task live speed limiters
  - Multi-queue scheduler (Main Queue / Night Queue, schedules, completion actions)
  - 403/410 Expired Link "Refresh Address" recovery
  - System Tray integration (pystray), Clipboard Monitor, & Ctrl+F instant search
"""

import os
import re
import sys
import ctypes
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk
from typing import Optional, Dict, Any, List, Callable, Tuple

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None
    Image = None
    ImageDraw = None

try:
    from engine import __version__
    from engine.manager import DownloadManager
    from engine.listener import BridgeServer
    from engine.native_host_setup import ensure_native_host_registered
    from engine.app_installer import install_app, uninstall_app, is_app_installed, get_default_install_dir
    from engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_default_downloads_folder,
        compute_file_hash,
        get_asset_path,
        is_torrent_url,
    )
except ImportError:
    from ..engine import __version__
    from ..engine.manager import DownloadManager
    from ..engine.listener import BridgeServer
    from ..engine.native_host_setup import ensure_native_host_registered
    from ..engine.app_installer import install_app, uninstall_app, is_app_installed, get_default_install_dir
    from ..engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_default_downloads_folder,
        compute_file_hash,
        get_asset_path,
        is_torrent_url,
    )

from .add_dialog import AddDownloadDialog
from .confirm_dialog import DownloadConfirmationPopup

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

SPEED_PRESETS: Dict[str, int] = {
    "Unlimited": 0,
    "512 KB/s": 512 * 1024,
    "1 MB/s": 1024 * 1024,
    "5 MB/s": 5 * 1024 * 1024,
}

TASK_SPEED_PRESETS: Dict[str, int] = {
    "Global / Unlimited": 0,
    "256 KB/s": 256 * 1024,
    "512 KB/s": 512 * 1024,
    "1 MB/s": 1024 * 1024,
    "2 MB/s": 2 * 1024 * 1024,
    "5 MB/s": 5 * 1024 * 1024,
}

CLIPBOARD_DOWNLOAD_RE = re.compile(
    r"^(magnet:\?xt=urn:btih:.+|https?://.+(\.(zip|rar|7z|tar|gz|exe|msi|iso|mp4|mkv|webm|mp3|m4a|pdf|m3u8|mpd|torrent)(\?.*)?|(youtube\.com/watch|youtu\.be/|vimeo\.com/)))",
    re.IGNORECASE,
)

# Dark cinematic charcoal surfaces paired with colourful pastel bento highlights
THEME: Dict[str, str] = {
    "bg_canvas": "#111317",
    "bg_sidebar": "#16181E",
    "bg_topbar": "#16181E",
    "bg_subbar": "#13151B",
    "bg_hero": "#1A1E29",
    "bg_card": "#1A1D24",
    "bg_drawer": "#13161D",
    "bg_input": "#1E222B",
    "bg_list": "#151820",
    "border": "#2A2E3A",
    "border_soft": "#232732",
    "sidebar_active": "#252A38",
    "sidebar_hover": "#1E222D",
    "btn_subtle": "#242936",
    "btn_subtle_hover": "#31384A",
    "accent": "#6366F1",
    "accent_hover": "#4F46E5",
    "cyan": "#38BDF8",
    "mint": "#10B981",
    "mint_hover": "#059669",
    "amber": "#F59E0B",
    "amber_hover": "#D97706",
    "rose": "#F43F5E",
    "rose_hover": "#E11D48",
    "text_primary": "#F8FAFC",
    "text_secondary": "#CBD5E1",
    "text_muted": "#8E96A8",
    "text_dark": "#111317",
    "text_dark_muted": "#475569",
    # Pastel Bento Quick-Stats palette
    "bento_blue": "#DCE7F5",
    "bento_blue_hover": "#CFE0F4",
    "bento_mint": "#D8ECDC",
    "bento_mint_hover": "#CBE7D0",
    "bento_amber": "#FBF0C9",
    "bento_amber_hover": "#F8E9B3",
    "bento_lavender": "#EBE0F8",
    "bento_lavender_hover": "#E0D0F5",
}

CATEGORY_STYLES: Dict[str, Tuple[str, str, str, str]] = {
    # category -> (emoji, badge_bg, text_color, label)
    "Video": ("🎬", "#2A1F42", "#C4B5FD", "VIDEO"),
    "Music": ("🎵", "#332614", "#FCD34D", "AUDIO"),
    "Compressed": ("📦", "#172B3F", "#7DD3FC", "ARCHIVE"),
    "Program": ("💾", "#152F27", "#6EE7B7", "APP"),
    "Document": ("📁", "#23263A", "#A5B4FC", "DOC"),
    "Torrent": ("🧲", "#261D42", "#DDD6FE", "TORRENT"),
    "Other": ("📄", "#222632", "#CBD5E1", "FILE"),
}


def _apply_window_icon(win, is_toplevel: bool = False) -> None:
    """Apply NovaFetch .ico/.png window & taskbar icon safely."""
    def _set():
        try:
            ico_path = get_asset_path("novafetch.ico")
            if ico_path:
                win.iconbitmap(ico_path)
            if not is_toplevel:
                png_path = get_asset_path("novafetch.png")
                if png_path:
                    photo = tk.PhotoImage(file=png_path)
                    win.wm_iconphoto(True, photo)
                    win._nf_icon_ref = photo
        except Exception:
            pass

    _set()
    if is_toplevel:
        # CustomTkinter overrides CTkToplevel icon after 200ms on Windows
        win.after(220, _set)


def _create_tray_image():
    if Image is None:
        return None
    tray_png = get_asset_path("novafetch_64.png") or get_asset_path("novafetch.png")
    if tray_png:
        try:
            return Image.open(tray_png).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        except Exception:
            pass
    if ImageDraw is None:
        return None
    img = Image.new("RGBA", (64, 64), (15, 19, 29, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(79, 70, 229, 255))
    draw.polygon([(27, 14), (37, 14), (37, 29), (46, 29), (32, 46), (18, 29), (27, 29)], fill=(255, 255, 255, 255))
    draw.rounded_rectangle([18, 49, 46, 54], radius=2, fill=(34, 211, 238, 255))
    return img


class QueueSchedulerDialog(ctk.CTkToplevel):
    """Modal for configuring Main Queue and Synchronization / Night Queue."""

    def __init__(self, parent, manager: DownloadManager):
        super().__init__(parent)
        self.manager = manager
        self.title("Queue Scheduler & Actions — NovaFetch")
        self.geometry("560x440")
        self.resizable(False, False)
        self.configure(fg_color=THEME["bg_canvas"])
        self.grab_set()
        _apply_window_icon(self, is_toplevel=True)

        self._rows: Dict[str, Dict[str, Any]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        header = ctk.CTkFrame(self, fg_color=THEME["bg_topbar"], corner_radius=0, height=54)
        header.pack(fill="x")
        header.pack_propagate(False)
        ctk.CTkLabel(
            header,
            text="⏱ Multi-Queue Scheduler & Post-Queue Actions",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color=THEME["text_primary"],
        ).pack(side="left", padx=18, pady=12)
        ctk.CTkFrame(self, fg_color=THEME["border"], height=1, corner_radius=0).pack(fill="x")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=14)

        for qname in self.manager.get_queue_names():
            cfg = self.manager.get_queue_config(qname)
            card = ctk.CTkFrame(
                body,
                fg_color=THEME["bg_card"],
                corner_radius=12,
                border_width=1,
                border_color=THEME["border"],
            )
            card.pack(fill="x", pady=6)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 6))

            state_txt = "● Running" if cfg.get("active") else "○ Stopped"
            state_col = THEME["mint"] if cfg.get("active") else THEME["text_muted"]
            ctk.CTkLabel(
                top,
                text=qname,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color=THEME["text_primary"],
            ).pack(side="left")
            status_lbl = ctk.CTkLabel(top, text=state_txt, font=ctk.CTkFont(size=11, weight="bold"), text_color=state_col)
            status_lbl.pack(side="left", padx=10)

            ctk.CTkButton(
                top,
                text="Stop Queue",
                width=85,
                height=26,
                fg_color=THEME["btn_subtle"],
                hover_color=THEME["btn_subtle_hover"],
                font=ctk.CTkFont(size=11),
                command=lambda q=qname: self._toggle_queue(q, False),
            ).pack(side="right", padx=3)

            ctk.CTkButton(
                top,
                text="Start Queue",
                width=88,
                height=26,
                fg_color=THEME["mint_hover"],
                hover_color=THEME["mint"],
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda q=qname: self._toggle_queue(q, True),
            ).pack(side="right", padx=3)

            opts = ctk.CTkFrame(card, fg_color="transparent")
            opts.pack(fill="x", padx=14, pady=(2, 12))

            ctk.CTkLabel(opts, text="Concurrency:", font=ctk.CTkFont(size=11), text_color=THEME["text_muted"]).pack(side="left")
            conc_menu = ctk.CTkOptionMenu(
                opts,
                values=["1", "2", "3", "4", "5"],
                width=58,
                height=26,
                fg_color=THEME["bg_input"],
                button_color=THEME["btn_subtle"],
                button_hover_color=THEME["btn_subtle_hover"],
            )
            conc_menu.set(str(cfg.get("max_concurrent", 3)))
            conc_menu.pack(side="left", padx=(4, 12))

            ctk.CTkLabel(opts, text="Start:", font=ctk.CTkFont(size=11), text_color=THEME["text_muted"]).pack(side="left")
            start_entry = ctk.CTkEntry(
                opts,
                width=56,
                height=26,
                placeholder_text="HH:MM",
                fg_color=THEME["bg_input"],
                border_color=THEME["border"],
            )
            if cfg.get("start_time"):
                start_entry.insert(0, cfg["start_time"])
            start_entry.pack(side="left", padx=(4, 8))

            ctk.CTkLabel(opts, text="Stop:", font=ctk.CTkFont(size=11), text_color=THEME["text_muted"]).pack(side="left")
            stop_entry = ctk.CTkEntry(
                opts,
                width=56,
                height=26,
                placeholder_text="HH:MM",
                fg_color=THEME["bg_input"],
                border_color=THEME["border"],
            )
            if cfg.get("stop_time"):
                stop_entry.insert(0, cfg["stop_time"])
            stop_entry.pack(side="left", padx=(4, 10))

            action_menu = ctk.CTkOptionMenu(
                opts,
                values=["Do Nothing", "Exit NovaFetch", "Sleep PC"],
                width=125,
                height=26,
                fg_color=THEME["bg_input"],
                button_color=THEME["btn_subtle"],
                button_hover_color=THEME["btn_subtle_hover"],
            )
            action_menu.set(cfg.get("completion_action", "Do Nothing"))
            action_menu.pack(side="right")

            self._rows[qname] = {
                "status_lbl": status_lbl,
                "conc": conc_menu,
                "start": start_entry,
                "stop": stop_entry,
                "action": action_menu,
            }

        ctk.CTkFrame(self, fg_color=THEME["border"], height=1, corner_radius=0).pack(fill="x", side="bottom")
        footer = ctk.CTkFrame(self, fg_color=THEME["bg_topbar"], corner_radius=0, height=54)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)

        ctk.CTkButton(
            footer,
            text="Close",
            width=85,
            height=32,
            fg_color="transparent",
            border_width=1,
            border_color=THEME["border"],
            hover_color=THEME["btn_subtle"],
            command=self.destroy,
        ).pack(side="right", padx=(8, 18), pady=11)

        ctk.CTkButton(
            footer,
            text="Save Schedule Settings",
            width=165,
            height=32,
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._save_all,
        ).pack(side="right", pady=11)

    def _toggle_queue(self, qname: str, start: bool) -> None:
        self._save_all(close_after=False)
        if start:
            self.manager.start_queue(qname)
            self._rows[qname]["status_lbl"].configure(text="● Running", text_color="#10B981")
        else:
            self.manager.stop_queue(qname)
            self._rows[qname]["status_lbl"].configure(text="○ Stopped", text_color="#94A3B8")

    def _save_all(self, close_after: bool = True) -> None:
        for qname, w in self._rows.items():
            self.manager.configure_queue(
                qname,
                max_concurrent=int(w["conc"].get()),
                start_time=w["start"].get().strip(),
                stop_time=w["stop"].get().strip(),
                completion_action=w["action"].get(),
            )
        if close_after:
            self.destroy()


class DownloadCard(ctk.CTkFrame):
    """Card widget representing an individual download task with expandable IDM drawer."""

    def __init__(
        self,
        parent,
        task: Dict[str, Any],
        on_pause: Callable[[str], None],
        on_resume: Callable[[str], None],
        on_delete: Callable[[str], None],
        on_speed_limit: Callable[[str, int], None],
        on_refresh_url: Callable[[str], None],
    ):
        super().__init__(
            parent,
            fg_color=THEME["bg_card"],
            corner_radius=12,
            border_width=1,
            border_color=THEME["border"],
        )
        self.task_id = task["id"]
        self.on_pause = on_pause
        self.on_resume = on_resume
        self.on_delete = on_delete
        self.on_speed_limit = on_speed_limit
        self.on_refresh_url = on_refresh_url

        self.save_path = task.get("save_path", "")
        self.url = task.get("url", "")
        self._expanded = False
        self._action_packed = True
        self._last_sig: Optional[Tuple] = None
        self._build_ui(task)

    def _build_ui(self, task: Dict[str, Any]) -> None:
        self.pack(fill="x", padx=10, pady=6)

        top_row = ctk.CTkFrame(self, fg_color="transparent")
        top_row.pack(fill="x", padx=14, pady=(12, 4))

        is_video = bool(task.get("is_video", 0))
        cat = "Video" if is_video else task.get("category", "Other")
        icon_str, cat_bg, cat_fg, cat_tag = CATEGORY_STYLES.get(cat, CATEGORY_STYLES["Other"])

        icon_tile = ctk.CTkFrame(
            top_row,
            width=40,
            height=40,
            corner_radius=10,
            fg_color=cat_bg,
            border_width=1,
            border_color=THEME["border"],
        )
        icon_tile.pack(side="left", padx=(0, 12))
        icon_tile.pack_propagate(False)
        ctk.CTkLabel(icon_tile, text=icon_str, font=ctk.CTkFont(size=18)).place(relx=0.5, rely=0.5, anchor="center")

        # Pack action buttons on the right FIRST so long titles/paths never clip them
        self.btn_box = ctk.CTkFrame(top_row, fg_color="transparent")
        self.btn_box.pack(side="right", padx=(8, 0))

        title_box = ctk.CTkFrame(top_row, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)

        raw_title = task.get("title", task.get("filename", "Download"))
        disp_title = raw_title if len(raw_title) <= 68 else raw_title[:65] + "..."
        self.title_lbl = ctk.CTkLabel(
            title_box,
            text=disp_title,
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color=THEME["text_primary"],
            anchor="w",
        )
        self.title_lbl.pack(anchor="w")

        disp_path = self.save_path if len(self.save_path) <= 80 else "..." + self.save_path[-77:]
        self.path_lbl = ctk.CTkLabel(
            title_box,
            text=f"📁 {disp_path}",
            font=ctk.CTkFont(size=10),
            text_color=THEME["text_muted"],
            anchor="w",
        )
        self.path_lbl.pack(anchor="w")

        clean_url_display = self.url if len(self.url) <= 75 else self.url[:72] + "..."
        self.url_lbl = ctk.CTkLabel(
            title_box,
            text=f"🔗 {clean_url_display}",
            font=ctk.CTkFont(size=10),
            text_color=THEME["cyan"],
            anchor="w",
            cursor="hand2",
        )
        self.url_lbl.pack(anchor="w")
        self.url_lbl.bind("<Button-1>", lambda e: self._copy_url())

        self.action_btn = ctk.CTkButton(
            self.btn_box,
            text="⏸ Pause",
            width=105,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=11, weight="bold"),
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            command=self._on_action_click,
        )
        self.action_btn.pack(side="left", padx=3)

        self.open_btn = ctk.CTkButton(
            self.btn_box,
            text="Open",
            width=52,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=11),
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            command=self._on_open_file,
        )
        self.open_btn.pack(side="left", padx=3)

        self.folder_btn = ctk.CTkButton(
            self.btn_box,
            text="📂",
            width=30,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=12),
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            command=self._on_open_folder,
        )
        self.folder_btn.pack(side="left", padx=3)

        self.details_btn = ctk.CTkButton(
            self.btn_box,
            text="▾ Details",
            width=68,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=11),
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            command=self._toggle_details,
        )
        self.details_btn.pack(side="left", padx=3)

        self.del_btn = ctk.CTkButton(
            self.btn_box,
            text="✕",
            width=28,
            height=28,
            corner_radius=7,
            font=ctk.CTkFont(size=12),
            fg_color="transparent",
            text_color=THEME["text_muted"],
            hover_color=THEME["rose_hover"],
            command=lambda: self.on_delete(self.task_id),
        )
        self.del_btn.pack(side="left", padx=2)

        self.progress_bar = ctk.CTkProgressBar(
            self,
            height=7,
            corner_radius=4,
            fg_color="#252A36",
            progress_color=THEME["accent"],
        )
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 5))
        self.progress_bar.set(task.get("progress", 0.0) / 100.0)

        bot_row = ctk.CTkFrame(self, fg_color="transparent")
        bot_row.pack(fill="x", padx=14, pady=(0, 11))

        cat_pill = ctk.CTkLabel(
            bot_row,
            text=f" {cat_tag} ",
            font=ctk.CTkFont(size=9, weight="bold"),
            fg_color=cat_bg,
            text_color=cat_fg,
            corner_radius=5,
        )
        cat_pill.pack(side="left", padx=(0, 8))

        self.status_badge = ctk.CTkLabel(
            bot_row,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.status_badge.pack(side="left", padx=(0, 10))

        self.size_lbl = ctk.CTkLabel(
            bot_row,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=THEME["text_muted"],
        )
        self.size_lbl.pack(side="left", padx=(0, 10))

        self.speed_lbl = ctk.CTkLabel(
            bot_row,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=THEME["cyan"],
        )
        self.speed_lbl.pack(side="left", padx=(0, 10))

        self.eta_lbl = ctk.CTkLabel(
            bot_row,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=THEME["text_secondary"],
        )
        self.eta_lbl.pack(side="left")

        is_torr = cat == "Torrent" or is_torrent_url(self.url)
        method_str = "🧲 BitTorrent Swarm" if is_torr else ("🎬 Stream Extractor" if is_video else f"⚡ {task.get('connections', 4)} segs")
        qname = task.get("queue_name", "Main Queue")
        self.method_lbl = ctk.CTkLabel(
            bot_row,
            text=f"{qname} • {method_str}",
            font=ctk.CTkFont(size=10),
            text_color=THEME["text_muted"],
        )
        self.method_lbl.pack(side="right")

        # ── Expandable IDM Drawer (hidden by default) ─────────────────────────
        self.drawer = ctk.CTkFrame(
            self,
            fg_color=THEME["bg_drawer"],
            corner_radius=10,
            border_width=1,
            border_color=THEME["border"],
        )

        seg_hdr = ctk.CTkFrame(self.drawer, fg_color="transparent")
        seg_hdr.pack(fill="x", padx=10, pady=(8, 4))

        self.seg_title_lbl = ctk.CTkLabel(
            seg_hdr,
            text="Multi-Segment Allocation",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=THEME["text_secondary"],
        )
        self.seg_title_lbl.pack(side="left")

        self.range_badge = ctk.CTkLabel(
            seg_hdr,
            text="Single Stream",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=THEME["text_muted"],
        )
        self.range_badge.pack(side="right")

        self.seg_canvas = tk.Canvas(
            self.drawer,
            height=18,
            bg="#171A23",
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        self.seg_canvas.pack(fill="x", padx=10, pady=(0, 8))

        ctrl_row = ctk.CTkFrame(self.drawer, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=10, pady=(0, 8))

        ctk.CTkLabel(ctrl_row, text="Task Speed Limit:", font=ctk.CTkFont(size=11), text_color=THEME["text_muted"]).pack(side="left", padx=(0, 6))
        self.task_speed_menu = ctk.CTkOptionMenu(
            ctrl_row,
            values=list(TASK_SPEED_PRESETS.keys()),
            width=135,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color=THEME["bg_input"],
            button_color=THEME["btn_subtle"],
            button_hover_color=THEME["btn_subtle_hover"],
            command=self._on_task_speed_change,
        )
        self.task_speed_menu.set("Global / Unlimited")
        self.task_speed_menu.pack(side="left", padx=(0, 14))

        # Checksum Verifier
        self.hash_entry = ctk.CTkEntry(
            ctrl_row,
            placeholder_text="Expected SHA-256 or MD5...",
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color=THEME["bg_input"],
            border_color=THEME["border"],
        )
        self.hash_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

        ctk.CTkButton(
            ctrl_row,
            text="Verify Hash",
            width=82,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            command=self._verify_checksum,
        ).pack(side="left")

        self.hash_result_lbl = ctk.CTkLabel(
            self.drawer,
            text="",
            font=ctk.CTkFont(size=10),
            text_color=THEME["text_muted"],
            anchor="w",
        )
        self.hash_result_lbl.pack(fill="x", padx=10, pady=(0, 8))

        self.update_task_data(task)

    def _toggle_details(self) -> None:
        self._expanded = not self._expanded
        if self._expanded:
            self.drawer.pack(fill="x", padx=14, pady=(0, 10))
            self.details_btn.configure(text="▴ Hide")
        else:
            self.drawer.pack_forget()
            self.details_btn.configure(text="▾ Details")

    def _on_task_speed_change(self, label: str) -> None:
        bps = TASK_SPEED_PRESETS.get(label, 0)
        self.on_speed_limit(self.task_id, bps)

    def _verify_checksum(self) -> None:
        target = self._resolve_existing_file(self.save_path)
        if not target:
            self.hash_result_lbl.configure(text="File not found on disk yet.", text_color="#F87171")
            return
        expected = self.hash_entry.get().strip().lower()
        algo = "md5" if len(expected) == 32 else "sha256"
        self.hash_result_lbl.configure(text=f"Computing {algo.upper()}...", text_color="#F59E0B")

        def _set_hash_msg(msg: str, col: str) -> None:
            if self.winfo_exists():
                self.hash_result_lbl.configure(text=msg, text_color=col)

        def _worker():
            try:
                digest = compute_file_hash(target, algo)
                if expected:
                    matched = digest.lower() == expected
                    msg = f"✔ {algo.upper()} MATCH: {digest}" if matched else f"✗ MISMATCH! Actual {algo.upper()}: {digest}"
                    col = "#34D399" if matched else "#F87171"
                else:
                    msg = f"{algo.upper()}: {digest}"
                    col = "#38BDF8"
                self.after(0, lambda: _set_hash_msg(msg, col))
            except Exception as exc:
                err_msg = f"Error: {exc}"
                self.after(0, lambda: _set_hash_msg(err_msg, "#F87171"))

        threading.Thread(target=_worker, daemon=True).start()

    def _draw_segments(self, task: Dict[str, Any]) -> None:
        if not self._expanded:
            return
        segs = task.get("segments") or []
        file_size = task.get("file_size", 0)
        accepts = bool(task.get("accepts_ranges", 0))
        self.range_badge.configure(
            text="✔ Byte-Range Resumable" if accepts else "Single Stream",
            text_color="#34D399" if accepts else "#94A3B8",
        )

        c = self.seg_canvas
        c.delete("all")
        w = max(200, c.winfo_width() or 500)
        h = 18

        if not segs or file_size <= 0:
            pct = max(0.0, min(1.0, task.get("progress", 0.0) / 100.0))
            fill_col = "#10B981" if task.get("status") == "completed" else "#6366F1"
            c.create_rectangle(0, 0, int(w * pct), h, fill=fill_col, outline="")
            self.seg_title_lbl.configure(text="Segment Map")
            return

        active_cnt = sum(1 for s in segs if s.get("status") == "downloading")
        done_cnt = sum(1 for s in segs if s.get("status") == "completed")
        self.seg_title_lbl.configure(
            text=f"Dynamic Segments: {len(segs)} total ({active_cnt} active, {done_cnt} done)"
        )
        for s in segs:
            start = s.get("start", 0)
            end = s.get("end", 0)
            total = max(1, (end - start) + 1)
            dl = s.get("downloaded", 0)
            x0 = int((start / file_size) * w)
            x1 = max(x0 + 2, int(((end + 1) / file_size) * w))
            frac = min(1.0, dl / total)
            fill_x = x0 + int((x1 - x0) * frac)
            color = "#10B981" if s.get("status") == "completed" else ("#EF4444" if s.get("status") == "failed" else "#38BDF8")
            c.create_rectangle(x0, 1, fill_x, h - 1, fill=color, outline="")
            c.create_line(x0, 0, x0, h, fill=THEME["bg_canvas"])

    def update_task_data(self, task: Dict[str, Any]) -> None:
        segs = task.get("segments") or []
        seg_sig = tuple((s.get("index"), s.get("downloaded"), s.get("end"), s.get("status")) for s in segs)
        sig = (
            task.get("status"),
            round(task.get("progress", 0.0), 2),
            task.get("downloaded_bytes", 0),
            task.get("file_size", 0),
            int(task.get("speed", 0.0)),
            task.get("eta", 0),
            task.get("save_path", ""),
            task.get("title", ""),
            task.get("error_message", ""),
            task.get("queue_name", "Main Queue"),
            task.get("accepts_ranges", 0),
            seg_sig,
        )
        if sig == self._last_sig and not self._expanded:
            return
        self._last_sig = sig

        self.save_path = task.get("save_path", self.save_path)
        disp_path = self.save_path if len(self.save_path) <= 80 else "..." + self.save_path[-77:]
        self.path_lbl.configure(text=f"📁 {disp_path}")
        raw_title = task.get("title", task.get("filename", "Download"))
        disp_title = raw_title if len(raw_title) <= 68 else raw_title[:65] + "..."
        self.title_lbl.configure(text=disp_title)

        if task.get("url") and task["url"] != self.url:
            self.url = task["url"]
            clean_url = self.url if len(self.url) <= 75 else self.url[:72] + "..."
            self.url_lbl.configure(text=f"🔗 {clean_url}")

        pct = task.get("progress", 0.0)
        self.progress_bar.set(pct / 100.0)

        status = task.get("status", "queued")
        self.status_badge.configure(
            text=self._format_status_badge(status),
            text_color=self._status_color(status),
        )

        def ensure_action_btn():
            if not self._action_packed:
                self.action_btn.pack(side="left", padx=3, before=self.open_btn)
                self._action_packed = True

        if status == "completed":
            self.progress_bar.configure(progress_color=THEME["mint"])
            if self._action_packed:
                self.action_btn.pack_forget()
                self._action_packed = False
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="")
        elif status == "downloading":
            ensure_action_btn()
            self.progress_bar.configure(progress_color=THEME["accent"])
            self.action_btn.configure(text="⏸ Pause", fg_color=THEME["btn_subtle"])
            self.speed_lbl.configure(text=f"⚡ {format_speed(task.get('speed', 0.0))}")
            self.eta_lbl.configure(text=f"⏳ {format_eta(task.get('eta', 0))} left" if task.get("eta") else "")
        elif status == "queued":
            ensure_action_btn()
            self.progress_bar.configure(progress_color=THEME["accent"])
            self.action_btn.configure(text="⏸ Pause", fg_color=THEME["btn_subtle"])
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Waiting in queue...")
        elif status == "paused":
            ensure_action_btn()
            self.progress_bar.configure(progress_color=THEME["amber"])
            self.action_btn.configure(text="▶ Resume", fg_color=THEME["accent"])
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Paused")
        elif status == "expired":
            ensure_action_btn()
            self.progress_bar.configure(progress_color=THEME["amber"])
            self.action_btn.configure(text="↻ Refresh Link", fg_color=THEME["amber_hover"])
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Link Expired (403/410) — Click Refresh Link")
        elif status == "cancelled":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#64748B")
            self.action_btn.configure(text="↻ Restart", fg_color=THEME["btn_subtle"])
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Cancelled")
        elif status == "error":
            ensure_action_btn()
            self.progress_bar.configure(progress_color=THEME["rose"])
            self.action_btn.configure(text="↻ Retry", fg_color=THEME["rose_hover"])
            self.speed_lbl.configure(text="")
            err = task.get("error_message", "Failed")
            self.eta_lbl.configure(text=err if len(err) < 60 else err[:57] + "...")

        self.size_lbl.configure(text=self._format_size_text(task))
        self._draw_segments(task)

    def _format_status_badge(self, status: str) -> str:
        icons = {
            "queued": "⏳ Queued",
            "downloading": "↓ Downloading",
            "paused": "⏸ Paused",
            "completed": "✔ Completed",
            "expired": "🔑 Expired",
            "error": "❌ Error",
            "cancelled": "✕ Cancelled",
        }
        return icons.get(status, status.capitalize())

    def _status_color(self, status: str) -> str:
        colors = {
            "queued": "#94A3B8",
            "downloading": "#38BDF8",
            "paused": "#F59E0B",
            "completed": "#34D399",
            "expired": "#FBBF24",
            "error": "#F87171",
            "cancelled": "#64748B",
        }
        return colors.get(status, "#94A3B8")

    def _format_size_text(self, task: Dict[str, Any]) -> str:
        dl = format_bytes(task.get("downloaded_bytes", 0))
        total = format_bytes(task.get("file_size", 0))
        pct = task.get("progress", 0.0)
        return f"{dl} of {total} ({pct:.1f}%)" if task.get("file_size") else f"{dl} downloaded"

    def _on_action_click(self) -> None:
        txt = self.action_btn.cget("text")
        if "Refresh" in txt:
            self.on_refresh_url(self.task_id)
        elif "Pause" in txt:
            self.on_pause(self.task_id)
        else:
            self.on_resume(self.task_id)

    def _resolve_existing_file(self, raw_path: Optional[str]) -> Optional[str]:
        if not raw_path:
            return None
        clean = raw_path.strip('"').strip("'")
        if os.path.exists(clean) and os.path.isfile(clean):
            return clean

        stem = re.sub(r"\.f\d+\.[a-zA-Z0-9]+$", "", clean)
        for ext in [".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".ts", ""]:
            cand = stem + ext
            if os.path.exists(cand) and os.path.isfile(cand):
                self.save_path = cand
                return cand

        folder = os.path.dirname(clean)
        base_name = os.path.splitext(os.path.basename(stem))[0]
        if os.path.exists(folder):
            try:
                for entry in os.listdir(folder):
                    if entry.startswith(base_name) and not entry.endswith((".part", ".ytdl", ".novafetch")):
                        full_cand = os.path.join(folder, entry)
                        if os.path.isfile(full_cand):
                            self.save_path = full_cand
                            return full_cand
            except Exception:
                pass
        return None

    def _on_open_file(self) -> None:
        target = self._resolve_existing_file(self.save_path)
        if target:
            try:
                os.startfile(target)
            except Exception:
                subprocess.Popen(["explorer", os.path.normpath(target)])
        else:
            display_path = f'"{self.save_path}"' if self.save_path else '""'
            messagebox.showinfo("NovaFetch", f"File has not completed or path does not exist:\n{display_path}")

    def _on_open_folder(self) -> None:
        target = self._resolve_existing_file(self.save_path) or (self.save_path.strip('"').strip("'") if self.save_path else "")
        folder = os.path.dirname(target) if target else get_default_downloads_folder()
        if target and os.path.exists(target):
            subprocess.Popen(["explorer", "/select,", os.path.normpath(target)])
        elif os.path.exists(folder):
            subprocess.Popen(["explorer", os.path.normpath(folder)])

    def _copy_url(self) -> None:
        if self.url:
            self.clipboard_clear()
            self.clipboard_append(self.url)
            self.url_lbl.configure(text="✓ Copied URL to clipboard!", text_color="#10B981")

            def _restore():
                if self.winfo_exists():
                    self.url_lbl.configure(
                        text=f"🔗 {self.url if len(self.url) <= 85 else self.url[:82] + '...'}",
                        text_color="#38BDF8",
                    )

            self.after(2000, _restore)


class NovaFetchApp(ctk.CTk):
    """Primary NovaFetch Application Window."""

    def __init__(self):
        super().__init__()
        self.title(f"NovaFetch v{__version__} — Advanced Internet Download Manager")
        self.geometry("1120x720")
        self.minsize(880, 560)
        _apply_window_icon(self, is_toplevel=False)

        self.manager = DownloadManager(
            completion_action_handler=lambda q, a: self.after(0, lambda: self._handle_completion_action(q, a))
        )
        self.bridge = BridgeServer(
            manager=self.manager,
            on_focus=lambda: self.after(0, self._show_from_tray),
            on_enqueue=lambda tid: self.after(0, lambda t=tid: self._open_confirmation_popup(t)),
        )
        self.bridge.start()

        self.current_category: Optional[str] = "All"
        self.current_status: Optional[str] = "All"
        self.current_queue: Optional[str] = "All"
        self.search_query: str = ""

        self.clipboard_monitor_enabled = False
        self._last_clipboard_url = ""
        self._tray_icon = None
        self._tray_thread: Optional[threading.Thread] = None
        self._is_quitting = False

        self.cards: Dict[str, DownloadCard] = {}
        self._card_order: List[str] = []

        self._build_ui()
        self.bind("<Control-f>", self._focus_search)
        self.bind("<Control-F>", self._focus_search)
        self.protocol("WM_DELETE_WINDOW", self._on_window_close)

        self.manager.register_global_callback(lambda: self.after(0, self.refresh_task_list))

        self._start_tray()
        self._periodic_refresh()
        self._poll_clipboard()

    def _create_bento_stat_card(
        self,
        parent,
        bg_color: str,
        hover_color: str,
        badge_bg: str,
        icon_text: str,
        label_text: str,
        initial_val: str,
        on_click: Callable[[], None],
    ) -> ctk.CTkLabel:
        """Create one pastel bento quick-stat card matching the NeuroNest dashboard look."""
        card = ctk.CTkFrame(
            parent,
            fg_color=bg_color,
            corner_radius=12,
            height=74,
            cursor="hand2",
        )
        card.pack(side="left", fill="x", expand=True, padx=5)
        card.pack_propagate(False)

        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=12, pady=(10, 2))

        badge = ctk.CTkFrame(top, width=22, height=22, corner_radius=6, fg_color=badge_bg)
        badge.pack(side="left")
        badge.pack_propagate(False)
        badge_lbl = ctk.CTkLabel(badge, text=icon_text, font=ctk.CTkFont(size=11, weight="bold"), text_color="#FFFFFF")
        badge_lbl.place(relx=0.5, rely=0.5, anchor="center")

        title_lbl = ctk.CTkLabel(
            top,
            text=label_text,
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color=THEME["text_dark_muted"],
        )
        title_lbl.pack(side="left", padx=(8, 0))

        val_lbl = ctk.CTkLabel(
            card,
            text=initial_val,
            font=ctk.CTkFont(family="Segoe UI", size=20, weight="bold"),
            text_color=THEME["text_dark"],
            anchor="w",
        )
        val_lbl.pack(fill="x", padx=12, pady=(0, 8))

        def _on_enter(_e):
            card.configure(fg_color=hover_color)

        def _on_leave(_e):
            card.configure(fg_color=bg_color)

        for w in (card, top, badge, badge_lbl, title_lbl, val_lbl):
            w.bind("<Button-1>", lambda _e: on_click())
            w.bind("<Enter>", _on_enter)
            w.bind("<Leave>", _on_leave)

        return val_lbl

    def _build_ui(self) -> None:
        self.configure(fg_color=THEME["bg_canvas"])

        # ── 1. Top Navigation Bar (Brand + Primary Actions) ────────────────────
        top_bar = ctk.CTkFrame(self, fg_color=THEME["bg_topbar"], height=56, corner_radius=0)
        top_bar.pack(fill="x", side="top")
        top_bar.pack_propagate(False)

        # Pack right toolbar FIRST so action buttons never clip on resize
        tool_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        tool_box.pack(side="right", padx=14, pady=10)

        ctk.CTkButton(
            tool_box,
            text="+ Add URL",
            width=100,
            height=32,
            corner_radius=8,
            fg_color=THEME["accent"],
            hover_color=THEME["accent_hover"],
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_add_dialog,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="▶ All",
            width=60,
            height=32,
            corner_radius=8,
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            font=ctk.CTkFont(size=11),
            command=self.manager.resume_all,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="⏸ All",
            width=60,
            height=32,
            corner_radius=8,
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            font=ctk.CTkFont(size=11),
            command=self.manager.pause_all,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="📂",
            width=36,
            height=32,
            corner_radius=8,
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            command=self._open_downloads_folder,
        ).pack(side="left", padx=(3, 0))

        brand_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        brand_box.pack(side="left", padx=16, pady=10)

        logo_path = get_asset_path("novafetch_64.png") or get_asset_path("novafetch.png")
        if logo_path and Image is not None:
            try:
                pil_logo = Image.open(logo_path).convert("RGBA")
                self._brand_logo_img = ctk.CTkImage(light_image=pil_logo, dark_image=pil_logo, size=(28, 28))
                ctk.CTkLabel(brand_box, text="", image=self._brand_logo_img).pack(side="left", padx=(0, 8))
            except Exception:
                pass

        ctk.CTkLabel(
            brand_box,
            text="NOVAFETCH",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color=THEME["text_primary"],
        ).pack(side="left")

        ctk.CTkLabel(
            brand_box,
            text=f" v{__version__} ",
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color="#2A1F42",
            text_color="#C4B5FD",
            corner_radius=6,
        ).pack(side="left", padx=(8, 0))

        if self.bridge.is_bound:
            bridge_text = f"● Bridge {self.bridge.host}:{self.bridge.port}"
            bridge_color = THEME["mint"]
        else:
            bridge_text = f"⚠ Bridge Offline ({self.bridge.port} busy)"
            bridge_color = THEME["amber"]

        self.bridge_badge = ctk.CTkLabel(
            brand_box,
            text=bridge_text + "  [Set ID]",
            font=ctk.CTkFont(size=11),
            text_color=bridge_color,
            cursor="hand2",
        )
        self.bridge_badge.pack(side="left", padx=12)
        self.bridge_badge.bind("<Button-1>", lambda e: self._configure_extension_id())

        ctk.CTkFrame(self, fg_color=THEME["border"], height=1, corner_radius=0).pack(fill="x", side="top")

        # ── 1b. Sub-Toolbar (Speed Gauge, Limiter, Clipboard, Queues) ──────────
        sub_bar = ctk.CTkFrame(self, fg_color=THEME["bg_subbar"], height=38, corner_radius=0)
        sub_bar.pack(fill="x", side="top")
        sub_bar.pack_propagate(False)

        self.speed_gauge = ctk.CTkLabel(
            sub_bar,
            text="⚡ 0 KB/s (0 active)",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=THEME["cyan"],
        )
        self.speed_gauge.pack(side="left", padx=16)

        sub_right = ctk.CTkFrame(sub_bar, fg_color="transparent")
        sub_right.pack(side="right", padx=14, pady=4)

        ctk.CTkLabel(
            sub_right,
            text="Speed Limit:",
            font=ctk.CTkFont(size=11),
            text_color=THEME["text_muted"],
        ).pack(side="left", padx=(0, 6))

        self.global_speed_menu = ctk.CTkOptionMenu(
            sub_right,
            values=list(SPEED_PRESETS.keys()) + ["Custom..."],
            width=112,
            height=26,
            fg_color=THEME["bg_input"],
            button_color=THEME["btn_subtle"],
            button_hover_color=THEME["btn_subtle_hover"],
            font=ctk.CTkFont(size=11),
            command=self._on_global_speed_change,
        )
        self.global_speed_menu.set("Unlimited")
        self.global_speed_menu.pack(side="left", padx=(0, 10))

        self.clip_switch = ctk.CTkSwitch(
            sub_right,
            text="Clipboard",
            font=ctk.CTkFont(size=11),
            width=40,
            progress_color=THEME["accent"],
            command=self._toggle_clipboard_monitor,
        )
        self.clip_switch.pack(side="left", padx=8)

        ctk.CTkButton(
            sub_right,
            text="⏱ Queues",
            width=84,
            height=26,
            corner_radius=7,
            fg_color=THEME["btn_subtle"],
            hover_color=THEME["btn_subtle_hover"],
            font=ctk.CTkFont(size=11),
            command=self._open_queue_scheduler,
        ).pack(side="left", padx=(6, 4))

        installed = is_app_installed()
        self.install_btn = ctk.CTkButton(
            sub_right,
            text="✓ Installed" if installed else "⬇ Install App",
            width=92,
            height=26,
            corner_radius=7,
            fg_color="#152F27" if installed else THEME["btn_subtle"],
            hover_color="#1E4236" if installed else THEME["accent"],
            text_color="#6EE7B7" if installed else THEME["text_primary"],
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._install_or_manage_app,
        )
        self.install_btn.pack(side="left", padx=(2, 0))

        ctk.CTkFrame(self, fg_color=THEME["border"], height=1, corner_radius=0).pack(fill="x", side="top")

        # ── 2. Main Content Split: Scrollable Sidebar + Dashboard Workspace ────
        main_frame = ctk.CTkFrame(self, fg_color="transparent")
        main_frame.pack(fill="both", expand=True)

        sidebar = ctk.CTkScrollableFrame(
            main_frame,
            fg_color=THEME["bg_sidebar"],
            width=210,
            corner_radius=0,
            scrollbar_button_color=THEME["btn_subtle"],
            scrollbar_button_hover_color=THEME["btn_subtle_hover"],
        )
        sidebar.pack(side="left", fill="y")

        ctk.CTkFrame(main_frame, fg_color=THEME["border"], width=1, corner_radius=0).pack(side="left", fill="y")

        ctk.CTkLabel(sidebar, text="SEARCH (CTRL+F)", font=ctk.CTkFont(size=10, weight="bold"), text_color=THEME["text_muted"]).pack(anchor="w", padx=16, pady=(14, 4))

        self.search_entry = ctk.CTkEntry(
            sidebar,
            placeholder_text="Filter downloads...",
            height=32,
            corner_radius=8,
            fg_color=THEME["bg_input"],
            border_color=THEME["border"],
            font=ctk.CTkFont(size=11),
        )
        self.search_entry.pack(fill="x", padx=14, pady=(0, 12))
        self.search_entry.bind("<KeyRelease>", self._on_search_change)

        ctk.CTkLabel(sidebar, text="CATEGORIES", font=ctk.CTkFont(size=10, weight="bold"), text_color=THEME["text_muted"]).pack(anchor="w", padx=16, pady=(0, 4))

        categories = [
            ("All", "📋 All Downloads"),
            ("Video", "🎬 Videos"),
            ("Document", "📁 Documents"),
            ("Program", "💾 Programs"),
            ("Music", "🎵 Music"),
            ("Compressed", "📦 Compressed"),
            ("Torrent", "🧲 Torrents"),
        ]
        self.cat_buttons = {}
        for cat_key, cat_label in categories:
            btn = ctk.CTkButton(
                sidebar,
                text=cat_label,
                anchor="w",
                height=30,
                corner_radius=8,
                fg_color=THEME["sidebar_active"] if cat_key == "All" else "transparent",
                hover_color=THEME["sidebar_hover"],
                text_color=THEME["text_primary"] if cat_key == "All" else THEME["text_secondary"],
                font=ctk.CTkFont(size=12, weight="bold" if cat_key == "All" else "normal"),
                command=lambda k=cat_key: self._set_category(k),
            )
            btn.pack(fill="x", padx=10, pady=2)
            self.cat_buttons[cat_key] = btn

        ctk.CTkLabel(sidebar, text="STATUS", font=ctk.CTkFont(size=10, weight="bold"), text_color=THEME["text_muted"]).pack(anchor="w", padx=16, pady=(14, 4))

        statuses = [
            ("All", "All Status"),
            ("downloading", "↓ Downloading"),
            ("completed", "✔ Completed"),
            ("paused", "⏸ Paused"),
            ("expired", "🔑 Expired"),
            ("error", "❌ Failed"),
        ]
        self.status_buttons = {}
        for st_key, st_label in statuses:
            btn = ctk.CTkButton(
                sidebar,
                text=st_label,
                anchor="w",
                height=26,
                corner_radius=7,
                fg_color=THEME["sidebar_active"] if st_key == "All" else "transparent",
                hover_color=THEME["sidebar_hover"],
                text_color=THEME["text_primary"] if st_key == "All" else THEME["text_muted"],
                font=ctk.CTkFont(size=11),
                command=lambda k=st_key: self._set_status(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            self.status_buttons[st_key] = btn

        ctk.CTkLabel(sidebar, text="QUEUES", font=ctk.CTkFont(size=10, weight="bold"), text_color=THEME["text_muted"]).pack(anchor="w", padx=16, pady=(14, 4))
        self.queue_buttons = {}
        for q_key in ["All", "Main Queue", "Synchronization / Night Queue"]:
            btn = ctk.CTkButton(
                sidebar,
                text="All Queues" if q_key == "All" else ("⏱ Night Queue" if "Night" in q_key else "▶ Main Queue"),
                anchor="w",
                height=26,
                corner_radius=7,
                fg_color=THEME["sidebar_active"] if q_key == "All" else "transparent",
                hover_color=THEME["sidebar_hover"],
                text_color=THEME["text_primary"] if q_key == "All" else THEME["text_muted"],
                font=ctk.CTkFont(size=11),
                command=lambda k=q_key: self._set_queue(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            self.queue_buttons[q_key] = btn

        list_container = ctk.CTkFrame(main_frame, fg_color="transparent")
        list_container.pack(side="left", fill="both", expand=True, padx=14, pady=12)

        # ── 2a. Dark Cinematic Command Banner ──────────────────────────────────
        hero_banner = ctk.CTkFrame(
            list_container,
            fg_color=THEME["bg_hero"],
            corner_radius=14,
            border_width=1,
            border_color=THEME["border"],
            height=82,
        )
        hero_banner.pack(fill="x", pady=(0, 10))
        hero_banner.pack_propagate(False)

        hero_chips = ctk.CTkFrame(hero_banner, fg_color="transparent")
        hero_chips.pack(side="right", padx=16)

        for chip_txt, chip_bg, chip_fg in [
            ("⚡ Multi-Segment", "#1D2C44", "#7DD3FC"),
            ("🎬 Stream Grabber", "#2A1F42", "#C4B5FD"),
            ("🛡 Hash Verify", "#152F27", "#6EE7B7"),
        ]:
            ctk.CTkLabel(
                hero_chips,
                text=f" {chip_txt} ",
                font=ctk.CTkFont(size=10, weight="bold"),
                fg_color=chip_bg,
                text_color=chip_fg,
                corner_radius=8,
                height=26,
            ).pack(side="left", padx=4)

        hero_text = ctk.CTkFrame(hero_banner, fg_color="transparent")
        hero_text.pack(side="left", fill="both", expand=True, padx=18, pady=14)

        ctk.CTkLabel(
            hero_text,
            text="NovaFetch Command Center",
            font=ctk.CTkFont(family="Segoe UI", size=16, weight="bold"),
            text_color=THEME["text_primary"],
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            hero_text,
            text="Dynamic work-stealing segments, HLS stream capture & smart queues.",
            font=ctk.CTkFont(size=11),
            text_color=THEME["text_muted"],
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        # ── 2b. Colourful Pastel Bento Quick-Stats Bar ─────────────────────────
        bento_row = ctk.CTkFrame(list_container, fg_color="transparent")
        bento_row.pack(fill="x", pady=(0, 10))

        self.stat_speed_lbl = self._create_bento_stat_card(
            bento_row,
            bg_color=THEME["bento_blue"],
            hover_color=THEME["bento_blue_hover"],
            badge_bg="#2563EB",
            icon_text="⚡",
            label_text="LIVE SPEED",
            initial_val="0 KB/s",
            on_click=lambda: self._set_status("All"),
        )
        self.stat_active_lbl = self._create_bento_stat_card(
            bento_row,
            bg_color=THEME["bento_mint"],
            hover_color=THEME["bento_mint_hover"],
            badge_bg="#059669",
            icon_text="▶",
            label_text="ACTIVE NOW",
            initial_val="0",
            on_click=lambda: self._set_status("downloading"),
        )
        self.stat_done_lbl = self._create_bento_stat_card(
            bento_row,
            bg_color=THEME["bento_amber"],
            hover_color=THEME["bento_amber_hover"],
            badge_bg="#D97706",
            icon_text="✔",
            label_text="COMPLETED",
            initial_val="0",
            on_click=lambda: self._set_status("completed"),
        )
        self.stat_total_lbl = self._create_bento_stat_card(
            bento_row,
            bg_color=THEME["bento_lavender"],
            hover_color=THEME["bento_lavender_hover"],
            badge_bg="#7C3AED",
            icon_text="📦",
            label_text="TOTAL TASKS",
            initial_val="0",
            on_click=lambda: self._set_status("All"),
        )

        # ── 2c. Downloads List Header + Scroll Area ────────────────────────────
        list_header = ctk.CTkFrame(list_container, fg_color="transparent", height=30)
        list_header.pack(fill="x", pady=(0, 6))

        self.list_title = ctk.CTkLabel(
            list_header,
            text="All Downloads",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color=THEME["text_primary"],
        )
        self.list_title.pack(side="left")

        ctk.CTkButton(
            list_header,
            text="Clear Completed",
            width=112,
            height=26,
            corner_radius=7,
            fg_color="transparent",
            text_color=THEME["text_muted"],
            hover_color=THEME["btn_subtle"],
            font=ctk.CTkFont(size=11),
            command=self._clear_completed,
        ).pack(side="right")

        self.scroll_area = ctk.CTkScrollableFrame(
            list_container,
            fg_color=THEME["bg_list"],
            border_width=1,
            border_color=THEME["border"],
            corner_radius=12,
        )
        self.scroll_area.pack(fill="both", expand=True)

        self.empty_lbl = ctk.CTkLabel(
            self.scroll_area,
            text="No downloads found in this view.\nClick '+ Add URL' or use the Chrome/Edge Extension to capture streams and files.",
            font=ctk.CTkFont(size=13),
            text_color=THEME["text_muted"],
            justify="center",
        )
        self.empty_lbl.pack(pady=90)

    def _focus_search(self, event=None) -> None:
        self.search_entry.focus_set()

    def _on_global_speed_change(self, choice: str) -> None:
        if choice == "Custom...":
            dlg = ctk.CTkInputDialog(text="Enter global speed limit in KB/s (0 = Unlimited):", title="Global Speed Limiter")
            val = dlg.get_input()
            if val is not None and val.strip().isdigit():
                self.manager.set_global_speed_limit(int(val.strip()) * 1024)
            return
        bps = SPEED_PRESETS.get(choice, 0)
        self.manager.set_global_speed_limit(bps)

    def _on_task_speed_limit(self, task_id: str, bps: int) -> None:
        self.manager.set_task_speed_limit(task_id, bps)

    def _on_refresh_expired_url(self, task_id: str) -> None:
        dlg = ctk.CTkInputDialog(
            text="Paste the refreshed stream/CDN URL from your browser:",
            title="Refresh Expired Link",
        )
        new_url = dlg.get_input()
        if new_url and new_url.strip().startswith(("http://", "https://")):
            self.manager.refresh_task_url(task_id, new_url.strip())
            self.refresh_task_list()
        elif new_url is not None:
            messagebox.showwarning("NovaFetch", "Please enter a valid http:// or https:// URL.")

    def _toggle_clipboard_monitor(self) -> None:
        self.clipboard_monitor_enabled = bool(self.clip_switch.get())
        if self.clipboard_monitor_enabled:
            try:
                self._last_clipboard_url = self.clipboard_get().strip()
            except Exception:
                self._last_clipboard_url = ""

    def _poll_clipboard(self) -> None:
        if self._is_quitting:
            return
        if self.clipboard_monitor_enabled:
            try:
                clip = self.clipboard_get().strip()
                if clip != self._last_clipboard_url and CLIPBOARD_DOWNLOAD_RE.match(clip):
                    self._last_clipboard_url = clip
                    self.deiconify()
                    self.lift()
                    self._open_add_dialog(initial_url=clip)
            except Exception:
                pass
        self.after(1200, self._poll_clipboard)

    def _open_queue_scheduler(self) -> None:
        QueueSchedulerDialog(self, self.manager)

    def _install_or_manage_app(self) -> None:
        if is_app_installed():
            choice = messagebox.askyesno(
                "NovaFetch Windows Installation",
                f"NovaFetch is installed for your user account:\n{get_default_install_dir()}\n\nClick YES to update/refresh Start Menu & Desktop shortcuts, or NO to keep as-is.",
            )
            if not choice:
                return
        res = install_app()
        if res.get("ok"):
            self.install_btn.configure(
                text="✓ Installed",
                fg_color="#152F27",
                hover_color="#1E4236",
                text_color="#6EE7B7",
            )
            messagebox.showinfo(
                "NovaFetch Installed",
                f"NovaFetch is now registered as an installed Windows app!\n\nFolder: {res.get('install_dir')}\n• Start Menu shortcut created\n• Desktop shortcut created\n• Registered in Settings → Apps → Installed apps",
            )
        else:
            messagebox.showerror("NovaFetch Install", f"Installation failed:\n{res.get('error', 'Unknown error')}")

    def _configure_extension_id(self) -> None:
        dlg = ctk.CTkInputDialog(
            text="Paste Chrome/Edge 32-char Extension ID (from chrome://extensions):",
            title="Pair Browser Extension",
        )
        ext_id = dlg.get_input()
        if ext_id is None or not ext_id.strip():
            return
        res = ensure_native_host_registered(extension_id=ext_id.strip())
        if res.get("ok"):
            messagebox.showinfo(
                "NovaFetch",
                f"Extension paired successfully!\n\nManifest: {res.get('manifest_path')}",
            )
        else:
            messagebox.showerror(
                "NovaFetch",
                f"Failed to pair Extension ID:\n{res.get('error')}",
            )

    def _open_confirmation_popup(self, task_id: str) -> None:
        if self._is_quitting:
            return
        try:
            DownloadConfirmationPopup(self, self.manager, task_id)
        except Exception:
            pass

    def _open_add_dialog(self, initial_url: str = "") -> None:
        AddDownloadDialog(
            self,
            on_add=self._handle_add_download,
            initial_url=initial_url,
            queue_names=self.manager.get_queue_names(),
        )

    def _handle_add_download(self, data: Dict[str, Any]) -> None:
        self.manager.enqueue(
            url=data["url"],
            filename=data.get("filename"),
            save_folder=data.get("save_folder"),
            num_connections=data.get("connections", 4),
            format_id=data.get("format_id"),
            queue_name=data.get("queue_name", "Main Queue"),
        )
        self.refresh_task_list()

    def _set_category(self, cat: str) -> None:
        self.current_category = cat
        for k, btn in self.cat_buttons.items():
            active = k == cat
            btn.configure(
                fg_color=THEME["sidebar_active"] if active else "transparent",
                text_color=THEME["text_primary"] if active else THEME["text_secondary"],
                font=ctk.CTkFont(size=12, weight="bold" if active else "normal"),
            )
        self.list_title.configure(text=f"{cat} Downloads" if cat != "All" else "All Downloads")
        self.refresh_task_list()

    def _set_status(self, status: str) -> None:
        self.current_status = status
        for k, btn in self.status_buttons.items():
            active = k == status
            btn.configure(
                fg_color=THEME["sidebar_active"] if active else "transparent",
                text_color=THEME["text_primary"] if active else THEME["text_muted"],
            )
        self.refresh_task_list()

    def _set_queue(self, qname: str) -> None:
        self.current_queue = qname
        for k, btn in self.queue_buttons.items():
            active = k == qname
            btn.configure(
                fg_color=THEME["sidebar_active"] if active else "transparent",
                text_color=THEME["text_primary"] if active else THEME["text_muted"],
            )
        self.refresh_task_list()

    def _on_search_change(self, event=None) -> None:
        self.search_query = self.search_entry.get().strip()
        self.refresh_task_list()

    def _open_downloads_folder(self) -> None:
        folder = get_default_downloads_folder()
        if os.path.exists(folder):
            os.startfile(folder)

    def _clear_completed(self) -> None:
        self.manager.storage.clear_completed()
        self.refresh_task_list()

    def refresh_task_list(self) -> None:
        if self._is_quitting:
            return
        tasks = self.manager.get_live_tasks(
            status=self.current_status,
            category=self.current_category,
            query=self.search_query,
            queue_name=self.current_queue,
        )

        existing_ids = set(self.cards.keys())
        current_ids = {t["id"] for t in tasks}

        for tid in (existing_ids - current_ids):
            card = self.cards.pop(tid)
            card.destroy()

        if not tasks:
            self.empty_lbl.pack(pady=120)
        else:
            self.empty_lbl.pack_forget()

        desired_order = [t["id"] for t in tasks]
        needs_repack = desired_order != [tid for tid in self._card_order if tid in current_ids]

        for t in tasks:
            tid = t["id"]
            if tid in self.cards:
                self.cards[tid].update_task_data(t)
            else:
                card = DownloadCard(
                    self.scroll_area,
                    task=t,
                    on_pause=self.manager.pause,
                    on_resume=self.manager.resume,
                    on_delete=self._delete_task,
                    on_speed_limit=self._on_task_speed_limit,
                    on_refresh_url=self._on_refresh_expired_url,
                )
                self.cards[tid] = card
                needs_repack = True

        if needs_repack and tasks:
            for tid in desired_order:
                self.cards[tid].pack_forget()
            for tid in desired_order:
                self.cards[tid].pack(fill="x", padx=10, pady=6)
            self._card_order = desired_order

        # Compute stats from full live list (lightweight in-memory merge)
        all_tasks = (
            tasks
            if (self.current_status == "All" and self.current_category == "All" and self.current_queue == "All" and not self.search_query)
            else self.manager.get_live_tasks()
        )
        stats = self.manager.get_stats(all_tasks)
        speed_str = format_speed(stats["total_speed"])
        self.speed_gauge.configure(text=f"⚡ {speed_str} ({stats['active']} active)")

        if hasattr(self, "stat_speed_lbl"):
            self.stat_speed_lbl.configure(text=speed_str)
            self.stat_active_lbl.configure(text=str(stats["active"]))
            self.stat_done_lbl.configure(text=str(stats["completed"]))
            self.stat_total_lbl.configure(text=str(stats["total_tasks"]))

        if self._tray_icon is not None:
            self._tray_icon.title = f"NovaFetch v{__version__} — {stats['active']} active ({speed_str})"

    def _delete_task(self, task_id: str) -> None:
        self.manager.delete(task_id, delete_file=False)
        self.refresh_task_list()

    def _periodic_refresh(self) -> None:
        if self._is_quitting:
            return
        try:
            self.refresh_task_list()
        except Exception:
            pass
        self.after(500, self._periodic_refresh)

    def _handle_completion_action(self, queue_name: str, action: str) -> None:
        if action == "Exit NovaFetch":
            self._quit_app()
        elif action == "Sleep PC" and sys.platform == "win32":
            try:
                ctypes.windll.powrprof.SetSuspendState(0, 1, 0)
            except Exception:
                pass

    # ── System Tray Lifecycle ─────────────────────────────────────────────────

    def _start_tray(self) -> None:
        if pystray is None:
            return
        icon_img = _create_tray_image()
        if icon_img is None:
            return

        menu = pystray.Menu(
            pystray.MenuItem("Show NovaFetch", lambda icon, item: self.after(0, self._show_from_tray), default=True),
            pystray.MenuItem("Pause All", lambda icon, item: self.manager.pause_all()),
            pystray.MenuItem("Resume All", lambda icon, item: self.manager.resume_all()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda icon, item: self.after(0, self._quit_app)),
        )
        self._tray_icon = pystray.Icon("NovaFetch", icon_img, f"NovaFetch v{__version__}", menu)
        self._tray_thread = threading.Thread(target=self._tray_icon.run, daemon=True)
        self._tray_thread.start()

    def _show_from_tray(self) -> None:
        self.deiconify()
        try:
            if self.state() == "iconic":
                self.state("normal")
        except Exception:
            pass
        self.lift()
        self.attributes("-topmost", True)
        self.after(120, lambda: not self._is_quitting and self.attributes("-topmost", False))
        self.focus_force()

    def _on_window_close(self) -> None:
        if self._tray_icon is not None:
            self.withdraw()
        else:
            self._quit_app()

    def _quit_app(self) -> None:
        if self._is_quitting:
            return
        self._is_quitting = True
        try:
            if self._tray_icon is not None:
                self._tray_icon.visible = False
                self._tray_icon.stop()
                if self._tray_thread is not None and self._tray_thread.is_alive():
                    self._tray_thread.join(timeout=0.35)
        except Exception:
            pass
        try:
            self.manager.shutdown()
        except Exception:
            pass
        try:
            self.bridge.stop()
        except Exception:
            pass
        super().destroy()

    def destroy(self):
        self._quit_app()
