use crate::downloader::{cleanup_task_temp_files, run_http_download, DownloadOutcome, DownloadProgress, HttpTaskConfig};
use crate::models::{
    AppSettings, AppStats, BridgeStatus, DownloadTask, DownloadsSnapshot, EnqueueRequest,
    QueueConfig, SegmentInfo, SettingsPatch,
};
use crate::storage::{Storage, DEFAULT_MAIN_QUEUE};
use crate::torrent::{parse_magnet_uri, parse_torrent_bytes, run_torrent_download};
use crate::utils::{
    get_category_for_filename, get_temp_dir, get_unique_filepath, guess_filename_from_url,
    is_subtitle_url, is_torrent_url, is_video_url, now_unix_f64, sanitize_filename, RateLimiter,
};
use crate::video::run_video_download;
use chrono::Local;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::sync::Notify;

struct ActiveHandle {
    queue_name: String,
    pause_flag: Arc<AtomicBool>,
    cancel_flag: Arc<AtomicBool>,
    dynamic_save_path: Arc<Mutex<PathBuf>>,
    task_limiter: RateLimiter,
}

#[derive(Clone, Default)]
struct LivePatch {
    downloaded_bytes: u64,
    file_size: u64,
    progress: f64,
    speed: f64,
    eta: u64,
    accepts_ranges: bool,
    filename: Option<String>,
    save_path: Option<String>,
    segments: Vec<SegmentInfo>,
    peers: Option<usize>,
}

pub struct DownloadManager {
    pub storage: Arc<Storage>,
    pub global_limiter: RateLimiter,
    settings: Mutex<AppSettings>,
    bridge_status: Mutex<BridgeStatus>,
    active: Mutex<HashMap<String, ActiveHandle>>,
    live: Mutex<HashMap<String, LivePatch>>,
    last_db_write: Mutex<HashMap<String, Instant>>,
    queue_had_work: Mutex<HashMap<String, bool>>,
    last_schedule_trigger: Mutex<HashMap<String, String>>,
    wake: Arc<Notify>,
    running: Arc<AtomicBool>,
    completion_action_cb: Mutex<Option<Arc<dyn Fn(String, String) + Send + Sync>>>,
}

impl DownloadManager {
    pub fn new(storage: Arc<Storage>) -> Arc<Self> {
        let _ = storage.reset_downloading_to_paused();
        let settings = storage.load_settings();
        let global_limiter = RateLimiter::new(settings.global_speed_limit);

        Arc::new(Self {
            storage,
            global_limiter,
            settings: Mutex::new(settings),
            bridge_status: Mutex::new(BridgeStatus {
                online: false,
                host: "127.0.0.1".into(),
                port: 7878,
                error: None,
            }),
            active: Mutex::new(HashMap::new()),
            live: Mutex::new(HashMap::new()),
            last_db_write: Mutex::new(HashMap::new()),
            queue_had_work: Mutex::new(HashMap::new()),
            last_schedule_trigger: Mutex::new(HashMap::new()),
            wake: Arc::new(Notify::new()),
            running: Arc::new(AtomicBool::new(true)),
            completion_action_cb: Mutex::new(None),
        })
    }

    pub fn set_completion_action_handler(&self, cb: Arc<dyn Fn(String, String) + Send + Sync>) {
        *self.completion_action_cb.lock().unwrap() = Some(cb);
    }

    pub fn set_bridge_status(&self, status: BridgeStatus) {
        *self.bridge_status.lock().unwrap() = status;
    }

    pub fn get_settings(&self) -> AppSettings {
        self.settings.lock().unwrap().clone()
    }

