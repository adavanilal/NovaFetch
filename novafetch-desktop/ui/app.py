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
    from engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_default_downloads_folder,
        compute_file_hash,
    )
except ImportError:
    from ..engine import __version__
    from ..engine.manager import DownloadManager
    from ..engine.listener import BridgeServer
    from ..engine.native_host_setup import ensure_native_host_registered
    from ..engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_default_downloads_folder,
        compute_file_hash,
    )

from .add_dialog import AddDownloadDialog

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
    r"^https?://.+(\.(zip|rar|7z|tar|gz|exe|msi|iso|mp4|mkv|webm|mp3|m4a|pdf|m3u8|mpd)(\?.*)?|(youtube\.com/watch|youtu\.be/|vimeo\.com/))",
    re.IGNORECASE,
)


def _create_tray_image():
    if Image is None or ImageDraw is None:
        return None
    img = Image.new("RGBA", (64, 64), (15, 19, 29, 255))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, 60, 60], radius=14, fill=(79, 70, 229, 255))
    # Stylized lightning bolt / arrow
    draw.polygon([(36, 12), (20, 34), (31, 34), (27, 52), (44, 28), (33, 28)], fill=(255, 255, 255, 255))
    return img


class QueueSchedulerDialog(ctk.CTkToplevel):
    """Modal for configuring Main Queue and Synchronization / Night Queue."""

    def __init__(self, parent, manager: DownloadManager):
        super().__init__(parent)
        self.manager = manager
        self.title("Queue Scheduler & Actions — NovaFetch")
        self.geometry("560x430")
        self.resizable(False, False)
        self.configure(fg_color="#131722")
        self.grab_set()

        self._rows: Dict[str, Dict[str, Any]] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        header = ctk.CTkFrame(self, fg_color="#1E2333", corner_radius=0, height=52)
        header.pack(fill="x")
        header.pack_propagate(False)
        ctk.CTkLabel(
            header,
            text="Multi-Queue Scheduler & Post-Queue Actions",
            font=ctk.CTkFont(size=15, weight="bold"),
            text_color="#F8FAFC",
        ).pack(side="left", padx=18, pady=12)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=14)

        for qname in self.manager.get_queue_names():
            cfg = self.manager.get_queue_config(qname)
            card = ctk.CTkFrame(body, fg_color="#181D2D", corner_radius=10, border_width=1, border_color="#242C42")
            card.pack(fill="x", pady=6)

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 6))

            state_txt = "● Running" if cfg.get("active") else "○ Stopped"
            state_col = "#10B981" if cfg.get("active") else "#94A3B8"
            ctk.CTkLabel(
                top,
                text=qname,
                font=ctk.CTkFont(size=13, weight="bold"),
                text_color="#F8FAFC",
            ).pack(side="left")
            status_lbl = ctk.CTkLabel(top, text=state_txt, font=ctk.CTkFont(size=11, weight="bold"), text_color=state_col)
            status_lbl.pack(side="left", padx=10)

            ctk.CTkButton(
                top,
                text="Stop Queue",
                width=85,
                height=26,
                fg_color="#334155",
                hover_color="#475569",
                font=ctk.CTkFont(size=11),
                command=lambda q=qname: self._toggle_queue(q, False),
            ).pack(side="right", padx=3)

            ctk.CTkButton(
                top,
                text="Start Queue",
                width=88,
                height=26,
                fg_color="#059669",
                hover_color="#047857",
                font=ctk.CTkFont(size=11, weight="bold"),
                command=lambda q=qname: self._toggle_queue(q, True),
            ).pack(side="right", padx=3)

            opts = ctk.CTkFrame(card, fg_color="transparent")
            opts.pack(fill="x", padx=14, pady=(2, 12))

            ctk.CTkLabel(opts, text="Concurrency:", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left")
            conc_menu = ctk.CTkOptionMenu(
                opts,
                values=["1", "2", "3", "4", "5"],
                width=58,
                height=26,
                fg_color="#1E2333",
                button_color="#334155",
            )
            conc_menu.set(str(cfg.get("max_concurrent", 3)))
            conc_menu.pack(side="left", padx=(4, 12))

            ctk.CTkLabel(opts, text="Start:", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left")
            start_entry = ctk.CTkEntry(opts, width=56, height=26, placeholder_text="HH:MM", fg_color="#1E2333")
            if cfg.get("start_time"):
                start_entry.insert(0, cfg["start_time"])
            start_entry.pack(side="left", padx=(4, 8))

            ctk.CTkLabel(opts, text="Stop:", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left")
            stop_entry = ctk.CTkEntry(opts, width=56, height=26, placeholder_text="HH:MM", fg_color="#1E2333")
            if cfg.get("stop_time"):
                stop_entry.insert(0, cfg["stop_time"])
            stop_entry.pack(side="left", padx=(4, 10))

            action_menu = ctk.CTkOptionMenu(
                opts,
                values=["Do Nothing", "Exit NovaFetch", "Sleep PC"],
                width=125,
                height=26,
                fg_color="#1E2333",
                button_color="#334155",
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

        footer = ctk.CTkFrame(self, fg_color="#1E2333", corner_radius=0, height=54)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)

        ctk.CTkButton(
            footer,
            text="Close",
            width=85,
            height=32,
            fg_color="transparent",
            border_width=1,
            border_color="#475569",
            command=self.destroy,
        ).pack(side="right", padx=(8, 18), pady=11)

        ctk.CTkButton(
            footer,
            text="Save Schedule Settings",
            width=165,
            height=32,
            fg_color="#4F46E5",
            hover_color="#4338CA",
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
        super().__init__(parent, fg_color="#181D2D", corner_radius=10, border_width=1, border_color="#242C42")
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
        top_row.pack(fill="x", padx=14, pady=(10, 4))

        is_video = bool(task.get("is_video", 0))
        cat = task.get("category", "Other")
        icon_str = "🎬" if is_video or cat == "Video" else (
            "🎵" if cat == "Music" else (
                "📦" if cat == "Compressed" else (
                    "💾" if cat == "Program" else (
                        "📁" if cat == "Document" else "📄"
                    )
                )
            )
        )

        ctk.CTkLabel(top_row, text=icon_str, font=ctk.CTkFont(size=20)).pack(side="left", padx=(0, 10))

        title_box = ctk.CTkFrame(top_row, fg_color="transparent")
        title_box.pack(side="left", fill="x", expand=True)

        self.title_lbl = ctk.CTkLabel(
            title_box,
            text=task.get("title", task.get("filename", "Download")),
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
            text_color="#F8FAFC",
            anchor="w",
        )
        self.title_lbl.pack(anchor="w")

        self.path_lbl = ctk.CTkLabel(
            title_box,
            text=f"📁 {self.save_path}",
            font=ctk.CTkFont(size=10),
            text_color="#64748B",
            anchor="w",
        )
        self.path_lbl.pack(anchor="w")

        clean_url_display = self.url if len(self.url) <= 85 else self.url[:82] + "..."
        self.url_lbl = ctk.CTkLabel(
            title_box,
            text=f"🔗 {clean_url_display}",
            font=ctk.CTkFont(size=10),
            text_color="#38BDF8",
            anchor="w",
            cursor="hand2",
        )
        self.url_lbl.pack(anchor="w")
        self.url_lbl.bind("<Button-1>", lambda e: self._copy_url())

        self.btn_box = ctk.CTkFrame(top_row, fg_color="transparent")
        self.btn_box.pack(side="right")

        self.action_btn = ctk.CTkButton(
            self.btn_box,
            text="⏸ Pause",
            width=105,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#334155",
            hover_color="#475569",
            command=self._on_action_click,
        )
        self.action_btn.pack(side="left", padx=3)

        self.open_btn = ctk.CTkButton(
            self.btn_box,
            text="Open",
            width=52,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._on_open_file,
        )
        self.open_btn.pack(side="left", padx=3)

        self.folder_btn = ctk.CTkButton(
            self.btn_box,
            text="📂",
            width=30,
            height=28,
            font=ctk.CTkFont(size=12),
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._on_open_folder,
        )
        self.folder_btn.pack(side="left", padx=3)

        self.details_btn = ctk.CTkButton(
            self.btn_box,
            text="▾ Details",
            width=66,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._toggle_details,
        )
        self.details_btn.pack(side="left", padx=3)

        self.del_btn = ctk.CTkButton(
            self.btn_box,
            text="✕",
            width=28,
            height=28,
            font=ctk.CTkFont(size=12),
            fg_color="transparent",
            text_color="#94A3B8",
            hover_color="#EF4444",
            command=lambda: self.on_delete(self.task_id),
        )
        self.del_btn.pack(side="left", padx=2)

        self.progress_bar = ctk.CTkProgressBar(
            self,
            height=8,
            corner_radius=4,
            fg_color="#242C42",
            progress_color="#6366F1",
        )
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 4))
        self.progress_bar.set(task.get("progress", 0.0) / 100.0)

        bot_row = ctk.CTkFrame(self, fg_color="transparent")
        bot_row.pack(fill="x", padx=14, pady=(0, 10))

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
            text_color="#94A3B8",
        )
        self.size_lbl.pack(side="left", padx=(0, 10))

        self.speed_lbl = ctk.CTkLabel(
            bot_row,
            text="",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#38BDF8",
        )
        self.speed_lbl.pack(side="left", padx=(0, 10))

        self.eta_lbl = ctk.CTkLabel(
            bot_row,
            text="",
            font=ctk.CTkFont(size=11),
            text_color="#CBD5E1",
        )
        self.eta_lbl.pack(side="left")

        method_str = "🎬 Stream Extractor" if is_video else f"⚡ {task.get('connections', 4)} segs"
        qname = task.get("queue_name", "Main Queue")
        self.method_lbl = ctk.CTkLabel(
            bot_row,
            text=f"{qname} • {method_str}",
            font=ctk.CTkFont(size=10),
            text_color="#64748B",
        )
        self.method_lbl.pack(side="right")

        # ── Expandable IDM Drawer (hidden by default) ─────────────────────────
        self.drawer = ctk.CTkFrame(self, fg_color="#121624", corner_radius=8)

        seg_hdr = ctk.CTkFrame(self.drawer, fg_color="transparent")
        seg_hdr.pack(fill="x", padx=10, pady=(8, 4))

        self.seg_title_lbl = ctk.CTkLabel(
            seg_hdr,
            text="Multi-Segment Allocation",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#CBD5E1",
        )
        self.seg_title_lbl.pack(side="left")

        self.range_badge = ctk.CTkLabel(
            seg_hdr,
            text="Single Stream",
            font=ctk.CTkFont(size=10, weight="bold"),
            text_color="#94A3B8",
        )
        self.range_badge.pack(side="right")

        self.seg_canvas = tk.Canvas(
            self.drawer,
            height=18,
            bg="#1E2333",
            highlightthickness=1,
            highlightbackground="#2E3754",
        )
        self.seg_canvas.pack(fill="x", padx=10, pady=(0, 8))

        ctrl_row = ctk.CTkFrame(self.drawer, fg_color="transparent")
        ctrl_row.pack(fill="x", padx=10, pady=(0, 8))

        ctk.CTkLabel(ctrl_row, text="Task Speed Limit:", font=ctk.CTkFont(size=11), text_color="#94A3B8").pack(side="left", padx=(0, 6))
        self.task_speed_menu = ctk.CTkOptionMenu(
            ctrl_row,
            values=list(TASK_SPEED_PRESETS.keys()),
            width=135,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#1E2333",
            button_color="#334155",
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
            fg_color="#1E2333",
            border_color="#334155",
        )
        self.hash_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))

        ctk.CTkButton(
            ctrl_row,
            text="Verify Hash",
            width=82,
            height=24,
            font=ctk.CTkFont(size=11),
            fg_color="#334155",
            hover_color="#475569",
            command=self._verify_checksum,
        ).pack(side="left")

        self.hash_result_lbl = ctk.CTkLabel(
            self.drawer,
            text="",
            font=ctk.CTkFont(size=10),
            text_color="#94A3B8",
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
                self.after(0, lambda: self.hash_result_lbl.configure(text=msg, text_color=col))
            except Exception as exc:
                self.after(0, lambda: self.hash_result_lbl.configure(text=f"Error: {exc}", text_color="#F87171"))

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
            c.create_line(x0, 0, x0, h, fill="#0F131D")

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
        self.path_lbl.configure(text=f"📁 {self.save_path}")
        self.title_lbl.configure(text=task.get("title", task.get("filename", "Download")))

        if task.get("url") and task["url"] != self.url:
            self.url = task["url"]
            clean_url = self.url if len(self.url) <= 85 else self.url[:82] + "..."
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
            self.progress_bar.configure(progress_color="#10B981")
            if self._action_packed:
                self.action_btn.pack_forget()
                self._action_packed = False
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="")
        elif status == "downloading":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#6366F1")
            self.action_btn.configure(text="⏸ Pause", fg_color="#334155")
            self.speed_lbl.configure(text=f"⚡ {format_speed(task.get('speed', 0.0))}")
            self.eta_lbl.configure(text=f"⏳ {format_eta(task.get('eta', 0))} left" if task.get("eta") else "")
        elif status == "queued":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#6366F1")
            self.action_btn.configure(text="⏸ Pause", fg_color="#334155")
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Waiting in queue...")
        elif status == "paused":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#F59E0B")
            self.action_btn.configure(text="▶ Resume", fg_color="#4F46E5")
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Paused")
        elif status == "expired":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#F59E0B")
            self.action_btn.configure(text="↻ Refresh Link", fg_color="#D97706")
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Link Expired (403/410) — Click Refresh Link")
        elif status == "cancelled":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#64748B")
            self.action_btn.configure(text="↻ Restart", fg_color="#334155")
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Cancelled")
        elif status == "error":
            ensure_action_btn()
            self.progress_bar.configure(progress_color="#EF4444")
            self.action_btn.configure(text="↻ Retry", fg_color="#DC2626")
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
            self.after(2000, lambda: self.url_lbl.configure(
                text=f"🔗 {self.url if len(self.url) <= 85 else self.url[:82] + '...'}",
                text_color="#38BDF8",
            ))


