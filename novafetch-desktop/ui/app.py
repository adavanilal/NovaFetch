"""
NovaFetch Desktop Application Main Window
=========================================
Modern Windows 11 dark-mode desktop user interface for NovaFetch.
"""

import os
import re
import subprocess
import tkinter as tk
from tkinter import messagebox
import customtkinter as ctk
from typing import Optional, Dict, Any, List

try:
    from engine.manager import DownloadManager
    from engine.listener import BridgeServer
    from engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_default_downloads_folder,
    )
except ImportError:
    from ..engine.manager import DownloadManager
    from ..engine.listener import BridgeServer
    from ..engine.utils import (
        format_bytes,
        format_speed,
        format_eta,
        get_default_downloads_folder,
    )

from .add_dialog import AddDownloadDialog

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

class DownloadCard(ctk.CTkFrame):
    """Card widget representing an individual download task."""

    def __init__(
        self,
        parent,
        task: Dict[str, Any],
        on_pause: callable,
        on_resume: callable,
        on_delete: callable,
    ):
        super().__init__(parent, fg_color="#181D2D", corner_radius=10, border_width=1, border_color="#242C42")
        self.task_id = task["id"]
        self.on_pause = on_pause
        self.on_resume = on_resume
        self.on_delete = on_delete

        self.save_path = task.get("save_path", "")
        self._build_ui(task)

    def _build_ui(self, task: Dict[str, Any]) -> None:
        self.pack(fill="x", padx=10, pady=6)

        # Top row: Icon + Title + Action buttons
        top_row = ctk.CTkFrame(self, fg_color="transparent")
        top_row.pack(fill="x", padx=14, pady=(10, 4))

        # Icon based on category / type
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

        icon_lbl = ctk.CTkLabel(top_row, text=icon_str, font=ctk.CTkFont(size=20))
        icon_lbl.pack(side="left", padx=(0, 10))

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

        # Destination path snippet
        self.path_lbl = ctk.CTkLabel(
            title_box,
            text=f"📁 {self.save_path}",
            font=ctk.CTkFont(size=10),
            text_color="#64748B",
            anchor="w",
        )
        self.path_lbl.pack(anchor="w")

        # Source URL snippet with click-to-copy
        self.url = task.get("url", "")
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

        # Action buttons on the right
        btn_box = ctk.CTkFrame(top_row, fg_color="transparent")
        btn_box.pack(side="right")

        self.action_btn = ctk.CTkButton(
            btn_box,
            text="⏸ Pause" if task["status"] == "downloading" else "▶ Resume",
            width=70,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#334155",
            hover_color="#475569",
            command=self._on_action_click,
        )
        self.action_btn.pack(side="left", padx=4)

        self.open_btn = ctk.CTkButton(
            btn_box,
            text="Open",
            width=55,
            height=28,
            font=ctk.CTkFont(size=11),
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._on_open_file,
        )
        self.open_btn.pack(side="left", padx=4)

        self.folder_btn = ctk.CTkButton(
            btn_box,
            text="📂",
            width=32,
            height=28,
            font=ctk.CTkFont(size=12),
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._on_open_folder,
        )
        self.folder_btn.pack(side="left", padx=4)

        self.copy_btn = ctk.CTkButton(
            btn_box,
            text="🔗",
            width=32,
            height=28,
            font=ctk.CTkFont(size=12),
            fg_color="#1E293B",
            hover_color="#38BDF8",
            command=self._copy_url,
        )
        self.copy_btn.pack(side="left", padx=4)

        self.del_btn = ctk.CTkButton(
            btn_box,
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

        # Progress bar
        self.progress_bar = ctk.CTkProgressBar(
            self,
            height=8,
            corner_radius=4,
            fg_color="#242C42",
            progress_color="#6366F1",
        )
        self.progress_bar.pack(fill="x", padx=14, pady=(6, 4))
        self.progress_bar.set(task.get("progress", 0.0) / 100.0)

        # Bottom row: Status badges, speed, ETA, downloaded
        bot_row = ctk.CTkFrame(self, fg_color="transparent")
        bot_row.pack(fill="x", padx=14, pady=(0, 10))

        self.status_badge = ctk.CTkLabel(
            bot_row,
            text=self._format_status_badge(task["status"]),
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=self._status_color(task["status"]),
        )
        self.status_badge.pack(side="left", padx=(0, 10))

        self.size_lbl = ctk.CTkLabel(
            bot_row,
            text=self._format_size_text(task),
            font=ctk.CTkFont(size=11),
            text_color="#94A3B8",
        )
        self.size_lbl.pack(side="left", padx=(0, 10))

        self.speed_lbl = ctk.CTkLabel(
            bot_row,
            text=f"⚡ {format_speed(task.get('speed', 0.0))}" if task["status"] == "downloading" else "",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color="#38BDF8",
        )
        self.speed_lbl.pack(side="left", padx=(0, 10))

        self.eta_lbl = ctk.CTkLabel(
            bot_row,
            text=f"⏳ {format_eta(task.get('eta', 0))} left" if task.get("eta") else "",
            font=ctk.CTkFont(size=11),
            text_color="#CBD5E1",
        )
        self.eta_lbl.pack(side="left")

        # Method indicator on right (e.g. "[8 conn]" or "[Video Stream]")
        method_str = "🎬 Stream Extractor" if is_video else f"⚡ {task.get('connections', 4)} segments"
        method_lbl = ctk.CTkLabel(
            bot_row,
            text=method_str,
            font=ctk.CTkFont(size=10),
            text_color="#64748B",
        )
        method_lbl.pack(side="right")

    def update_task_data(self, task: Dict[str, Any]) -> None:
        self.save_path = task.get("save_path", self.save_path)
        self.path_lbl.configure(text=f"📁 {self.save_path}")
        self.title_lbl.configure(text=task.get("title", task.get("filename", "Download")))

        if "url" in task and task["url"] and task["url"] != self.url:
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

        if status == "completed":
            self.progress_bar.configure(progress_color="#10B981")
            self.action_btn.pack_forget()
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="")
        elif status == "downloading":
            self.progress_bar.configure(progress_color="#6366F1")
            self.action_btn.configure(text="⏸ Pause", fg_color="#334155")
            self.speed_lbl.configure(text=f"⚡ {format_speed(task.get('speed', 0.0))}")
            self.eta_lbl.configure(text=f"⏳ {format_eta(task.get('eta', 0))} left" if task.get("eta") else "")
        elif status == "paused":
            self.progress_bar.configure(progress_color="#F59E0B")
            self.action_btn.configure(text="▶ Resume", fg_color="#4F46E5")
            self.speed_lbl.configure(text="")
            self.eta_lbl.configure(text="Paused")
        elif status == "error":
            self.progress_bar.configure(progress_color="#EF4444")
            self.action_btn.configure(text="↻ Retry", fg_color="#DC2626")
            self.speed_lbl.configure(text="")
            err = task.get("error_message", "Failed")
            self.eta_lbl.configure(text=err if len(err) < 60 else err[:57] + "...")

        self.size_lbl.configure(text=self._format_size_text(task))

    def _format_status_badge(self, status: str) -> str:
        icons = {
            "queued": "⏳ Queued",
            "downloading": "↓ Downloading",
            "paused": "⏸ Paused",
            "completed": "✔ Completed",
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
        if "Pause" in txt:
            self.on_pause(self.task_id)
        else:
            self.on_resume(self.task_id)

    def _resolve_existing_file(self, raw_path: Optional[str]) -> Optional[str]:
        if not raw_path:
            return None
        clean = raw_path.strip('"').strip("'")
        if os.path.exists(clean) and os.path.isfile(clean):
            return clean

        # 1. Try stripping intermediate stream extensions (e.g. .f140.m4a, .f242.webm)
        stem = re.sub(r'\.f\d+\.[a-zA-Z0-9]+$', '', clean)
        for ext in [".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".ts", ""]:
            cand = stem + ext
            if os.path.exists(cand) and os.path.isfile(cand):
                self.save_path = cand
                return cand

        # 2. Look in the target folder for files starting with the base name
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
            # Wrap path with quotation marks as required for Windows command execution
            quoted = f'"{os.path.normpath(target)}"'
            try:
                os.startfile(target)
            except Exception:
                subprocess.Popen(f'explorer {quoted}', shell=True)
        else:
            display_path = f'"{self.save_path}"' if self.save_path else '""'
            messagebox.showinfo("NovaFetch", f"File has not completed or path does not exist:\n{display_path}")

    def _on_open_folder(self) -> None:
        target = self._resolve_existing_file(self.save_path) or (self.save_path.strip('"').strip("'") if self.save_path else "")
        folder = os.path.dirname(target) if target else get_default_downloads_folder()
        if target and os.path.exists(target):
            norm = os.path.normpath(target)
            subprocess.Popen(f'explorer /select,"{norm}"', shell=True)
        elif os.path.exists(folder):
            norm_folder = os.path.normpath(folder)
            subprocess.Popen(f'explorer "{norm_folder}"', shell=True)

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
        self.title("NovaFetch — Advanced Internet Download Manager")
        self.geometry("1100x700")
        self.minsize(850, 520)

        # Initialize engines
        self.manager = DownloadManager()
        self.bridge = BridgeServer(manager=self.manager)
        self.bridge.start()

        # State filters
        self.current_category: Optional[str] = "All"
        self.current_status: Optional[str] = "All"
        self.search_query: str = ""

        self.cards: Dict[str, DownloadCard] = {}

        self._build_ui()

        # Hook engine callbacks
        self.manager.register_global_callback(lambda: self.after(0, self.refresh_task_list))

        # Start periodic UI refresh
        self._periodic_refresh()

    def _build_ui(self) -> None:
        self.configure(fg_color="#0F131D")

        # ── 1. Top Navigation Bar ──────────────────────────────────────────────
        top_bar = ctk.CTkFrame(self, fg_color="#151A29", height=65, corner_radius=0)
        top_bar.pack(fill="x", side="top")
        top_bar.pack_propagate(False)

        brand_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        brand_box.pack(side="left", padx=20, pady=10)

        logo_lbl = ctk.CTkLabel(
            brand_box,
            text="⚡ NOVAFETCH",
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            text_color="#6366F1",
        )
        logo_lbl.pack(side="left")

        bridge_badge = ctk.CTkLabel(
            brand_box,
            text="  ● Extension Bridge: 127.0.0.1:7878",
            font=ctk.CTkFont(size=11),
            text_color="#10B981",
        )
        bridge_badge.pack(side="left", padx=10)

        # Action Toolbar in Top Bar
        tool_box = ctk.CTkFrame(top_bar, fg_color="transparent")
        tool_box.pack(side="right", padx=20, pady=12)

        self.speed_gauge = ctk.CTkLabel(
            tool_box,
            text="⚡ 0.0 MB/s",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#38BDF8",
        )
        self.speed_gauge.pack(side="left", padx=(0, 20))

        add_btn = ctk.CTkButton(
            tool_box,
            text="+ Add URL",
            width=105,
            height=34,
            fg_color="#4F46E5",
            hover_color="#4338CA",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._open_add_dialog,
        )
        add_btn.pack(side="left", padx=4)

        resume_all_btn = ctk.CTkButton(
            tool_box,
            text="▶ Resume All",
            width=95,
            height=34,
            fg_color="#1E293B",
            hover_color="#334155",
            font=ctk.CTkFont(size=11),
            command=self.manager.resume_all,
        )
        resume_all_btn.pack(side="left", padx=4)

        pause_all_btn = ctk.CTkButton(
            tool_box,
            text="⏸ Pause All",
            width=90,
            height=34,
            fg_color="#1E293B",
            hover_color="#334155",
            font=ctk.CTkFont(size=11),
            command=self.manager.pause_all,
        )
        pause_all_btn.pack(side="left", padx=4)

        folder_btn = ctk.CTkButton(
            tool_box,
            text="📂",
            width=36,
            height=34,
            fg_color="#1E293B",
            hover_color="#334155",
            command=self._open_downloads_folder,
        )
        folder_btn.pack(side="left", padx=4)

        # ── 2. Main Content Split: Sidebar + List ──────────────────────────────
        main_frame = ctk.CTkFrame(self, fg_color="transparent")
        main_frame.pack(fill="both", expand=True)

        # Sidebar
        sidebar = ctk.CTkFrame(main_frame, fg_color="#131722", width=220, corner_radius=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        # Search Bar
        search_lbl = ctk.CTkLabel(sidebar, text="SEARCH", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B")
        search_lbl.pack(anchor="w", padx=16, pady=(16, 4))

        self.search_entry = ctk.CTkEntry(
            sidebar,
            placeholder_text="Filter downloads...",
            height=32,
            fg_color="#1E2333",
            border_color="#334155",
            font=ctk.CTkFont(size=11),
        )
        self.search_entry.pack(fill="x", padx=14, pady=(0, 15))
        self.search_entry.bind("<KeyRelease>", self._on_search_change)

        # Categories
        cat_lbl = ctk.CTkLabel(sidebar, text="CATEGORIES", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B")
        cat_lbl.pack(anchor="w", padx=16, pady=(0, 6))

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
                height=32,
                fg_color="#1E2333" if cat_key == "All" else "transparent",
                hover_color="#242C42",
                text_color="#F8FAFC",
                font=ctk.CTkFont(size=12),
                command=lambda k=cat_key: self._set_category(k),
            )
            btn.pack(fill="x", padx=10, pady=2)
            self.cat_buttons[cat_key] = btn

        # Status Filters
        status_lbl = ctk.CTkLabel(sidebar, text="STATUS", font=ctk.CTkFont(size=10, weight="bold"), text_color="#64748B")
        status_lbl.pack(anchor="w", padx=16, pady=(20, 6))

        statuses = [
            ("All", "All Status"),
            ("downloading", "↓ Downloading"),
            ("completed", "✔ Completed"),
            ("paused", "⏸ Paused"),
            ("error", "❌ Failed"),
        ]

        self.status_buttons = {}
        for st_key, st_label in statuses:
            btn = ctk.CTkButton(
                sidebar,
                text=st_label,
                anchor="w",
                height=28,
                fg_color="#1E2333" if st_key == "All" else "transparent",
                hover_color="#242C42",
                text_color="#94A3B8",
                font=ctk.CTkFont(size=11),
                command=lambda k=st_key: self._set_status(k),
            )
            btn.pack(fill="x", padx=10, pady=1)
            self.status_buttons[st_key] = btn

        # Right Area: Scrollable Download Cards
        list_container = ctk.CTkFrame(main_frame, fg_color="transparent")
        list_container.pack(side="left", fill="both", expand=True, padx=12, pady=12)

        # Header above list
        list_header = ctk.CTkFrame(list_container, fg_color="transparent", height=30)
        list_header.pack(fill="x", pady=(0, 6))

        self.list_title = ctk.CTkLabel(
            list_header,
            text="All Downloads",
            font=ctk.CTkFont(size=14, weight="bold"),
            text_color="#E2E8F0",
        )
        self.list_title.pack(side="left")

        clear_btn = ctk.CTkButton(
            list_header,
            text="Clear Completed",
            width=110,
            height=26,
            fg_color="transparent",
            text_color="#94A3B8",
            hover_color="#1E293B",
            font=ctk.CTkFont(size=11),
            command=self._clear_completed,
        )
        clear_btn.pack(side="right")

        self.scroll_area = ctk.CTkScrollableFrame(
            list_container,
            fg_color="#111522",
            corner_radius=10,
        )
        self.scroll_area.pack(fill="both", expand=True)

        self.empty_lbl = ctk.CTkLabel(
            self.scroll_area,
            text="No downloads found in this view.\nClick '+ Add URL' or use the Chrome Extension to download files and videos.",
            font=ctk.CTkFont(size=13),
            text_color="#475569",
            justify="center",
        )
        self.empty_lbl.pack(pady=120)

    def _open_add_dialog(self, initial_url: str = "") -> None:
        AddDownloadDialog(self, on_add=self._handle_add_download, initial_url=initial_url)

    def _handle_add_download(self, data: Dict[str, Any]) -> None:
        self.manager.enqueue(
            url=data["url"],
            save_folder=data.get("save_folder"),
            num_connections=data.get("connections", 4),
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
        tasks = self.manager.storage.list_tasks(
            status=self.current_status,
            category=self.current_category,
            query=self.search_query,
        )

        existing_ids = set(self.cards.keys())
        current_ids = {t["id"] for t in tasks}

        # Remove cards that are no longer in the list
        for tid in (existing_ids - current_ids):
            card = self.cards.pop(tid)
            card.destroy()

        if not tasks:
            self.empty_lbl.pack(pady=120)
        else:
            self.empty_lbl.pack_forget()

        # Update or create cards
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
                    on_delete=lambda id=tid: self._delete_task(id),
                )
                self.cards[tid] = card

        # Update stats in header
        stats = self.manager.get_stats()
        speed_str = format_speed(stats["total_speed"])
        self.speed_gauge.configure(text=f"⚡ {speed_str} ({stats['active']} active)")

    def _delete_task(self, task_id: str) -> None:
        self.manager.delete(task_id, delete_file=False)
        self.refresh_task_list()

    def _periodic_refresh(self) -> None:
        try:
            self.refresh_task_list()
        except Exception:
            pass
        self.after(500, self._periodic_refresh)

    def destroy(self):
        try:
            self.bridge.stop()
        except Exception:
            pass
        super().destroy()