    pub fn update_settings(&self, patch: SettingsPatch) -> AppSettings {
        let mut s = self.settings.lock().unwrap();
        if let Some(f) = patch.downloads_folder {
            let trimmed = f.trim();
            if !trimmed.is_empty() {
                s.downloads_folder = trimmed.to_string();
            }
        }
        if let Some(c) = patch.default_connections {
            s.default_connections = c.clamp(1, 16);
        }
        if let Some(lim) = patch.global_speed_limit {
            s.global_speed_limit = lim;
            self.global_limiter.set_rate(lim);
        }
        if let Some(cb) = patch.clipboard_monitor {
            s.clipboard_monitor = cb;
        }
        if let Some(th) = patch.theme {
            s.theme = if th == "light" { "light".into() } else { "dark".into() };
        }
        if let Some(ids) = patch.extension_ids {
            s.extension_ids = ids;
        }
        let cloned = s.clone();
        drop(s);
        let _ = self.storage.save_settings(&cloned);
        cloned
    }

    pub fn get_queues(&self) -> Vec<QueueConfig> {
        self.storage.list_queues().unwrap_or_default()
    }

    pub fn configure_queue(&self, cfg: QueueConfig) -> Result<Vec<QueueConfig>, String> {
        self.storage.save_queue(&cfg).map_err(|e| e.to_string())?;
        if cfg.active {
            self.queue_had_work.lock().unwrap().insert(cfg.name, true);
        }
        self.wake.notify_one();
        Ok(self.get_queues())
    }

    pub fn set_queue_active(&self, name: &str, active: bool) -> Result<Vec<QueueConfig>, String> {
        let mut queues = self.get_queues();
        if let Some(q) = queues.iter_mut().find(|q| q.name == name) {
            q.active = active;
            self.storage.save_queue(q).map_err(|e| e.to_string())?;
        }
        if active {
            self.queue_had_work.lock().unwrap().insert(name.into(), true);
            self.wake.notify_one();
        } else {
            let to_pause: Vec<String> = self
                .active
                .lock()
                .unwrap()
                .iter()
                .filter(|(_, h)| h.queue_name == name)
                .map(|(id, _)| id.clone())
                .collect();
            for tid in to_pause {
                self.pause(&tid);
            }
        }
        Ok(self.get_queues())
    }

    pub fn enqueue(&self, req: EnqueueRequest) -> Result<String, String> {
        let url = req.url.trim().to_string();
        let id = format!("nf-{}", &uuid::Uuid::new_v4().simple().to_string()[..10]);
        let settings = self.get_settings();
        let target_folder = req
            .save_folder
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| settings.downloads_folder.clone());
        let queues = self.get_queues();
        let qname = req
            .queue_name
            .filter(|q| queues.iter().any(|x| x.name == *q))
            .unwrap_or_else(|| DEFAULT_MAIN_QUEUE.to_string());

        let is_torr = is_torrent_url(&url);
        let is_sub = is_subtitle_url(&url);
        let auto_is_video = if is_torr || is_sub {
            false
        } else {
            req.is_video.unwrap_or_else(|| is_video_url(&url))
        };

        let suggested = if is_torr {
            let raw = req.filename.unwrap_or_default();
            if !raw.trim().is_empty() {
                sanitize_filename(&raw)
            } else if url.to_lowercase().starts_with("magnet:?") {
                parse_magnet_uri(&url)
                    .map(|m| m.name)
                    .unwrap_or_else(|_| "Torrent Download".into())
            } else {
                let local = if url.to_lowercase().starts_with("file://") {
                    &url[7..]
                } else {
                    &url
                };
                if Path::new(local).is_file() {
                    std::fs::read(local)
                        .ok()
                        .and_then(|b| parse_torrent_bytes(&b).ok())
                        .map(|m| m.name)
                        .unwrap_or_else(|| guess_filename_from_url(&url))
                } else {
                    guess_filename_from_url(&url)
                }
            }
        } else {
            req.filename
                .filter(|s| !s.trim().is_empty())
                .map(|s| sanitize_filename(&s))
                .unwrap_or_else(|| guess_filename_from_url(&url))
        };

        let category = if is_torr {
            "Torrent".to_string()
        } else if is_sub {
            "Document".to_string()
        } else if auto_is_video {
            "Video".to_string()
        } else {
            get_category_for_filename(&suggested)
        };

