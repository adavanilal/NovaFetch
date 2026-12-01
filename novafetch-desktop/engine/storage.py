"""
NovaFetch Database Storage Engine
=================================
Persistent SQLite storage (WAL mode) for download tasks, queues, and metadata.
"""

import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Optional, List, Dict, Any, Iterator

DEFAULT_DB_PATH = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "NovaFetch",
    "novafetch.db",
)

ALLOWED_COLUMNS = {
    "url",
    "title",
    "filename",
    "save_path",
    "file_size",
    "downloaded_bytes",
    "progress",
    "speed",
    "eta",
    "status",
    "is_video",
    "connections",
    "category",
    "referrer",
    "cookies",
    "user_agent",
    "format_id",
    "error_message",
    "queue_name",
    "speed_limit",
    "accepts_ranges",
    "etag",
    "last_modified",
    "updated_at",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    filename TEXT NOT NULL,
    save_path TEXT NOT NULL,
    file_size INTEGER DEFAULT 0,
    downloaded_bytes INTEGER DEFAULT 0,
    progress REAL DEFAULT 0.0,
    speed REAL DEFAULT 0.0,
    eta INTEGER DEFAULT 0,
    status TEXT DEFAULT 'queued',
    is_video INTEGER DEFAULT 0,
    connections INTEGER DEFAULT 4,
    category TEXT DEFAULT 'Other',
    referrer TEXT DEFAULT '',
    cookies TEXT DEFAULT '',
    user_agent TEXT DEFAULT '',
    format_id TEXT DEFAULT '',
    error_message TEXT DEFAULT '',
    queue_name TEXT DEFAULT 'Main Queue',
    speed_limit INTEGER DEFAULT 0,
    accepts_ranges INTEGER DEFAULT 0,
    etag TEXT DEFAULT '',
    last_modified TEXT DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_downloads_status ON downloads(status);
CREATE INDEX IF NOT EXISTS idx_downloads_category ON downloads(category);
CREATE INDEX IF NOT EXISTS idx_downloads_created ON downloads(created_at DESC);
"""

MIGRATION_COLUMNS = [
    ("format_id", "TEXT DEFAULT ''"),
    ("queue_name", "TEXT DEFAULT 'Main Queue'"),
    ("speed_limit", "INTEGER DEFAULT 0"),
    ("accepts_ranges", "INTEGER DEFAULT 0"),
    ("etag", "TEXT DEFAULT ''"),
    ("last_modified", "TEXT DEFAULT ''"),
]


class Storage:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _get_connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._get_connection() as conn:
            conn.executescript(SCHEMA)
            cursor = conn.execute("PRAGMA table_info(downloads)")
            existing = {row["name"] for row in cursor.fetchall()}
            for col_name, col_def in MIGRATION_COLUMNS:
                if col_name not in existing:
                    conn.execute(f"ALTER TABLE downloads ADD COLUMN {col_name} {col_def}")

            # Ensure queue index exists after migration on legacy DBs
            conn.execute("CREATE INDEX IF NOT EXISTS idx_downloads_queue ON downloads(queue_name)")

            # Auto-resolve any past tasks with intermediate .fXXX stream paths
            try:
                cur = conn.execute("SELECT id, save_path FROM downloads WHERE save_path LIKE '%.f%'")
                for row in cur.fetchall():
                    sp = row["save_path"]
                    if not os.path.exists(sp):
                        cleaned = re.sub(r"\.f\d+\.[a-zA-Z0-9]+$", "", sp)
                        for ext in [".mp4", ".mkv", ".webm", ".m4a"]:
                            cand = cleaned + ext
                            if os.path.exists(cand):
                                conn.execute(
                                    "UPDATE downloads SET save_path = ?, filename = ? WHERE id = ?",
                                    (cand, os.path.basename(cand), row["id"]),
                                )
                                break
            except Exception:
                pass

    def add_task(self, task: Dict[str, Any]) -> None:
        now = time.time()
        with self._lock, self._get_connection() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO downloads (
                    id, url, title, filename, save_path, file_size, downloaded_bytes,
                    progress, speed, eta, status, is_video, connections, category,
                    referrer, cookies, user_agent, format_id, error_message,
                    queue_name, speed_limit, accepts_ranges, etag, last_modified,
                    created_at, updated_at
                ) VALUES (
                    :id, :url, :title, :filename, :save_path, :file_size, :downloaded_bytes,
                    :progress, :speed, :eta, :status, :is_video, :connections, :category,
                    :referrer, :cookies, :user_agent, :format_id, :error_message,
                    :queue_name, :speed_limit, :accepts_ranges, :etag, :last_modified,
                    :created_at, :updated_at
                )
                """,
                {
                    "id": task["id"],
                    "url": task["url"],
                    "title": task.get("title", task.get("filename", "Download")),
                    "filename": task.get("filename", "download"),
                    "save_path": task.get("save_path", ""),
                    "file_size": task.get("file_size", 0),
                    "downloaded_bytes": task.get("downloaded_bytes", 0),
                    "progress": task.get("progress", 0.0),
                    "speed": task.get("speed", 0.0),
                    "eta": task.get("eta", 0),
                    "status": task.get("status", "queued"),
                    "is_video": 1 if task.get("is_video") else 0,
                    "connections": task.get("connections", 4),
                    "category": task.get("category", "Other"),
                    "referrer": task.get("referrer", ""),
                    "cookies": task.get("cookies", ""),
                    "user_agent": task.get("user_agent", ""),
                    "format_id": task.get("format_id", ""),
                    "error_message": task.get("error_message", ""),
                    "queue_name": task.get("queue_name", "Main Queue"),
                    "speed_limit": task.get("speed_limit", 0),
                    "accepts_ranges": 1 if task.get("accepts_ranges") else 0,
                    "etag": task.get("etag", ""),
                    "last_modified": task.get("last_modified", ""),
                    "created_at": task.get("created_at", now),
                    "updated_at": now,
                },
            )

    def update_task(self, task_id: str, **kwargs) -> None:
        filtered = {k: v for k, v in kwargs.items() if k in ALLOWED_COLUMNS}
        if not filtered:
            return
        filtered["updated_at"] = time.time()
        fields = ", ".join(f"{k} = :{k}" for k in filtered.keys())
        filtered["task_id"] = task_id
        with self._lock, self._get_connection() as conn:
            conn.execute(f"UPDATE downloads SET {fields} WHERE id = :task_id", filtered)

    def reset_downloading_to_paused(self) -> int:
        """Recover tasks left in 'downloading' state after an unclean shutdown."""
        with self._lock, self._get_connection() as conn:
            cur = conn.execute(
                "UPDATE downloads SET status = 'paused', speed = 0.0, updated_at = ? WHERE status = 'downloading'",
                (time.time(),),
            )
            return cur.rowcount

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._get_connection() as conn:
            cursor = conn.execute("SELECT * FROM downloads WHERE id = ?", (task_id,))
            row = cursor.fetchone()
            return dict(row) if row else None

    def list_tasks(
        self,
        status: Optional[str] = None,
        category: Optional[str] = None,
        query: Optional[str] = None,
        queue_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM downloads WHERE 1=1"
        params: List[Any] = []

        if status and status.lower() != "all":
            sql += " AND status = ?"
            params.append(status.lower())

        if category and category.lower() != "all":
            sql += " AND category = ?"
            params.append(category)

        if queue_name and queue_name.lower() != "all":
            sql += " AND queue_name = ?"
            params.append(queue_name)

        if query:
            sql += " AND (title LIKE ? OR filename LIKE ? OR url LIKE ?)"
            q = f"%{query}%"
            params.extend([q, q, q])

        sql += " ORDER BY created_at DESC"

        with self._lock, self._get_connection() as conn:
            cursor = conn.execute(sql, params)
            return [dict(row) for row in cursor.fetchall()]

    def delete_task(self, task_id: str) -> None:
        with self._lock, self._get_connection() as conn:
            conn.execute("DELETE FROM downloads WHERE id = ?", (task_id,))

    def clear_completed(self) -> None:
        with self._lock, self._get_connection() as conn:
            conn.execute("DELETE FROM downloads WHERE status = 'completed'")
