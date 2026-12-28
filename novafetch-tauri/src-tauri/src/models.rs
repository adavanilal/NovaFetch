use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SegmentInfo {
    pub index: usize,
    pub start: u64,
    pub end: u64,
    pub downloaded: u64,
    pub status: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DownloadTask {
    pub id: String,
    pub url: String,
    pub title: String,
    pub filename: String,
    pub save_path: String,
    pub file_size: u64,
    pub downloaded_bytes: u64,
    pub progress: f64,
    pub speed: f64,
    pub eta: u64,
    pub status: String,
    pub is_video: bool,
    pub connections: u32,
    pub category: String,
    pub referrer: String,
    #[serde(skip_serializing)]
    pub cookies: String,
    pub user_agent: String,
    pub format_id: String,
    pub error_message: String,
    pub queue_name: String,
    pub speed_limit: u64,
    pub accepts_ranges: bool,
    pub etag: String,
    pub last_modified: String,
    pub created_at: f64,
    pub updated_at: f64,
    #[serde(default)]
    pub segments: Vec<SegmentInfo>,
    #[serde(default)]
    pub peers: Option<usize>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QueueConfig {
    pub name: String,
    pub active: bool,
    pub max_concurrent: u32,
    pub start_time: String,
    pub stop_time: String,
    pub completion_action: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSettings {
    pub downloads_folder: String,
    pub default_connections: u32,
    pub global_speed_limit: u64,
    pub clipboard_monitor: bool,
    pub theme: String,
    pub extension_ids: Vec<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SettingsPatch {
    pub downloads_folder: Option<String>,
    pub default_connections: Option<u32>,
    pub global_speed_limit: Option<u64>,
    pub clipboard_monitor: Option<bool>,
    pub theme: Option<String>,
    pub extension_ids: Option<Vec<String>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BridgeStatus {
    pub online: bool,
    pub host: String,
    pub port: u16,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppStats {
    pub active: usize,
    pub queued: usize,
    pub completed: usize,
    pub paused: usize,
    pub failed: usize,
    pub total_speed: f64,
    pub total_tasks: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DownloadsSnapshot {
    pub tasks: Vec<DownloadTask>,
    pub stats: AppStats,
    pub queues: Vec<QueueConfig>,
    pub bridge: BridgeStatus,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct EnqueueRequest {
    pub url: String,
    pub filename: Option<String>,
    pub save_folder: Option<String>,
    pub connections: Option<u32>,
    pub format_id: Option<String>,
    pub queue_name: Option<String>,
    pub speed_limit: Option<u64>,
    pub is_video: Option<bool>,
    pub referrer: Option<String>,
    pub cookies: Option<String>,
    pub user_agent: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VideoFormatOption {
    pub format_id: String,
    pub resolution: String,
    pub ext: String,
    pub label: String,
    pub filesize: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VideoProbeInfo {
    pub title: String,
    pub duration: f64,
    pub uploader: String,
    pub formats: Vec<VideoFormatOption>,
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TorrentProbeInfo {
    pub kind: String,
    pub name: String,
    pub info_hash: String,
    pub total_size: u64,
    pub num_files: usize,
    pub trackers: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HashResult {
    pub algorithm: String,
    pub digest: String,
    pub matched: Option<bool>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SidecarStatus {
    pub yt_dlp_path: Option<String>,
    pub yt_dlp_version: Option<String>,
    pub ffmpeg_path: Option<String>,
}