        let save_path = Path::new(&target_folder)
            .join(&suggested)
            .to_string_lossy()
            .to_string();
        let now = now_unix_f64();

        let task = DownloadTask {
            id: id.clone(),
            url,
            title: suggested.clone(),
            filename: suggested,
            save_path,
            file_size: 0,
            downloaded_bytes: 0,
            progress: 0.0,
            speed: 0.0,
            eta: 0,
            status: "queued".into(),
            is_video: auto_is_video,
            connections: req.connections.unwrap_or(settings.default_connections).clamp(1, 16),
            category,
            referrer: req.referrer.unwrap_or_default(),
            cookies: req.cookies.unwrap_or_default(),
            user_agent: req.user_agent.unwrap_or_default(),
            format_id: req.format_id.unwrap_or_default(),
            error_message: String::new(),
            queue_name: qname.clone(),
            speed_limit: req.speed_limit.unwrap_or(0),
            accepts_ranges: false,
            etag: String::new(),
            last_modified: String::new(),
            created_at: now,
            updated_at: now,
            segments: vec![],
            peers: None,
        };

        self.storage.add_task(&task).map_err(|e| e.to_string())?;
        self.queue_had_work.lock().unwrap().insert(qname, true);
        self.wake.notify_one();
        Ok(id)
    }

    pub fn pause(&self, task_id: &str) {
        let Ok(Some(task)) = self.storage.get_task(task_id) else {
            return;
        };
        if !matches!(task.status.as_str(), "queued" | "downloading") {
            return;
        }
        if let Some(h) = self.active.lock().unwrap().get(task_id) {
            h.pause_flag.store(true, Ordering::Relaxed);
        }
        if let Some(lp) = self.live.lock().unwrap().get_mut(task_id) {
            lp.speed = 0.0;
        }
        let _ = self.storage.update_task_status(task_id, "paused", "");
    }

    pub fn resume(&self, task_id: &str) {
        if let Ok(Some(task)) = self.storage.get_task(task_id) {
            if matches!(
                task.status.as_str(),
                "paused" | "error" | "cancelled" | "expired"
            ) {
                let _ = self.storage.update_task_status(task_id, "queued", "");
                self.queue_had_work
                    .lock()
                    .unwrap()
                    .insert(task.queue_name, true);
                self.wake.notify_one();
            }
        }
    }

    pub fn cancel(&self, task_id: &str) {
        let status = self
            .storage
            .get_task(task_id)
            .ok()
            .flatten()
            .map(|t| t.status);
        if let Some(h) = self.active.lock().unwrap().remove(task_id) {
            h.cancel_flag.store(true, Ordering::Relaxed);
        }
        self.live.lock().unwrap().remove(task_id);
        if status.as_deref() != Some("completed") {
            let _ = self.storage.update_task_status(task_id, "cancelled", "");
        }
        self.wake.notify_one();
    }

    pub fn delete(&self, task_id: &str, delete_file: bool) {
        let existing = self.storage.get_task(task_id).ok().flatten();
        if let Some(h) = self.active.lock().unwrap().remove(task_id) {
            h.cancel_flag.store(true, Ordering::Relaxed);
        }
        self.live.lock().unwrap().remove(task_id);
        if delete_file {
            if let Some(t) = existing {
                let p = Path::new(&t.save_path);
                if p.is_file() {
                    let _ = std::fs::remove_file(p);
                } else if p.is_dir() {
                    let _ = std::fs::remove_dir_all(p);
                }
            }
        }
        cleanup_task_temp_files(task_id);
        let _ = self.storage.delete_task(task_id);
        self.wake.notify_one();
    }

    pub fn pause_all(&self) {
        let ids: Vec<String> = self.active.lock().unwrap().keys().cloned().collect();
        for id in ids {
            self.pause(&id);
        }
    }

    pub fn resume_all(&self) {
        if let Ok(paused) = self.storage.list_tasks_by_status("paused") {
            for t in paused {
                self.resume(&t.id);
            }
        }
    }

    pub fn set_task_speed_limit(&self, task_id: &str, bytes_per_sec: u64) {
        if let Some(h) = self.active.lock().unwrap().get(task_id) {
            h.task_limiter.set_rate(bytes_per_sec);
        }
        let _ = self.storage.update_task_speed_limit(task_id, bytes_per_sec);
    }

    pub fn update_task_destination(
        &self,
        task_id: &str,
        filename: Option<&str>,
        save_folder: Option<&str>,
    ) -> Result<String, String> {
        let task = self
            .storage
            .get_task(task_id)
            .map_err(|e| e.to_string())?
            .ok_or("Task not found")?;
        let old_path = PathBuf::from(&task.save_path);
        let cur_folder = old_path
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| PathBuf::from(self.get_settings().downloads_folder));
        let new_folder = save_folder
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .unwrap_or(cur_folder);
        let new_name = filename
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .map(sanitize_filename)
            .unwrap_or_else(|| task.filename.clone());

        std::fs::create_dir_all(&new_folder).map_err(|e| e.to_string())?;
        let mut new_path = new_folder.join(&new_name);

        if let Some(h) = self.active.lock().unwrap().get(task_id) {
            *h.dynamic_save_path.lock().unwrap() = new_path.clone();
        }
        if task.status == "completed" && old_path.exists() && old_path != new_path {
            new_path = get_unique_filepath(&new_path);
            if std::fs::rename(&old_path, &new_path).is_err() {
                if old_path.is_file() {
                    std::fs::copy(&old_path, &new_path).map_err(|e| e.to_string())?;
                    let _ = std::fs::remove_file(&old_path);
                }
            }
        }
        let final_name = new_path
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(&new_name)
            .to_string();
        let final_str = new_path.to_string_lossy().to_string();
        self.storage
            .update_task_destination(task_id, &final_str, &final_name)
            .map_err(|e| e.to_string())?;
        Ok(final_str)
    }

    pub fn refresh_task_url(
        &self,
        task_id: Option<&str>,
        new_url: &str,
        cookies: Option<&str>,
        referrer: Option<&str>,
        user_agent: Option<&str>,
        suggested_filename: Option<&str>,
    ) -> Result<Option<String>, String> {
        let target = if let Some(id) = task_id {
            self.storage.get_task(id).map_err(|e| e.to_string())?
        } else {
            let expired = self
                .storage
                .list_tasks_by_status("expired")
                .map_err(|e| e.to_string())?;
            expired
                .iter()
                .find(|t| {
                    referrer.is_some_and(|r| !r.is_empty() && t.referrer == r)
                        || suggested_filename
                            .is_some_and(|f| !f.is_empty() && t.filename == sanitize_filename(f))
                })
                .cloned()
                .or_else(|| expired.into_iter().next())
        };

        let Some(task) = target else {
            return Ok(None);
        };

        let meta_path = get_temp_dir().join(format!("{}.novafetch", task.id));
        if meta_path.exists() {
            if let Ok(raw) = std::fs::read_to_string(&meta_path) {
                if let Ok(mut v) = serde_json::from_str::<serde_json::Value>(&raw) {
                    if let Some(obj) = v.as_object_mut() {
                        obj.insert("url".into(), serde_json::json!(new_url));
                        let _ = std::fs::write(
                            &meta_path,
                            serde_json::to_string_pretty(&v).unwrap_or_default(),
                        );
                    }
                }
            }
        }
        self.storage
            .update_task_url(&task.id, new_url, cookies, referrer, user_agent)
            .map_err(|e| e.to_string())?;
        self.queue_had_work
            .lock()
            .unwrap()
            .insert(task.queue_name, true);
        self.wake.notify_one();
        Ok(Some(task.id))
    }

    pub fn get_live_tasks(&self) -> Vec<DownloadTask> {
        let mut tasks = self.storage.list_tasks().unwrap_or_default();
        let live_map = self.live.lock().unwrap();
        for t in &mut tasks {
            if t.status == "downloading" {
                if let Some(lp) = live_map.get(&t.id) {
                    t.downloaded_bytes = lp.downloaded_bytes;
                    t.file_size = lp.file_size;
                    t.progress = lp.progress;
                    t.speed = lp.speed;
                    t.eta = lp.eta;
                    t.accepts_ranges = lp.accepts_ranges;
                    if let Some(ref f) = lp.filename {
                        t.filename = f.clone();
                    }
                    if let Some(ref sp) = lp.save_path {
                        t.save_path = sp.clone();
                    }
                    t.segments = lp.segments.clone();
                    t.peers = lp.peers;
                }
            }
        }
        tasks
    }

    pub fn get_live_task(&self, id: &str) -> Option<DownloadTask> {
        let mut task = self.storage.get_task(id).ok().flatten()?;
        if task.status == "downloading" {
            if let Some(lp) = self.live.lock().unwrap().get(id) {
                task.downloaded_bytes = lp.downloaded_bytes;
                task.file_size = lp.file_size;
                task.progress = lp.progress;
                task.speed = lp.speed;
                task.eta = lp.eta;
                task.accepts_ranges = lp.accepts_ranges;
                task.segments = lp.segments.clone();
                task.peers = lp.peers;
            }
        }
        Some(task)
    }

    pub fn snapshot(&self) -> DownloadsSnapshot {
        let tasks = self.get_live_tasks();
        let mut stats = AppStats {
            active: 0,
            queued: 0,
            completed: 0,
            paused: 0,
            failed: 0,
            total_speed: 0.0,
            total_tasks: tasks.len(),
        };
        for t in &tasks {
            match t.status.as_str() {
                "downloading" => {
                    stats.active += 1;
                    stats.total_speed += t.speed;
                }
                "queued" => stats.queued += 1,
                "completed" => stats.completed += 1,
                "paused" => stats.paused += 1,
                "error" | "expired" | "cancelled" => stats.failed += 1,
                _ => {}
            }
        }
        DownloadsSnapshot {
            tasks,
            stats,
            queues: self.get_queues(),
            bridge: self.bridge_status.lock().unwrap().clone(),
        }
    }

    pub fn start_scheduler(self: &Arc<Self>) {
        let mgr = self.clone();
        tokio::spawn(async move {
            while mgr.running.load(Ordering::Relaxed) {
                mgr.check_schedule_windows();
                mgr.dispatch_queued();
                tokio::select! {
                    _ = mgr.wake.notified() => {},
                    _ = tokio::time::sleep(Duration::from_millis(750)) => {},
                }
            }
        });
    }

    pub fn shutdown(&self) {
        self.running.store(false, Ordering::Relaxed);
        self.pause_all();
        self.wake.notify_waiters();
    }

    fn check_schedule_windows(&self) {
        let now = Local::now();
        let hhmm = now.format("%H:%M").to_string();
        let stamp = now.format("%Y-%m-%d %H:%M").to_string();
        let queues = self.get_queues();
        let mut trig = self.last_schedule_trigger.lock().unwrap();
        for mut q in queues {
            if !q.start_time.is_empty() && q.start_time == hhmm && !q.active {
                let k = format!("start:{}", q.name);
                if trig.get(&k).map(|s| s.as_str()) != Some(&stamp) {
                    trig.insert(k, stamp.clone());
                    q.active = true;
                    let _ = self.storage.save_queue(&q);
                    self.queue_had_work.lock().unwrap().insert(q.name.clone(), true);
                }
            }
            if !q.stop_time.is_empty() && q.stop_time == hhmm && q.active {
                let k = format!("stop:{}", q.name);
                if trig.get(&k).map(|s| s.as_str()) != Some(&stamp) {
                    trig.insert(k, stamp.clone());
                    q.active = false;
                    let _ = self.storage.save_queue(&q);
                    let to_pause: Vec<String> = self
                        .active
                        .lock()
                        .unwrap()
                        .iter()
                        .filter(|(_, h)| h.queue_name == q.name)
                        .map(|(id, _)| id.clone())
                        .collect();
                    drop(trig);
                    for tid in to_pause {
                        self.pause(&tid);
                    }
                    return;
                }
            }
        }
    }

    fn dispatch_queued(self: &Arc<Self>) {
        let Ok(queued) = self.storage.list_tasks_by_status("queued") else {
            return;
        };
        let queues = self.get_queues();
        let mut active_counts: HashMap<String, usize> = HashMap::new();
        let active_ids: Vec<String>;
        {
            let act = self.active.lock().unwrap();
            active_ids = act.keys().cloned().collect();
            for h in act.values() {
                *active_counts.entry(h.queue_name.clone()).or_insert(0) += 1;
            }
        }

        let mut queued_counts: HashMap<String, usize> = HashMap::new();
        for t in &queued {
            *queued_counts.entry(t.queue_name.clone()).or_insert(0) += 1;
        }

        let mut to_start = Vec::new();
        for task in queued {
            let Some(cfg) = queues.iter().find(|q| q.name == task.queue_name) else {
                continue;
            };
            if !cfg.active || active_ids.contains(&task.id) {
                continue;
            }
            let cnt = active_counts.entry(cfg.name.clone()).or_insert(0);
            if *cnt < cfg.max_concurrent as usize {
                *cnt += 1;
                to_start.push(task);
            }
        }

        let mut actions = Vec::new();
        {
            let mut hw = self.queue_had_work.lock().unwrap();
            for q in &queues {
                let a = active_counts.get(&q.name).copied().unwrap_or(0);
                let qc = queued_counts.get(&q.name).copied().unwrap_or(0);
                if hw.get(&q.name).copied().unwrap_or(false) && a == 0 && qc == 0 {
                    hw.insert(q.name.clone(), false);
                    if !q.completion_action.is_empty() && q.completion_action != "Do Nothing" {
                        actions.push((q.name.clone(), q.completion_action.clone()));
                    }
                }
            }
        }

        for task in to_start {
            self.spawn_task(task);
        }
        if let Some(cb) = self.completion_action_cb.lock().unwrap().clone() {
            for (qn, act) in actions {
                cb(qn, act);
            }
        }
    }

    fn spawn_task(self: &Arc<Self>, task: DownloadTask) {
        let tid = task.id.clone();
        let pause_flag = Arc::new(AtomicBool::new(false));
        let cancel_flag = Arc::new(AtomicBool::new(false));
        let dynamic_save_path = Arc::new(Mutex::new(PathBuf::from(&task.save_path)));
        let task_limiter = RateLimiter::new(task.speed_limit);

        {
            let mut act = self.active.lock().unwrap();
            if act.contains_key(&tid) {
                return;
            }
            act.insert(
                tid.clone(),
                ActiveHandle {
                    queue_name: task.queue_name.clone(),
                    pause_flag: pause_flag.clone(),
                    cancel_flag: cancel_flag.clone(),
                    dynamic_save_path: dynamic_save_path.clone(),
                    task_limiter: task_limiter.clone(),
                },
            );
        }

        let _ = self.storage.update_task_status(&tid, "downloading", "");
        let mgr = self.clone();

        tokio::spawn(async move {
            let mgr_prog = mgr.clone();
            let tid_prog = tid.clone();
            let progress_cb = move |p: DownloadProgress| {
                let patch = LivePatch {
                    downloaded_bytes: p.downloaded_bytes,
                    file_size: p.file_size,
                    progress: p.progress,
                    speed: p.speed,
                    eta: p.eta,
                    accepts_ranges: p.accepts_ranges,
                    filename: p.filename.clone(),
                    save_path: p.save_path.clone(),
                    segments: p.segments,
                    peers: p.peers,
                };
                mgr_prog.live.lock().unwrap().insert(tid_prog.clone(), patch);

                let should_persist = {
                    let mut last = mgr_prog.last_db_write.lock().unwrap();
                    let now = Instant::now();
                    if last
                        .get(&tid_prog)
                        .map(|t| now.duration_since(*t) >= Duration::from_secs(2))
                        .unwrap_or(true)
                    {
                        last.insert(tid_prog.clone(), now);
                        true
                    } else {
                        false
                    }
                };
                if should_persist {
                    let _ = mgr_prog.storage.update_task_progress(
                        &tid_prog,
                        p.downloaded_bytes,
                        p.file_size,
                        p.progress,
                        p.speed,
                        p.eta,
                        p.accepts_ranges,
                        &p.etag,
                        &p.last_modified,
                        p.filename.as_deref(),
                        p.filename.as_deref(),
                        p.save_path.as_deref(),
                    );
                }
            };

            let outcome = if is_torrent_url(&task.url) {
                let save_folder = Path::new(&task.save_path)
                    .parent()
                    .map(|p| p.to_path_buf())
                    .unwrap_or_else(|| PathBuf::from(mgr.get_settings().downloads_folder));
                run_torrent_download(
                    task.id.clone(),
                    task.url.clone(),
                    save_folder,
                    mgr.global_limiter.clone(),
                    task_limiter,
                    pause_flag,
                    cancel_flag,
                    progress_cb,
                )
                .await
            } else if task.is_video {
                let save_dir = Path::new(&task.save_path)
                    .parent()
                    .map(|p| p.to_path_buf())
                    .unwrap_or_else(|| PathBuf::from(mgr.get_settings().downloads_folder));
                run_video_download(
                    task.id.clone(),
                    task.url.clone(),
                    save_dir,
                    task.filename.clone(),
                    task.format_id.clone(),
                    task.cookies.clone(),
                    task.referrer.clone(),
                    task.user_agent.clone(),
                    mgr.global_limiter.clone(),
                    task_limiter,
                    pause_flag,
                    cancel_flag,
                    progress_cb,
                )
                .await
            } else {
                run_http_download(
                    HttpTaskConfig {
                        task_id: task.id.clone(),
                        url: task.url.clone(),
                        save_path: PathBuf::from(&task.save_path),
                        num_connections: task.connections,
                        cookies: task.cookies.clone(),
                        referrer: task.referrer.clone(),
                        user_agent: task.user_agent.clone(),
                        global_limiter: mgr.global_limiter.clone(),
                        task_limiter,
                        pause_flag,
                        cancel_flag,
                        dynamic_save_path,
                        min_split_bytes: 0,
                    },
                    progress_cb,
                )
                .await
            };

            mgr.active.lock().unwrap().remove(&tid);
            mgr.live.lock().unwrap().remove(&tid);
            mgr.last_db_write.lock().unwrap().remove(&tid);

            if mgr.storage.get_task(&tid).ok().flatten().is_none() {
                mgr.wake.notify_one();
                return;
            }

            match outcome {
                DownloadOutcome::Completed {
                    final_path,
                    final_filename,
                    final_title,
                    file_size,
                    accepts_ranges,
                } => {
                    let _ = mgr.storage.update_task_completed(
                        &tid,
                        &final_path,
                        &final_filename,
                        &final_title,
                        file_size,
                        accepts_ranges,
                    );
                }
                DownloadOutcome::Paused => {
                    let _ = mgr.storage.update_task_status(&tid, "paused", "");
                }
                DownloadOutcome::Cancelled => {
                    let _ = mgr.storage.update_task_status(&tid, "cancelled", "");
                }
                DownloadOutcome::Expired(msg) => {
                    let _ = mgr.storage.update_task_status(&tid, "expired", &msg);
                }
                DownloadOutcome::Failed(msg) => {
                    if task.is_video && msg.contains("Unsupported URL") {
                        let _ = mgr.storage.mark_non_video(&tid);
                    } else {
                        let _ = mgr.storage.update_task_status(&tid, "error", &msg);
                    }
                }
            }
            mgr.wake.notify_one();
        });
    }
}
