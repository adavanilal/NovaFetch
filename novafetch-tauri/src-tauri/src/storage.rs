use crate::models::{AppSettings, DownloadTask, QueueConfig};
use crate::utils::{get_app_data_dir, get_default_downloads_folder, now_unix_f64};
use rusqlite::{params, Connection, OptionalExtension, Row};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

pub const DEFAULT_MAIN_QUEUE: &str = "Main Queue";
pub const DEFAULT_NIGHT_QUEUE: &str = "Night Queue";

const SCHEMA: &str = r#"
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

CREATE TABLE IF NOT EXISTS queues (
    name TEXT PRIMARY KEY,
    active INTEGER DEFAULT 0,
    max_concurrent INTEGER DEFAULT 3,
    start_time TEXT DEFAULT '',
    stop_time TEXT DEFAULT '',
    completion_action TEXT DEFAULT 'Do Nothing'
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"#;

const MIGRATION_COLUMNS: &[(&str, &str)] = &[
    ("file_size", "INTEGER DEFAULT 0"),
    ("downloaded_bytes", "INTEGER DEFAULT 0"),
    ("progress", "REAL DEFAULT 0.0"),
    ("speed", "REAL DEFAULT 0.0"),
    ("eta", "INTEGER DEFAULT 0"),
    ("is_video", "INTEGER DEFAULT 0"),
    ("connections", "INTEGER DEFAULT 4"),
    ("referrer", "TEXT DEFAULT ''"),
    ("cookies", "TEXT DEFAULT ''"),
    ("user_agent", "TEXT DEFAULT ''"),
    ("format_id", "TEXT DEFAULT ''"),
    ("error_message", "TEXT DEFAULT ''"),
    ("queue_name", "TEXT DEFAULT 'Main Queue'"),
    ("speed_limit", "INTEGER DEFAULT 0"),
    ("accepts_ranges", "INTEGER DEFAULT 0"),
    ("etag", "TEXT DEFAULT ''"),
    ("last_modified", "TEXT DEFAULT ''"),
];

pub struct Storage {
    conn: Mutex<Connection>,
}

impl Storage {
    pub fn open_default() -> rusqlite::Result<Self> {
        let path = get_app_data_dir().join("novafetch.db");
        Self::open(&path)
    }

    pub fn open(path: &Path) -> rusqlite::Result<Self> {
        if let Some(parent) = path.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let conn = Connection::open(path)?;
        conn.pragma_update(None, "journal_mode", "WAL")?;
        conn.pragma_update(None, "synchronous", "NORMAL")?;
        conn.busy_timeout(std::time::Duration::from_secs(10))?;
        conn.execute_batch(SCHEMA)?;

        // Legacy v1.0 schema migrations
        let existing: Vec<String> = {
            let mut stmt = conn.prepare("PRAGMA table_info(downloads)")?;
            let cols = stmt
                .query_map([], |row| row.get::<_, String>(1))?
                .collect::<rusqlite::Result<Vec<_>>>()?;
            cols
        };
        for (col, def) in MIGRATION_COLUMNS {
            if !existing.iter().any(|c| c == col) {
                let sql = format!("ALTER TABLE downloads ADD COLUMN {col} {def}");
                conn.execute(&sql, [])?;
            }
        }
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_downloads_queue ON downloads(queue_name)",
            [],
        )?;

        // Seed default queues if empty
        let q_count: i64 = conn.query_row("SELECT COUNT(*) FROM queues", [], |r| r.get(0))?;
        if q_count == 0 {
            conn.execute(
                "INSERT INTO queues (name, active, max_concurrent, start_time, stop_time, completion_action) VALUES (?1, 1, 3, '', '', 'Do Nothing')",
                [DEFAULT_MAIN_QUEUE],
            )?;
            conn.execute(
                "INSERT INTO queues (name, active, max_concurrent, start_time, stop_time, completion_action) VALUES (?1, 0, 2, '', '', 'Do Nothing')",
                [DEFAULT_NIGHT_QUEUE],
            )?;
        }

        Ok(Self {
            conn: Mutex::new(conn),
        })
    }

    fn row_to_task(row: &Row<'_>) -> rusqlite::Result<DownloadTask> {
        Ok(DownloadTask {
            id: row.get("id")?,
            url: row.get("url")?,
            title: row.get("title")?,
            filename: row.get("filename")?,
            save_path: row.get("save_path")?,
            file_size: row.get::<_, i64>("file_size").unwrap_or(0).max(0) as u64,
            downloaded_bytes: row.get::<_, i64>("downloaded_bytes").unwrap_or(0).max(0) as u64,
            progress: row.get::<_, f64>("progress").unwrap_or(0.0),
            speed: row.get::<_, f64>("speed").unwrap_or(0.0),
            eta: row.get::<_, i64>("eta").unwrap_or(0).max(0) as u64,
            status: row.get("status")?,
            is_video: row.get::<_, i64>("is_video").unwrap_or(0) != 0,
            connections: row.get::<_, i64>("connections").unwrap_or(4).max(1) as u32,
            category: row.get("category")?,
            referrer: row.get("referrer").unwrap_or_default(),
            cookies: row.get("cookies").unwrap_or_default(),
            user_agent: row.get("user_agent").unwrap_or_default(),
            format_id: row.get("format_id").unwrap_or_default(),
            error_message: row.get("error_message").unwrap_or_default(),
            queue_name: row
                .get::<_, String>("queue_name")
                .unwrap_or_else(|_| DEFAULT_MAIN_QUEUE.to_string()),
            speed_limit: row.get::<_, i64>("speed_limit").unwrap_or(0).max(0) as u64,
            accepts_ranges: row.get::<_, i64>("accepts_ranges").unwrap_or(0) != 0,
            etag: row.get("etag").unwrap_or_default(),
            last_modified: row.get("last_modified").unwrap_or_default(),
            created_at: row.get::<_, f64>("created_at").unwrap_or(0.0),
            updated_at: row.get::<_, f64>("updated_at").unwrap_or(0.0),
            segments: Vec::new(),
            peers: None,
        })
    }

    pub fn add_task(&self, task: &DownloadTask) -> rusqlite::Result<()> {
        let now = now_unix_f64();
        let conn = self.conn.lock().unwrap();
        conn.execute(
            r#"
            INSERT OR REPLACE INTO downloads (
                id, url, title, filename, save_path, file_size, downloaded_bytes,
                progress, speed, eta, status, is_video, connections, category,
                referrer, cookies, user_agent, format_id, error_message,
                queue_name, speed_limit, accepts_ranges, etag, last_modified,
                created_at, updated_at
            ) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14,
                      ?15, ?16, ?17, ?18, ?19, ?20, ?21, ?22, ?23, ?24, ?25, ?26)
            "#,
            params![
                task.id,
                task.url,
                task.title,
                task.filename,
                task.save_path,
                task.file_size as i64,
                task.downloaded_bytes as i64,
                task.progress,
                task.speed,
                task.eta as i64,
                task.status,
                if task.is_video { 1i64 } else { 0i64 },
                task.connections as i64,
                task.category,
                task.referrer,
                task.cookies,
                task.user_agent,
                task.format_id,
                task.error_message,
                task.queue_name,
                task.speed_limit as i64,
                if task.accepts_ranges { 1i64 } else { 0i64 },
                task.etag,
                task.last_modified,
                if task.created_at > 0.0 { task.created_at } else { now },
                now,
            ],
        )?;
        Ok(())
    }

    pub fn update_task_status(&self, id: &str, status: &str, error_message: &str) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE downloads SET status = ?1, error_message = ?2, speed = 0.0, updated_at = ?3 WHERE id = ?4",
            params![status, error_message, now_unix_f64(), id],
        )?;
        Ok(())
    }

    pub fn update_task_progress(
        &self,
        id: &str,
        downloaded: u64,
        file_size: u64,
        progress: f64,
        speed: f64,
        eta: u64,
        accepts_ranges: bool,
        etag: &str,
        last_modified: &str,
        title: Option<&str>,
        filename: Option<&str>,
        save_path: Option<&str>,
    ) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            r#"
            UPDATE downloads SET
                downloaded_bytes = ?1,
                file_size = ?2,
                progress = ?3,
                speed = ?4,
                eta = ?5,
                accepts_ranges = ?6,
                etag = CASE WHEN ?7 != '' THEN ?7 ELSE etag END,
                last_modified = CASE WHEN ?8 != '' THEN ?8 ELSE last_modified END,
                title = COALESCE(?9, title),
                filename = COALESCE(?10, filename),
                save_path = COALESCE(?11, save_path),
                updated_at = ?12
            WHERE id = ?13
            "#,
            params![
                downloaded as i64,
                file_size as i64,
                progress,
                speed,
                eta as i64,
                if accepts_ranges { 1i64 } else { 0i64 },
                etag,
                last_modified,
                title,
                filename,
                save_path,
                now_unix_f64(),
                id,
            ],
        )?;
        Ok(())
    }

    pub fn update_task_completed(
        &self,
        id: &str,
        final_path: &str,
        final_filename: &str,
        final_title: &str,
        file_size: u64,
        accepts_ranges: bool,
    ) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            r#"
            UPDATE downloads SET
                status = 'completed',
                progress = 100.0,
                speed = 0.0,
                eta = 0,
                error_message = '',
                cookies = '',
                save_path = ?1,
                filename = ?2,
                title = ?3,
                file_size = ?4,
                downloaded_bytes = ?4,
                accepts_ranges = ?5,
                updated_at = ?6
            WHERE id = ?7
            "#,
            params![
                final_path,
                final_filename,
                final_title,
                file_size as i64,
                if accepts_ranges { 1i64 } else { 0i64 },
                now_unix_f64(),
                id,
            ],
        )?;
        Ok(())
    }

    pub fn update_task_speed_limit(&self, id: &str, speed_limit: u64) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE downloads SET speed_limit = ?1, updated_at = ?2 WHERE id = ?3",
            params![speed_limit as i64, now_unix_f64(), id],
        )?;
        Ok(())
    }

    pub fn update_task_destination(&self, id: &str, save_path: &str, filename: &str) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE downloads SET save_path = ?1, filename = ?2, title = ?2, updated_at = ?3 WHERE id = ?4",
            params![save_path, filename, now_unix_f64(), id],
        )?;
        Ok(())
    }

    pub fn update_task_url(
        &self,
        id: &str,
        new_url: &str,
        cookies: Option<&str>,
        referrer: Option<&str>,
        user_agent: Option<&str>,
    ) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            r#"
            UPDATE downloads SET
                url = ?1,
                status = 'queued',
                error_message = '',
                cookies = COALESCE(?2, cookies),
                referrer = COALESCE(?3, referrer),
                user_agent = COALESCE(?4, user_agent),
                updated_at = ?5
            WHERE id = ?6
            "#,
            params![new_url, cookies, referrer, user_agent, now_unix_f64(), id],
        )?;
        Ok(())
    }

    pub fn mark_non_video(&self, id: &str) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE downloads SET is_video = 0, status = 'queued', error_message = '', updated_at = ?1 WHERE id = ?2",
            params![now_unix_f64(), id],
        )?;
        Ok(())
    }

    pub fn reset_downloading_to_paused(&self) -> rusqlite::Result<usize> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "UPDATE downloads SET status = 'paused', speed = 0.0, updated_at = ?1 WHERE status = 'downloading'",
            [now_unix_f64()],
        )
    }

    pub fn get_task(&self, id: &str) -> rusqlite::Result<Option<DownloadTask>> {
        let conn = self.conn.lock().unwrap();
        conn.query_row("SELECT * FROM downloads WHERE id = ?1", [id], Self::row_to_task)
            .optional()
    }

    pub fn list_tasks(&self) -> rusqlite::Result<Vec<DownloadTask>> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn.prepare("SELECT * FROM downloads ORDER BY created_at DESC")?;
        let rows = stmt.query_map([], Self::row_to_task)?;
        rows.collect()
    }

    pub fn list_tasks_by_status(&self, status: &str) -> rusqlite::Result<Vec<DownloadTask>> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn.prepare("SELECT * FROM downloads WHERE status = ?1 ORDER BY created_at DESC")?;
        let rows = stmt.query_map([status], Self::row_to_task)?;
        rows.collect()
    }

    pub fn delete_task(&self, id: &str) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute("DELETE FROM downloads WHERE id = ?1", [id])?;
        Ok(())
    }

    pub fn clear_completed(&self) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute("DELETE FROM downloads WHERE status = 'completed'", [])?;
        Ok(())
    }

    pub fn list_queues(&self) -> rusqlite::Result<Vec<QueueConfig>> {
        let conn = self.conn.lock().unwrap();
        let mut stmt = conn.prepare(
            "SELECT name, active, max_concurrent, start_time, stop_time, completion_action FROM queues ORDER BY CASE WHEN name = ?1 THEN 0 ELSE 1 END, name ASC",
        )?;
        let rows = stmt.query_map([DEFAULT_MAIN_QUEUE], |row| {
            Ok(QueueConfig {
                name: row.get(0)?,
                active: row.get::<_, i64>(1)? != 0,
                max_concurrent: row.get::<_, i64>(2)?.clamp(1, 5) as u32,
                start_time: row.get(3)?,
                stop_time: row.get(4)?,
                completion_action: row.get(5)?,
            })
        })?;
        rows.collect()
    }

    pub fn save_queue(&self, cfg: &QueueConfig) -> rusqlite::Result<()> {
        let conn = self.conn.lock().unwrap();
        conn.execute(
            r#"
            INSERT OR REPLACE INTO queues (name, active, max_concurrent, start_time, stop_time, completion_action)
            VALUES (?1, ?2, ?3, ?4, ?5, ?6)
            "#,
            params![
                cfg.name.trim(),
                if cfg.active { 1i64 } else { 0i64 },
                cfg.max_concurrent.clamp(1, 5) as i64,
                cfg.start_time.trim(),
                cfg.stop_time.trim(),
                cfg.completion_action.trim(),
            ],
        )?;
        Ok(())
    }

    pub fn load_settings(&self) -> AppSettings {
        let conn = self.conn.lock().unwrap();
        let mut out = AppSettings {
            downloads_folder: get_default_downloads_folder(),
            default_connections: 4,
            global_speed_limit: 0,
            clipboard_monitor: false,
            theme: "dark".to_string(),
            extension_ids: crate::native_host::load_allowed_extension_ids(),
        };
        if let Ok(Some(raw)) = conn
            .query_row("SELECT value FROM settings WHERE key = 'app'", [], |r| {
                r.get::<_, String>(0)
            })
            .optional()
        {
            if let Ok(saved) = serde_json::from_str::<AppSettings>(&raw) {
                out.downloads_folder = if saved.downloads_folder.is_empty() {
                    out.downloads_folder
                } else {
                    saved.downloads_folder
                };
                out.default_connections = saved.default_connections.clamp(1, 16);
                out.global_speed_limit = saved.global_speed_limit;
                out.clipboard_monitor = saved.clipboard_monitor;
                out.theme = if saved.theme == "light" {
                    "light".to_string()
                } else {
                    "dark".to_string()
                };
                if !saved.extension_ids.is_empty() {
                    out.extension_ids = saved.extension_ids;
                }
            }
        }
        out
    }

    pub fn save_settings(&self, settings: &AppSettings) -> rusqlite::Result<()> {
        let raw = serde_json::to_string(settings).unwrap_or_else(|_| "{}".to_string());
        let conn = self.conn.lock().unwrap();
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('app', ?1)",
            [raw],
        )?;
        Ok(())
    }

    #[allow(dead_code)]
    pub fn default_db_path() -> PathBuf {
        get_app_data_dir().join("novafetch.db")
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_migration_and_crud() {
        let dir = std::env::temp_dir().join(format!("nf_rs_storage_{}", uuid::Uuid::new_v4()));
        let db = dir.join("legacy.db");
        std::fs::create_dir_all(&dir).unwrap();
        {
            let c = Connection::open(&db).unwrap();
            c.execute_batch(
                "CREATE TABLE downloads (id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL, filename TEXT NOT NULL, save_path TEXT NOT NULL, status TEXT DEFAULT 'queued', category TEXT DEFAULT 'Other', created_at REAL NOT NULL, updated_at REAL NOT NULL);",
            ).unwrap();
        }
        let st = Storage::open(&db).unwrap();
        let t = DownloadTask {
            id: "nf-1".into(),
            url: "https://example.com/a.zip".into(),
            title: "a.zip".into(),
            filename: "a.zip".into(),
            save_path: "C:/a.zip".into(),
            file_size: 100,
            downloaded_bytes: 0,
            progress: 0.0,
            speed: 0.0,
            eta: 0,
            status: "downloading".into(),
            is_video: false,
            connections: 4,
            category: "Compressed".into(),
            referrer: String::new(),
            cookies: "SID=secret".into(),
            user_agent: String::new(),
            format_id: String::new(),
            error_message: String::new(),
            queue_name: DEFAULT_MAIN_QUEUE.into(),
            speed_limit: 0,
            accepts_ranges: false,
            etag: String::new(),
            last_modified: String::new(),
            created_at: 1.0,
            updated_at: 1.0,
            segments: vec![],
            peers: None,
        };
        st.add_task(&t).unwrap();
        assert_eq!(st.reset_downloading_to_paused().unwrap(), 1);
        assert_eq!(st.get_task("nf-1").unwrap().unwrap().status, "paused");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