class NovaFetchApp(ctk.CTk):
    """Primary NovaFetch Application Window."""

    def __init__(self):
        super().__init__()
        self.title(f"NovaFetch v{__version__} — Advanced Internet Download Manager")
        self.geometry("1180x740")
        self.minsize(920, 560)

        self.manager = DownloadManager(
            completion_action_handler=lambda q, a: self.after(0, lambda: self._handle_completion_action(q, a))
        )
        self.bridge = BridgeServer(manager=self.manager)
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

    def _build_ui(self) -> None:
        self.configure(fg_color="#0F131D")

        # ── 1. Top Navigation Bar ──────────────────────────────────────────────
        top_bar = ctk.CTkFrame(self, fg_color="#151A29", height=64, corner_radius=0)
        top_bar.pack(fill="x", side="top")
        top_bar.pack_propagate(False)

        brand_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        brand_box.pack(side="left", padx=16, pady=10)

        ctk.CTkLabel(
            brand_box,
            text=f"⚡ NOVAFETCH v{__version__}",
            font=ctk.CTkFont(family="Segoe UI", size=17, weight="bold"),
            text_color="#6366F1",
        ).pack(side="left")

        if self.bridge.is_bound:
            bridge_text = f"  ● Extension Bridge: {self.bridge.host}:{self.bridge.port}"
            bridge_color = "#10B981"
        else:
            bridge_text = f"  ⚠ Bridge Offline (port {self.bridge.port} busy)"
            bridge_color = "#F59E0B"

        self.bridge_badge = ctk.CTkLabel(
            brand_box,
            text=bridge_text + "  [Set ID]",
            font=ctk.CTkFont(size=11),
            text_color=bridge_color,
            cursor="hand2",
        )
        self.bridge_badge.pack(side="left", padx=8)
        self.bridge_badge.bind("<Button-1>", lambda e: self._configure_extension_id())

        tool_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        tool_box.pack(side="right", padx=14, pady=12)

        self.speed_gauge = ctk.CTkLabel(
            tool_box,
            text="⚡ 0 KB/s",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#38BDF8",
        )
        self.speed_gauge.pack(side="left", padx=(0, 12))

        self.global_speed_menu = ctk.CTkOptionMenu(
            tool_box,
            values=list(SPEED_PRESETS.keys()) + ["Custom..."],
            width=112,
            height=30,
            fg_color="#1E293B",
            button_color="#334155",
            font=ctk.CTkFont(size=11),
            command=self._on_global_speed_change,
        )
        self.global_speed_menu.set("Unlimited")
        self.global_speed_menu.pack(side="left", padx=4)

        self.clip_switch = ctk.CTkSwitch(
            tool_box,
            text="Clipboard",
            font=ctk.CTkFont(size=11),
            width=40,
            command=self._toggle_clipboard_monitor,
        )
        self.clip_switch.pack(side="left", padx=8)

        ctk.CTkButton(
            tool_box,
            text="⏱ Queues",
            width=84,
            height=32,
            fg_color="#1E293B",
            hover_color="#334155",
            font=ctk.CTkFont(size=11),
            command=self._open_queue_scheduler,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="+ Add URL",
            width=96,
            height=32,
            fg_color="#4F46E5",
            hover_color="#4338CA",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_add_dialog,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="▶ All",
            width=58,
            height=32,
            fg_color="#1E293B",
            hover_color="#334155",
            font=ctk.CTkFont(size=11),
            command=self.manager.resume_all,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="⏸ All",
            width=58,
            height=32,
            fg_color="#1E293B",
            hover_color="#334155",
            font=ctk.CTkFont(size=11),
            command=self.manager.pause_all,
        ).pack(side="left", padx=3)

        ctk.CTkButton(
            tool_box,
            text="📂",
            width=34,
            height=32,
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._open_downloads_folder,
        ).pack(side="left", padx=3)

        # ── 2. Main Content Split: Sidebar + List ──────────────────────────────
        main_frame = ctk.CTkFrame(self, fg_color="transparent")
        main_frame.pack(fill="both", expand=True)

        sidebar = ctk.CTkFrame(main_frame, fg_color="#131722", width=220, corner_radius=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        ctk.CTkLabel(sidebar, text="SEARCH (CTRL+F)", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B").pack(anchor="w", padx=16, pady=(14, 4))

        self.search_entry = ctk.CTkEntry(
            sidebar,
            placeholder_text="Filter downloads...",
            height=32,
            fg_color="#1E2333",
            border_color="#334155",
            font=ctk.CTkFont(size=11),
        )
        self.search_entry.pack(fill="x", padx=14, pady=(0, 12))
        self.search_entry.bind("<KeyRelease>", self._on_search_change)

        ctk.CTkLabel(sidebar, text="CATEGORIES", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B").pack(anchor="w", padx=16, pady=(0, 4))

        categories = [
            ("All", "📋 All Downloads"),
            ("Video", "🎬 Videos"),
            ("Document", "📁 Documents"),
            ("Program", "💾 Programs"),
            ("Music", "🎵 Music"),
            ("Compressed", "📦 Compressed"),
        ]
        self.cat_buttons = {}
        for cat_key, cat_label in categories:
            btn = ctk.CTkButton(
                sidebar,
                text=cat_label,
                anchor="w",
                height=30,
                fg_color="#1E2333" if cat_key == "All" else "transparent",
                hover_color="#242C42",
                text_color="#F8FAFC",
                font=ctk.CTkFont(size=12),
                command=lambda k=cat_key: self._set_category(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            self.cat_buttons[cat_key] = btn

        ctk.CTkLabel(sidebar, text="STATUS", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B").pack(anchor="w", padx=16, pady=(14, 4))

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
                fg_color="#1E2333" if st_key == "All" else "transparent",
                hover_color="#242C42",
                text_color="#94A3B8",
                font=ctk.CTkFont(size=11),
                command=lambda k=st_key: self._set_status(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            self.status_buttons[st_key] = btn

        ctk.CTkLabel(sidebar, text="QUEUES", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B").pack(anchor="w", padx=16, pady=(14, 4))
        self.queue_buttons = {}
        for q_key in ["All", "Main Queue", "Synchronization / Night Queue"]:
            btn = ctk.CTkButton(
                sidebar,
                text="All Queues" if q_key == "All" else ("⏱ Night Queue" if "Night" in q_key else "▶ Main Queue"),
                anchor="w",
                height=26,
                fg_color="#1E2333" if q_key == "All" else "transparent",
                hover_color="#242C42",
                text_color="#94A3B8",
                font=ctk.CTkFont(size=11),
                command=lambda k=q_key: self._set_queue(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            self.queue_buttons[q_key] = btn

        list_container = ctk.CTkFrame(main_frame, fg_color="transparent")
        list_container.pack(side="left", fill="both", expand=True, padx=12, pady=12)

        list_header = ctk.CTkFrame(list_container, fg_color="transparent", height=30)
        list_header.pack(fill="x", pady=(0, 6))

        self.list_title = ctk.CTkLabel(
            list_header,
            text="All Downloads",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#E2E8F0",
        )
        self.list_title.pack(side="left")

        ctk.CTkButton(
            list_header,
            text="Clear Completed",
            width=110,
            height=26,
            fg_color="transparent",
            text_color="#94A3B8",
            hover_color="#1E293B",
            font=ctk.CTkFont(size=11),
            command=self._clear_completed,
        ).pack(side="right")

        self.scroll_area = ctk.CTkScrollableFrame(
            list_container,
            fg_color="#111522",
            corner_radius=10,
        )
        self.scroll_area.pack(fill="both", expand=True)

        self.empty_lbl = ctk.CTkLabel(
            self.scroll_area,
            text="No downloads found in this view.\nClick '+ Add URL' or use the Chrome/Edge Extension to download files and videos.",
            font=ctk.CTkFont(size=13),
            text_color="#475569",
            justify="center",
        )
        self.empty_lbl.pack(pady=120)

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
            btn.configure(fg_color="#1E2333" if k == cat else "transparent")
        self.list_title.configure(text=f"{cat} Downloads" if cat != "All" else "All Downloads")
        self.refresh_task_list()

    def _set_status(self, status: str) -> None:
        self.current_status = status
        for k, btn in self.status_buttons.items():
            btn.configure(fg_color="#1E2333" if k == status else "transparent")
        self.refresh_task_list()

    def _set_queue(self, qname: str) -> None:
        self.current_queue = qname
        for k, btn in self.queue_buttons.items():
            btn.configure(fg_color="#1E2333" if k == qname else "transparent")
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
        self.lift()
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
                self._tray_icon.stop()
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
