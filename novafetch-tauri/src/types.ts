export type TaskStatus =
  | "queued"
  | "downloading"
  | "paused"
  | "completed"
  | "expired"
  | "error"
  | "cancelled";

export type CategoryFilter =
  | "All"
  | "Video"
  | "Music"
  | "Compressed"
  | "Program"
  | "Document"
  | "Torrent"
  | "Other";

export type StatusFilter =
  | "All"
  | "downloading"
  | "queued"
  | "completed"
  | "paused"
  | "expired"
  | "error";

export interface SegmentInfo {
  index: number;
  start: number;
  end: number;
  downloaded: number;
  status: string;
}

export interface DownloadTask {
  id: string;
  url: string;
  title: string;
  filename: string;
  save_path: string;
  file_size: number;
  downloaded_bytes: number;
  progress: number;
  speed: number;
  eta: number;
  status: TaskStatus;
  is_video: boolean;
  connections: number;
  category: string;
  referrer: string;
  user_agent: string;
  format_id: string;
  error_message: string;
  queue_name: string;
  speed_limit: number;
  accepts_ranges: boolean;
  etag: string;
  last_modified: string;
  created_at: number;
  updated_at: number;
  segments: SegmentInfo[];
  peers?: number;
}

export interface QueueConfig {
  name: string;
  active: boolean;
  max_concurrent: number;
  start_time: string;
  stop_time: string;
  completion_action: "Do Nothing" | "Exit NovaFetch" | "Sleep PC" | string;
}

export interface AppSettings {
  downloads_folder: string;
  default_connections: number;
  global_speed_limit: number;
  clipboard_monitor: boolean;
  theme: "dark" | "light";
  extension_ids: string[];
}

export interface BridgeStatus {
  online: boolean;
  host: string;
  port: number;
  error?: string | null;
}

export interface SidecarStatus {
  yt_dlp_path: string | null;
  yt_dlp_version: string | null;
  ffmpeg_path: string | null;
}

export interface AppStats {
  active: number;
  queued: number;
  completed: number;
  paused: number;
  failed: number;
  total_speed: number;
  total_tasks: number;
}

export interface DownloadsSnapshot {
  tasks: DownloadTask[];
  stats: AppStats;
  queues: QueueConfig[];
  bridge: BridgeStatus;
}

export interface EnqueueRequest {
  url: string;
  filename?: string;
  save_folder?: string;
  connections?: number;
  format_id?: string;
  queue_name?: string;
  speed_limit?: number;
  is_video?: boolean;
}

export interface VideoFormatOption {
  format_id: string;
  resolution: string;
  ext: string;
  label: string;
  filesize: number;
}

export interface VideoProbeInfo {
  title: string;
  duration: number;
  uploader: string;
  formats: VideoFormatOption[];
  error?: string | null;
}

export interface TorrentProbeInfo {
  kind: "magnet" | "torrent";
  name: string;
  info_hash: string;
  total_size: number;
  num_files: number;
  trackers: number;
}

export interface HashResult {
  algorithm: string;
  digest: string;
  matched?: boolean | null;
}
