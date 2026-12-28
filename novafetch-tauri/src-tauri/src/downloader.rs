use crate::models::SegmentInfo;
use crate::utils::{
    get_temp_dir, get_unique_filepath, is_unexpected_html, sanitize_filename, RateLimiter,
};
use futures_util::StreamExt;
use regex::Regex;
use reqwest::header::{
    HeaderMap, HeaderName, HeaderValue, ACCEPT_RANGES, CONTENT_DISPOSITION, CONTENT_LENGTH,
    CONTENT_RANGE, CONTENT_TYPE, COOKIE, ETAG, LAST_MODIFIED, RANGE, REFERER, USER_AGENT,
};
use reqwest::Client;
use serde::{Deserialize, Serialize};
use std::fs::{self, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

const MIN_SPLIT_BYTES: u64 = 512 * 1024;
const PROBE_TIMEOUT_SECS: u64 = 25;
const READ_IDLE_TIMEOUT_SECS: u64 = 30;
const CONNECT_TIMEOUT_SECS: u64 = 20;
const MAX_RETRIES: u32 = 8;
const PROGRESS_RESET_BYTES: u64 = 64 * 1024;
const CHECKPOINT_INTERVAL_SECS: u64 = 5;
const DEFAULT_UA: &str =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36";

fn retry_backoff(retries: u32) -> Duration {
    let ms = 400u64.saturating_mul(1u64 << retries.min(4)).min(5000);
    Duration::from_millis(ms)
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckpointData {
    pub task_id: String,
    pub url: String,
    pub file_size: u64,
    pub etag: String,
    pub last_modified: String,
    pub accepts_ranges: bool,
    pub segments: Vec<SegmentInfo>,
}

#[derive(Debug, Clone)]
pub struct DownloadProgress {
    pub downloaded_bytes: u64,
    pub file_size: u64,
    pub progress: f64,
    pub speed: f64,
    pub eta: u64,
    pub accepts_ranges: bool,
    pub etag: String,
    pub last_modified: String,
    pub filename: Option<String>,
    pub save_path: Option<String>,
    pub segments: Vec<SegmentInfo>,
    pub peers: Option<usize>,
}

#[derive(Debug, Clone)]
pub enum DownloadOutcome {
    Completed {
        final_path: String,
        final_filename: String,
        final_title: String,
        file_size: u64,
        accepts_ranges: bool,
    },
    Paused,
    Cancelled,
    Expired(String),
    Failed(String),
}

pub struct HttpTaskConfig {
    pub task_id: String,
    pub url: String,
    pub save_path: PathBuf,
    pub num_connections: u32,
    pub cookies: String,
    pub referrer: String,
    pub user_agent: String,
    pub global_limiter: RateLimiter,
    pub task_limiter: RateLimiter,
    pub pause_flag: Arc<AtomicBool>,
    pub cancel_flag: Arc<AtomicBool>,
    pub dynamic_save_path: Arc<Mutex<PathBuf>>,
    pub min_split_bytes: u64,
}

fn build_headers(config: &HttpTaskConfig, range: Option<&str>) -> HeaderMap {
    let mut map = HeaderMap::new();
    let ua = if config.user_agent.trim().is_empty() {
        DEFAULT_UA
    } else {
        config.user_agent.trim()
    };
    if let Ok(v) = HeaderValue::from_str(ua) {
        map.insert(USER_AGENT, v);
    }
    if !config.cookies.trim().is_empty() {
        if let Ok(v) = HeaderValue::from_str(config.cookies.trim()) {
            map.insert(COOKIE, v);
        }
    }
    if !config.referrer.trim().is_empty() {
        if let Ok(v) = HeaderValue::from_str(config.referrer.trim()) {
            map.insert(REFERER, v);
        }
    }
    if let Some(r) = range {
        if let Ok(v) = HeaderValue::from_str(r) {
            map.insert(RANGE, v);
        }
    }
    let _ = HeaderName::from_static("x-novafetch");
    map
}

fn temp_paths(task_id: &str) -> (PathBuf, PathBuf) {
    let dir = get_temp_dir();
    (
        dir.join(format!("{task_id}.part")),
        dir.join(format!("{task_id}.novafetch")),
    )
}

pub fn cleanup_task_temp_files(task_id: &str) {
    let dir = get_temp_dir();
    for suffix in [
        ".part",
        ".novafetch",
        ".novafetch.tmp",
        ".torrent",
        ".nf_torrent.json",
        ".nf_torrent.json.tmp",
    ] {
        let p = dir.join(format!("{task_id}{suffix}"));
        if p.exists() {
            let _ = fs::remove_file(p);
        }
    }
}

fn save_checkpoint(meta_path: &Path, data: &CheckpointData) {
    if let Ok(raw) = serde_json::to_string_pretty(data) {
        let tmp = meta_path.with_extension("novafetch.tmp");
        if fs::write(&tmp, raw).is_ok() {
            let _ = fs::rename(&tmp, meta_path);
        }
    }
}

fn load_checkpoint(
    meta_path: &Path,
    part_path: &Path,
    file_size: u64,
    etag: &str,
    last_modified: &str,
) -> Option<Vec<SegmentInfo>> {
    if !meta_path.exists() || !part_path.exists() {
        return None;
    }
    let raw = fs::read_to_string(meta_path).ok()?;
    let data: CheckpointData = serde_json::from_str(&raw).ok()?;
    if data.file_size != file_size {
        return None;
    }
    if !etag.is_empty() && !data.etag.is_empty() && data.etag != etag {
        let _ = fs::remove_file(part_path);
        let _ = fs::remove_file(meta_path);
        return None;
    }
    if !last_modified.is_empty()
        && !data.last_modified.is_empty()
        && data.last_modified != last_modified
    {
        let _ = fs::remove_file(part_path);
        let _ = fs::remove_file(meta_path);
        return None;
    }
    if data.segments.is_empty() {
        return None;
    }
    let segs = data
        .segments
        .into_iter()
        .map(|mut s| {
            let total = if s.end >= s.start {
                s.end - s.start + 1
            } else {
                0
            };
            s.status = if s.downloaded >= total {
                "completed".into()
            } else {
                "queued".into()
            };
            s
        })
        .collect();
    Some(segs)
}

fn extract_cd_filename(headers: &HeaderMap) -> Option<String> {
    let cd = headers.get(CONTENT_DISPOSITION)?.to_str().ok()?;
    let re = Regex::new(r#"(?i)filename\*?=(?:UTF-8'')?["']?([^"';\r\n]+)"#).ok()?;
    let caps = re.captures(cd)?;
    let raw = caps.get(1)?.as_str().trim();
    if raw.is_empty() {
        None
    } else {
        Some(sanitize_filename(raw))
    }
}

struct ProbeMeta {
    file_size: u64,
    accepts_ranges: bool,
    etag: String,
    last_modified: String,
    detected_filename: Option<String>,
}

async fn probe_server(
    client: &Client,
    config: &HttpTaskConfig,
    part_path: &Path,
    meta_path: &Path,
) -> Result<ProbeMeta, DownloadOutcome> {
    let mut meta = ProbeMeta {
        file_size: 0,
        accepts_ranges: false,
        etag: String::new(),
        last_modified: String::new(),
        detected_filename: None,
    };

    let head_resp = client
        .head(&config.url)
        .headers(build_headers(config, None))
        .timeout(Duration::from_secs(PROBE_TIMEOUT_SECS))
        .send()
        .await;

    let (mut status, mut headers) = match head_resp {
        Ok(r) => (r.status().as_u16(), r.headers().clone()),
        Err(_) => (0, HeaderMap::new()),
    };

    if status == 403 || status == 410 {
        return Err(DownloadOutcome::Expired(format!("HTTP {status}")));
    }

    if status == 0 || status >= 400 || !headers.contains_key(CONTENT_LENGTH) {
        if let Ok(r2) = client
            .get(&config.url)
            .headers(build_headers(config, Some("bytes=0-0")))
            .timeout(Duration::from_secs(PROBE_TIMEOUT_SECS))
            .send()
            .await
        {
            status = r2.status().as_u16();
            headers = r2.headers().clone();
            if status == 403 || status == 410 {
                return Err(DownloadOutcome::Expired(format!("HTTP {status}")));
            }
        }
    }

    let ctype = headers
        .get(CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let save_str = config.save_path.to_string_lossy();
    if is_unexpected_html(ctype, &save_str) {
        if meta_path.exists() || part_path.exists() {
            return Err(DownloadOutcome::Expired(
                "Server returned HTML page instead of file (link expired)".into(),
            ));
        }
        return Err(DownloadOutcome::Failed(
            "Server returned an HTML page instead of the target file".into(),
        ));
    }

    if let Some(et) = headers.get(ETAG).and_then(|v| v.to_str().ok()) {
        meta.etag = et.to_string();
    }
    if let Some(lm) = headers.get(LAST_MODIFIED).and_then(|v| v.to_str().ok()) {
        meta.last_modified = lm.to_string();
    }
    if let Some(cr) = headers.get(CONTENT_RANGE).and_then(|v| v.to_str().ok()) {
        if let Some(total_s) = cr.rsplit('/').next() {
            if let Ok(total) = total_s.trim().parse::<u64>() {
                meta.file_size = total;
                meta.accepts_ranges = true;
            }
        }
    } else if let Some(cl) = headers.get(CONTENT_LENGTH).and_then(|v| v.to_str().ok()) {
        if let Ok(total) = cl.trim().parse::<u64>() {
            meta.file_size = total;
            let ar = headers
                .get(ACCEPT_RANGES)
                .and_then(|v| v.to_str().ok())
                .unwrap_or("")
                .to_lowercase();
            meta.accepts_ranges = ar.contains("bytes") || status == 206;
        }
    }
    meta.detected_filename = extract_cd_filename(&headers);
    Ok(meta)
}

fn steal_work(segments: &Arc<Mutex<Vec<SegmentInfo>>>, min_split: u64) -> Option<usize> {
    let mut segs = segments.lock().unwrap();
    let mut best_idx = None;
    let mut best_rem = 0u64;
    for (i, s) in segs.iter().enumerate() {
        if s.status == "downloading" && s.end >= s.start {
            let total = s.end - s.start + 1;
            let rem = total.saturating_sub(s.downloaded);
            if rem > best_rem {
                best_rem = rem;
                best_idx = Some(i);
            }
        }
    }
    let idx = best_idx?;
    if best_rem <= min_split {
        return None;
    }
    let half = best_rem / 2;
    let current = segs[idx].start + segs[idx].downloaded;
    let split_point = current + half;
    let old_end = segs[idx].end;
    if split_point <= current || split_point > old_end {
        return None;
    }
    segs[idx].end = split_point - 1;
    let new_index = segs.len();
    segs.push(SegmentInfo {
        index: new_index,
        start: split_point,
        end: old_end,
        downloaded: 0,
        status: "downloading".into(),
    });
    Some(new_index)
}

pub async fn run_http_download<F>(config: HttpTaskConfig, on_progress: F) -> DownloadOutcome
where
    F: Fn(DownloadProgress) + Send + Sync + 'static,
{
    let client = match Client::builder()
        .read_timeout(Duration::from_secs(READ_IDLE_TIMEOUT_SECS))
        .connect_timeout(Duration::from_secs(CONNECT_TIMEOUT_SECS))
        .build()
    {
        Ok(c) => c,
        Err(e) => return DownloadOutcome::Failed(e.to_string()),
    };

    let (part_path, meta_path) = temp_paths(&config.task_id);
    let stop_flag = Arc::new(AtomicBool::new(false));
    let on_progress = Arc::new(on_progress);

    let probe = match probe_server(&client, &config, &part_path, &meta_path).await {
        Ok(m) => m,
        Err(outcome) => return outcome,
    };

    if config.cancel_flag.load(Ordering::Relaxed) {
        cleanup_task_temp_files(&config.task_id);
        return DownloadOutcome::Cancelled;
    }
    if config.pause_flag.load(Ordering::Relaxed) {
        return DownloadOutcome::Paused;
    }

    if let Some(ref detected) = probe.detected_filename {
        let mut p = config.dynamic_save_path.lock().unwrap();
        let parent = p.parent().unwrap_or_else(|| Path::new(".")).to_path_buf();
        *p = parent.join(detected);
    }

    let use_segmented =
        probe.accepts_ranges && probe.file_size > 0 && config.num_connections > 1;
    let downloaded_total = Arc::new(AtomicU64::new(0));
    let fallback_single = Arc::new(AtomicBool::new(false));
    let expired_msg: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let fatal_msg: Arc<Mutex<Option<String>>> = Arc::new(Mutex::new(None));
    let segments_arc: Arc<Mutex<Vec<SegmentInfo>>> = Arc::new(Mutex::new(Vec::new()));
    let mut final_accepts_ranges = probe.accepts_ranges;
    let mut final_file_size = probe.file_size;

    if use_segmented {
        let resumed = load_checkpoint(
            &meta_path,
            &part_path,
            probe.file_size,
            &probe.etag,
            &probe.last_modified,
        );
        let init_segs = if let Some(s) = resumed {
            let done: u64 = s.iter().map(|x| x.downloaded).sum();
            downloaded_total.store(done, Ordering::Relaxed);
            s
        } else {
            if let Some(parent) = part_path.parent() {
                let _ = fs::create_dir_all(parent);
            }
            match OpenOptions::new()
                .create(true)
                .truncate(true)
                .write(true)
                .open(&part_path)
            {
                Ok(mut f) => {
                    if let Err(e) = f.seek(SeekFrom::Start(probe.file_size - 1)) {
                        return DownloadOutcome::Failed(e.to_string());
                    }
                    if let Err(e) = f.write_all(&[0]) {
                        return DownloadOutcome::Failed(e.to_string());
                    }
                }
                Err(e) => return DownloadOutcome::Failed(e.to_string()),
            }
            let conns = (config.num_connections as u64).min(probe.file_size).max(1) as usize;
            let chunk = probe.file_size / conns as u64;
            let mut segs = Vec::with_capacity(conns);
            for i in 0..conns {
                let start = i as u64 * chunk;
                let end = if i < conns - 1 {
                    start + chunk - 1
                } else {
                    probe.file_size - 1
                };
                segs.push(SegmentInfo {
                    index: i,
                    start,
                    end,
                    downloaded: 0,
                    status: "queued".into(),
                });
            }
            segs
        };

        let start_indices: Vec<usize> = init_segs
            .iter()
            .enumerate()
            .filter_map(|(i, s)| {
                let total = s.end - s.start + 1;
                if s.downloaded < total {
                    Some(i)
                } else {
                    None
                }
            })
            .collect();

        {
            let mut g = segments_arc.lock().unwrap();
            *g = init_segs;
            for &i in &start_indices {
                g[i].status = "downloading".into();
            }
        }

        // Progress reporter & periodic checkpoint saver task
        let prog_stop = Arc::new(AtomicBool::new(false));
        let prog_task = {
            let prog_stop = prog_stop.clone();
            let cancel_flag = config.cancel_flag.clone();
            let downloaded_total = downloaded_total.clone();
            let segments_arc = segments_arc.clone();
            let on_progress = on_progress.clone();
            let etag = probe.etag.clone();
            let lm = probe.last_modified.clone();
            let total_size = probe.file_size;
            let dyn_path = config.dynamic_save_path.clone();
            let ckpt_meta_path = meta_path.clone();
            let ckpt_task_id = config.task_id.clone();
            let ckpt_url = config.url.clone();
            tokio::spawn(async move {
                let mut last_bytes = downloaded_total.load(Ordering::Relaxed);
                let mut last_time = Instant::now();
                let mut last_ckpt = Instant::now();
                let mut speed = 0.0f64;
                while !prog_stop.load(Ordering::Relaxed) {
                    tokio::time::sleep(Duration::from_millis(250)).await;
                    let now = Instant::now();
                    let dt = now.duration_since(last_time).as_secs_f64();
                    let dl = downloaded_total.load(Ordering::Relaxed);
                    if dt >= 0.25 {
                        let inst = dl.saturating_sub(last_bytes) as f64 / dt;
                        speed = if speed > 0.0 {
                            0.7 * speed + 0.3 * inst
                        } else {
                            inst
                        };
                        last_bytes = dl;
                        last_time = now;
                    }
                    let eta = if speed > 10.0 && total_size > dl {
                        ((total_size - dl) as f64 / speed) as u64
                    } else {
                        0
                    };
                    let pct = if total_size > 0 {
                        (dl as f64 / total_size as f64 * 100.0).min(100.0)
                    } else {
                        0.0
                    };
                    let cur_path = dyn_path.lock().unwrap().clone();
                    let fname = cur_path
                        .file_name()
                        .and_then(|s| s.to_str())
                        .map(|s| s.to_string());
                    let segs_snap = segments_arc.lock().unwrap().clone();
                    if !cancel_flag.load(Ordering::Relaxed)
                        && now.duration_since(last_ckpt)
                            >= Duration::from_secs(CHECKPOINT_INTERVAL_SECS)
                    {
                        last_ckpt = now;
                        save_checkpoint(
                            &ckpt_meta_path,
                            &CheckpointData {
                                task_id: ckpt_task_id.clone(),
                                url: ckpt_url.clone(),
                                file_size: total_size,
                                etag: etag.clone(),
                                last_modified: lm.clone(),
                                accepts_ranges: true,
                                segments: segs_snap.clone(),
                            },
                        );
                    }
                    on_progress(DownloadProgress {
                        downloaded_bytes: dl,
                        file_size: total_size,
                        progress: pct,
                        speed,
                        eta,
                        accepts_ranges: true,
                        etag: etag.clone(),
                        last_modified: lm.clone(),
                        filename: fname,
                        save_path: Some(cur_path.to_string_lossy().to_string()),
                        segments: segs_snap,
                        peers: None,
                    });
                }
            })
        };

        let mut handles = Vec::new();
        let headers_base = build_headers(&config, None);
        let min_split = if config.min_split_bytes > 0 {
            config.min_split_bytes
        } else {
            MIN_SPLIT_BYTES
        };

        for seg_idx in start_indices {
            let client = client.clone();
            let url = config.url.clone();
            let headers_base = headers_base.clone();
            let part_path = part_path.clone();
            let meta_path = meta_path.clone();
            let segments_arc = segments_arc.clone();
            let downloaded_total = downloaded_total.clone();
            let stop_flag = stop_flag.clone();
            let pause_flag = config.pause_flag.clone();
            let cancel_flag = config.cancel_flag.clone();
            let fallback_single = fallback_single.clone();
            let expired_msg = expired_msg.clone();
            let fatal_msg = fatal_msg.clone();
            let g_lim = config.global_limiter.clone();
            let t_lim = config.task_limiter.clone();
            let save_path_str = config.save_path.to_string_lossy().to_string();

            handles.push(tokio::spawn(async move {
                let mut current_idx = Some(seg_idx);
                let mut retries: u32 = 0;

                while let Some(idx) = current_idx {
                    if stop_flag.load(Ordering::Relaxed)
                        || pause_flag.load(Ordering::Relaxed)
                        || cancel_flag.load(Ordering::Relaxed)
                    {
                        break;
                    }
                    let (cur_offset, seg_end) = {
                        let mut g = segments_arc.lock().unwrap();
                        let s = &mut g[idx];
                        let cur = s.start + s.downloaded;
                        if cur > s.end {
                            s.status = "completed".into();
                            current_idx = steal_work(&segments_arc, min_split);
                            continue;
                        }
                        s.status = "downloading".into();
                        (cur, s.end)
                    };

                    let mut req_headers = headers_base.clone();
                    if let Ok(rv) = HeaderValue::from_str(&format!("bytes={cur_offset}-{seg_end}")) {
                        req_headers.insert(RANGE, rv);
                    }

                    let resp_res = client.get(&url).headers(req_headers).send().await;
                    let resp = match resp_res {
                        Ok(r) => r,
                        Err(e) => {
                            if retries < MAX_RETRIES
                                && !stop_flag.load(Ordering::Relaxed)
                                && !pause_flag.load(Ordering::Relaxed)
                                && !cancel_flag.load(Ordering::Relaxed)
                            {
                                retries += 1;
                                tokio::time::sleep(retry_backoff(retries)).await;
                                continue;
                            }
                            let mut g = segments_arc.lock().unwrap();
                            g[idx].status = "failed".into();
                            *fatal_msg.lock().unwrap() = Some(e.to_string());
                            break;
                        }
                    };

                    let status = resp.status().as_u16();
                    let ctype = resp
                        .headers()
                        .get(CONTENT_TYPE)
                        .and_then(|v| v.to_str().ok())
                        .unwrap_or("")
                        .to_string();

                    if status == 403 || status == 410 {
                        let mut g = segments_arc.lock().unwrap();
                        g[idx].status = "failed".into();
                        *expired_msg.lock().unwrap() = Some(format!("HTTP {status}"));
                        stop_flag.store(true, Ordering::Relaxed);
                        break;
                    }

                    if status == 200 {
                        if is_unexpected_html(&ctype, &save_path_str) {
                            let mut g = segments_arc.lock().unwrap();
                            g[idx].status = "failed".into();
                            *expired_msg.lock().unwrap() = Some(
                                "Server returned HTML page instead of file".into(),
                            );
                            stop_flag.store(true, Ordering::Relaxed);
                            break;
                        }
                        if downloaded_total.load(Ordering::Relaxed) > 0 || meta_path.exists() {
                            let mut g = segments_arc.lock().unwrap();
                            g[idx].status = "failed".into();
                            *expired_msg.lock().unwrap() =
                                Some("Server returned HTTP 200 mid-download".into());
                            stop_flag.store(true, Ordering::Relaxed);
                            break;
                        }
                        fallback_single.store(true, Ordering::Relaxed);
                        stop_flag.store(true, Ordering::Relaxed);
                        break;
                    }

                    if status != 206 {
                        if (status == 429 || status >= 500)
                            && retries < MAX_RETRIES
                            && !stop_flag.load(Ordering::Relaxed)
                            && !pause_flag.load(Ordering::Relaxed)
                            && !cancel_flag.load(Ordering::Relaxed)
                        {
                            retries += 1;
                            tokio::time::sleep(retry_backoff(retries)).await;
                            continue;
                        }
                        let mut g = segments_arc.lock().unwrap();
                        g[idx].status = "failed".into();
                        *fatal_msg.lock().unwrap() = Some(format!("HTTP {status}"));
                        break;
                    }

                    if is_unexpected_html(&ctype, &save_path_str) {
                        let mut g = segments_arc.lock().unwrap();
                        g[idx].status = "failed".into();
                        *expired_msg.lock().unwrap() =
                            Some("Server returned HTML page instead of file".into());
                        stop_flag.store(true, Ordering::Relaxed);
                        break;
                    }

                    let mut file = match OpenOptions::new().read(true).write(true).open(&part_path) {
                        Ok(f) => f,
                        Err(e) => {
                            let mut g = segments_arc.lock().unwrap();
                            g[idx].status = "failed".into();
                            *fatal_msg.lock().unwrap() = Some(e.to_string());
                            break;
                        }
                    };
                    if let Err(e) = file.seek(SeekFrom::Start(cur_offset)) {
                        let mut g = segments_arc.lock().unwrap();
                        g[idx].status = "failed".into();
                        *fatal_msg.lock().unwrap() = Some(e.to_string());
                        break;
                    }

                    let mut stream = resp.bytes_stream();
                    let mut seg_failed = false;
                    let mut disk_failed = false;
                    let mut attempt_bytes: u64 = 0;
                    while let Some(chunk_res) = stream.next().await {
                        if stop_flag.load(Ordering::Relaxed)
                            || pause_flag.load(Ordering::Relaxed)
                            || cancel_flag.load(Ordering::Relaxed)
                        {
                            seg_failed = true;
                            break;
                        }
                        let chunk = match chunk_res {
                            Ok(c) => c,
                            Err(e) => {
                                *fatal_msg.lock().unwrap() = Some(e.to_string());
                                seg_failed = true;
                                break;
                            }
                        };
                        if chunk.is_empty() {
                            continue;
                        }
                        let slice_len = {
                            let g = segments_arc.lock().unwrap();
                            let s = &g[idx];
                            let current = s.start + s.downloaded;
                            if current > s.end {
                                break;
                            }
                            let allowed = (s.end - current + 1) as usize;
                            chunk.len().min(allowed)
                        };
                        if slice_len == 0 {
                            break;
                        }
                        if let Err(e) = file.write_all(&chunk[..slice_len]) {
                            *fatal_msg.lock().unwrap() = Some(e.to_string());
                            seg_failed = true;
                            disk_failed = true;
                            break;
                        }
                        attempt_bytes += slice_len as u64;
                        downloaded_total.fetch_add(slice_len as u64, Ordering::Relaxed);
                        let done_now = {
                            let mut g = segments_arc.lock().unwrap();
                            let s = &mut g[idx];
                            s.downloaded += slice_len as u64;
                            let total = s.end - s.start + 1;
                            if s.downloaded >= total {
                                s.status = "completed".into();
                                true
                            } else {
                                false
                            }
                        };
                        t_lim.consume(slice_len, &cancel_flag).await;
                        g_lim.consume(slice_len, &cancel_flag).await;
                        if done_now {
                            break;
                        }
                    }

                    let _ = file.flush();
                    let completed_seg = {
                        let g = segments_arc.lock().unwrap();
                        let s = &g[idx];
                        let total = s.end - s.start + 1;
                        s.downloaded >= total
                    };

                    if completed_seg {
                        let mut g = segments_arc.lock().unwrap();
                        g[idx].status = "completed".into();
                        retries = 0;
                        drop(g);
                        current_idx = steal_work(&segments_arc, min_split);
                        continue;
                    }

                    if stop_flag.load(Ordering::Relaxed)
                        || pause_flag.load(Ordering::Relaxed)
                        || cancel_flag.load(Ordering::Relaxed)
                    {
                        break;
                    }

                    if !disk_failed {
                        if attempt_bytes >= PROGRESS_RESET_BYTES {
                            retries = 0;
                            tokio::time::sleep(Duration::from_millis(250)).await;
                            continue;
                        }
                        if retries < MAX_RETRIES {
                            retries += 1;
                            if !seg_failed {
                                *fatal_msg.lock().unwrap() = Some(
                                    "Server closed connection before segment completed".into(),
                                );
                            }
                            tokio::time::sleep(retry_backoff(retries)).await;
                            continue;
                        }
                    }

                    if !seg_failed {
                        let mut fm = fatal_msg.lock().unwrap();
                        if fm.is_none() {
                            *fm = Some("Server closed connection before segment completed".into());
                        }
                    }
                    let mut g = segments_arc.lock().unwrap();
                    if g[idx].status != "completed" {
                        g[idx].status = "failed".into();
                    }
                    break;
                }
            }));
        }

        for h in handles {
            let _ = h.await;
        }
        prog_stop.store(true, Ordering::Relaxed);
        let _ = prog_task.await;

        if fallback_single.load(Ordering::Relaxed)
            && downloaded_total.load(Ordering::Relaxed) == 0
            && expired_msg.lock().unwrap().is_none()
            && !config.pause_flag.load(Ordering::Relaxed)
            && !config.cancel_flag.load(Ordering::Relaxed)
        {
            cleanup_task_temp_files(&config.task_id);
            segments_arc.lock().unwrap().clear();
            final_accepts_ranges = false;
            downloaded_total.store(0, Ordering::Relaxed);
        } else {
            let segs_snap = segments_arc.lock().unwrap().clone();
            let ckpt = CheckpointData {
                task_id: config.task_id.clone(),
                url: config.url.clone(),
                file_size: probe.file_size,
                etag: probe.etag.clone(),
                last_modified: probe.last_modified.clone(),
                accepts_ranges: true,
                segments: segs_snap.clone(),
            };
            if config.cancel_flag.load(Ordering::Relaxed) {
                cleanup_task_temp_files(&config.task_id);
                return DownloadOutcome::Cancelled;
            }
            if let Some(msg) = expired_msg.lock().unwrap().clone() {
                save_checkpoint(&meta_path, &ckpt);
                return DownloadOutcome::Expired(msg);
            }
            if config.pause_flag.load(Ordering::Relaxed) {
                save_checkpoint(&meta_path, &ckpt);
                return DownloadOutcome::Paused;
            }
            let sum_dl: u64 = segs_snap.iter().map(|s| s.downloaded).sum();
            let any_incomplete = segs_snap.iter().any(|s| {
                let total = s.end - s.start + 1;
                s.status != "completed" || s.downloaded != total
            });
            if any_incomplete || sum_dl != probe.file_size {
                save_checkpoint(&meta_path, &ckpt);
                let msg = fatal_msg
                    .lock()
                    .unwrap()
                    .clone()
                    .unwrap_or_else(|| "Incomplete or failed segment(s)".into());
                return DownloadOutcome::Failed(msg);
            }
            return finalize_part_file(&config, &part_path, probe.file_size, true);
        }
    }

    // ── Single-stream download / fallback (with ETag-validated Range resume) ──
    let mut start_byte = 0u64;
    let mut append_mode = false;
    if part_path.exists() && final_accepts_ranges {
        let mut etag_ok = true;
        if meta_path.exists() {
            if let Ok(raw) = fs::read_to_string(&meta_path) {
                if let Ok(saved) = serde_json::from_str::<CheckpointData>(&raw) {
                    if !probe.etag.is_empty() && !saved.etag.is_empty() && saved.etag != probe.etag
                    {
                        etag_ok = false;
                    }
                    if !probe.last_modified.is_empty()
                        && !saved.last_modified.is_empty()
                        && saved.last_modified != probe.last_modified
                    {
                        etag_ok = false;
                    }
                    if probe.file_size > 0
                        && saved.file_size > 0
                        && saved.file_size != probe.file_size
                    {
                        etag_ok = false;
                    }
                } else {
                    etag_ok = false;
                }
            }
        }
        if etag_ok {
            let existing_len = fs::metadata(&part_path).map(|m| m.len()).unwrap_or(0);
            if existing_len > 0 && (final_file_size == 0 || existing_len < final_file_size) {
                start_byte = existing_len;
                append_mode = true;
            }
        } else {
            cleanup_task_temp_files(&config.task_id);
        }
    }

    let mut single_retries: u32 = 0;
    let mut dl = start_byte;
    let mut last_emit = Instant::now();
    let mut last_ckpt = Instant::now();
    let mut last_bytes = dl;
    let mut speed = 0.0f64;

    loop {
        if config.cancel_flag.load(Ordering::Relaxed) {
            cleanup_task_temp_files(&config.task_id);
            return DownloadOutcome::Cancelled;
        }
        if config.pause_flag.load(Ordering::Relaxed) {
            save_checkpoint(
                &meta_path,
                &CheckpointData {
                    task_id: config.task_id.clone(),
                    url: config.url.clone(),
                    file_size: final_file_size,
                    etag: probe.etag.clone(),
                    last_modified: probe.last_modified.clone(),
                    accepts_ranges: final_accepts_ranges,
                    segments: vec![],
                },
            );
            return DownloadOutcome::Paused;
        }

        let range_hdr = if append_mode && start_byte > 0 {
            Some(format!("bytes={start_byte}-"))
        } else {
            None
        };
        let resp = match client
            .get(&config.url)
            .headers(build_headers(&config, range_hdr.as_deref()))
            .send()
            .await
        {
            Ok(r) => r,
            Err(e) => {
                if final_accepts_ranges && single_retries < MAX_RETRIES {
                    single_retries += 1;
                    tokio::time::sleep(retry_backoff(single_retries)).await;
                    continue;
                }
                if start_byte > 0 || dl > 0 {
                    save_checkpoint(
                        &meta_path,
                        &CheckpointData {
                            task_id: config.task_id.clone(),
                            url: config.url.clone(),
                            file_size: final_file_size,
                            etag: probe.etag.clone(),
                            last_modified: probe.last_modified.clone(),
                            accepts_ranges: final_accepts_ranges,
                            segments: vec![],
                        },
                    );
                }
                return DownloadOutcome::Failed(e.to_string());
            }
        };

        let status = resp.status().as_u16();
        if status == 403 || status == 410 {
            return DownloadOutcome::Expired(format!("HTTP {status}"));
        }
        if (status == 429 || status >= 500) && single_retries < MAX_RETRIES {
            single_retries += 1;
            tokio::time::sleep(retry_backoff(single_retries)).await;
            continue;
        }
        if status == 200 && append_mode {
            start_byte = 0;
            dl = 0;
            last_bytes = 0;
            append_mode = false;
        }
        if status != 200 && status != 206 {
            return DownloadOutcome::Failed(format!("Server returned HTTP {status}"));
        }

        let ctype = resp
            .headers()
            .get(CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        let save_str = config.save_path.to_string_lossy();
        if is_unexpected_html(ctype, &save_str) {
            if start_byte > 0 || meta_path.exists() {
                return DownloadOutcome::Expired(
                    "Server returned HTML page instead of file".into(),
                );
            }
            return DownloadOutcome::Failed(
                "Server returned an HTML page instead of the target file".into(),
            );
        }

        if let Some(cl) = resp
            .headers()
            .get(CONTENT_LENGTH)
            .and_then(|v| v.to_str().ok())
            .and_then(|s| s.parse::<u64>().ok())
        {
            let expected_total = cl + start_byte;
            if final_file_size > 0 && expected_total != final_file_size {
                if start_byte > 0 || meta_path.exists() {
                    return DownloadOutcome::Expired("File size changed on server".into());
                }
                return DownloadOutcome::Failed(format!(
                    "Content-Length mismatch: expected {final_file_size}, got {expected_total}"
                ));
            }
            if final_file_size == 0 {
                final_file_size = expected_total;
            }
        }

        let mut file = match OpenOptions::new()
            .create(true)
            .write(true)
            .append(append_mode)
            .truncate(!append_mode)
            .open(&part_path)
        {
            Ok(f) => f,
            Err(e) => return DownloadOutcome::Failed(e.to_string()),
        };

        let mut attempt_bytes: u64 = 0;
        let mut stream_err: Option<String> = None;
        let mut stream = resp.bytes_stream();

        while let Some(chunk_res) = stream.next().await {
            if config.cancel_flag.load(Ordering::Relaxed) {
                cleanup_task_temp_files(&config.task_id);
                return DownloadOutcome::Cancelled;
            }
            if config.pause_flag.load(Ordering::Relaxed) {
                let _ = file.flush();
                save_checkpoint(
                    &meta_path,
                    &CheckpointData {
                        task_id: config.task_id.clone(),
                        url: config.url.clone(),
                        file_size: final_file_size,
                        etag: probe.etag.clone(),
                        last_modified: probe.last_modified.clone(),
                        accepts_ranges: final_accepts_ranges,
                        segments: vec![],
                    },
                );
                return DownloadOutcome::Paused;
            }
            let chunk = match chunk_res {
                Ok(c) => c,
                Err(e) => {
                    stream_err = Some(e.to_string());
                    break;
                }
            };
            if let Err(e) = file.write_all(&chunk) {
                return DownloadOutcome::Failed(e.to_string());
            }
            attempt_bytes += chunk.len() as u64;
            dl += chunk.len() as u64;
            config
                .task_limiter
                .consume(chunk.len(), &config.cancel_flag)
                .await;
            config
                .global_limiter
                .consume(chunk.len(), &config.cancel_flag)
                .await;

            let now = Instant::now();
            let dt = now.duration_since(last_emit).as_secs_f64();
            if dt >= 0.25 {
                let inst = dl.saturating_sub(last_bytes) as f64 / dt;
                speed = if speed > 0.0 {
                    0.7 * speed + 0.3 * inst
                } else {
                    inst
                };
                last_bytes = dl;
                last_emit = now;
                let eta = if speed > 10.0 && final_file_size > dl {
                    ((final_file_size - dl) as f64 / speed) as u64
                } else {
                    0
                };
                let pct = if final_file_size > 0 {
                    (dl as f64 / final_file_size as f64 * 100.0).min(100.0)
                } else {
                    0.0
                };
                if now.duration_since(last_ckpt) >= Duration::from_secs(CHECKPOINT_INTERVAL_SECS) {
                    last_ckpt = now;
                    save_checkpoint(
                        &meta_path,
                        &CheckpointData {
                            task_id: config.task_id.clone(),
                            url: config.url.clone(),
                            file_size: final_file_size,
                            etag: probe.etag.clone(),
                            last_modified: probe.last_modified.clone(),
                            accepts_ranges: final_accepts_ranges,
                            segments: vec![],
                        },
                    );
                }
                let cur_path = config.dynamic_save_path.lock().unwrap().clone();
                on_progress(DownloadProgress {
                    downloaded_bytes: dl,
                    file_size: final_file_size,
                    progress: pct,
                    speed,
                    eta,
                    accepts_ranges: final_accepts_ranges,
                    etag: probe.etag.clone(),
                    last_modified: probe.last_modified.clone(),
                    filename: cur_path
                        .file_name()
                        .and_then(|s| s.to_str())
                        .map(|s| s.to_string()),
                    save_path: Some(cur_path.to_string_lossy().to_string()),
                    segments: vec![],
                    peers: None,
                });
            }
        }

        let _ = file.flush();
        let incomplete = final_file_size > 0 && dl < final_file_size;
        if stream_err.is_none() && !incomplete {
            break;
        }
        if final_accepts_ranges && incomplete {
            start_byte = dl;
            append_mode = true;
            if attempt_bytes >= PROGRESS_RESET_BYTES {
                single_retries = 0;
                tokio::time::sleep(Duration::from_millis(250)).await;
                continue;
            }
            if single_retries < MAX_RETRIES {
                single_retries += 1;
                tokio::time::sleep(retry_backoff(single_retries)).await;
                continue;
            }
        }
        save_checkpoint(
            &meta_path,
            &CheckpointData {
                task_id: config.task_id.clone(),
                url: config.url.clone(),
                file_size: final_file_size,
                etag: probe.etag.clone(),
                last_modified: probe.last_modified.clone(),
                accepts_ranges: final_accepts_ranges,
                segments: vec![],
            },
        );
        if let Some(err) = stream_err {
            return DownloadOutcome::Failed(err);
        }
        return DownloadOutcome::Failed(format!(
            "Incomplete download: received {dl} of {final_file_size} bytes"
        ));
    }

    if final_file_size > 0 && dl != final_file_size {
        return DownloadOutcome::Failed(format!(
            "Incomplete download: received {dl} of {final_file_size} bytes"
        ));
    }

    finalize_part_file(&config, &part_path, dl, final_accepts_ranges)
}

fn finalize_part_file(
    config: &HttpTaskConfig,
    part_path: &Path,
    expected_size: u64,
    accepts_ranges: bool,
) -> DownloadOutcome {
    let actual_size = fs::metadata(part_path).map(|m| m.len()).unwrap_or(0);
    if expected_size > 0 && actual_size != expected_size {
        return DownloadOutcome::Failed(format!(
            "File size mismatch: expected {expected_size}, got {actual_size}"
        ));
    }
    let desired = config.dynamic_save_path.lock().unwrap().clone();
    if let Some(parent) = desired.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let target = get_unique_filepath(&desired);
    if fs::rename(part_path, &target).is_err() {
        if let Err(e) = fs::copy(part_path, &target) {
            return DownloadOutcome::Failed(e.to_string());
        }
        let _ = fs::remove_file(part_path);
    }
    cleanup_task_temp_files(&config.task_id);
    let fname = target
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("download")
        .to_string();
    DownloadOutcome::Completed {
        final_path: target.to_string_lossy().to_string(),
        final_filename: fname.clone(),
        final_title: fname,
        file_size: actual_size,
        accepts_ranges,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::Body;
    use axum::extract::Path;
    use axum::http::{HeaderMap, StatusCode};
    use axum::response::Response;
    use axum::routing::get;
    use axum::Router;
    use tokio::net::TcpListener;

    #[tokio::test]
    async fn segmented_work_stealing_and_guards() {
        let payload: Arc<Vec<u8>> = Arc::new(
            (0..73_728u32)
                .map(|i| b'A' + (i % 26) as u8)
                .collect(),
        );
        let p_clone = payload.clone();
        let flaky_hits = Arc::new(AtomicU64::new(0));
        let fh_clone = flaky_hits.clone();

        let app = Router::new().route(
            "/{name}",
            get(move |Path(name): Path<String>, headers: HeaderMap| {
                let data = p_clone.clone();
                let hits = fh_clone.clone();
                async move {
                    if name == "expired" {
                        return Response::builder()
                            .status(StatusCode::FORBIDDEN)
                            .body(Body::empty())
                            .unwrap();
                    }
                    if name == "html.zip" {
                        return Response::builder()
                            .status(StatusCode::OK)
                            .header("content-type", "text/html")
                            .body(Body::from("<html>nope</html>"))
                            .unwrap();
                    }
                    let total = data.len();
                    if let Some(range) = headers.get("range").and_then(|v| v.to_str().ok()) {
                        if let Some(spec) = range.strip_prefix("bytes=") {
                            let mut parts = spec.split('-');
                            let start: usize = parts.next().unwrap_or("0").parse().unwrap_or(0);
                            let end: usize = parts
                                .next()
                                .and_then(|s| if s.is_empty() { None } else { s.parse().ok() })
                                .unwrap_or(total - 1)
                                .min(total - 1);
                            if name == "flaky" {
                                let n = hits.fetch_add(1, Ordering::Relaxed);
                                if n == 1 {
                                    return Response::builder()
                                        .status(StatusCode::TOO_MANY_REQUESTS)
                                        .body(Body::empty())
                                        .unwrap();
                                }
                                let full = end - start + 1;
                                // Simulate early server EOF on the first few range responses
                                let slice_end = if n < 4 && full > 1024 {
                                    start + 1023
                                } else {
                                    end
                                };
                                let slice = data[start..=slice_end].to_vec();
                                return Response::builder()
                                    .status(StatusCode::PARTIAL_CONTENT)
                                    .header("content-type", "application/octet-stream")
                                    .header("accept-ranges", "bytes")
                                    .header("etag", "\"v1\"")
                                    .header("content-range", format!("bytes {start}-{end}/{total}"))
                                    .header("content-length", full.to_string())
                                    .body(Body::from(slice))
                                    .unwrap();
                            }
                            let slice = data[start..=end].to_vec();
                            return Response::builder()
                                .status(StatusCode::PARTIAL_CONTENT)
                                .header("content-type", "application/octet-stream")
                                .header("accept-ranges", "bytes")
                                .header("etag", "\"v1\"")
                                .header("content-range", format!("bytes {start}-{end}/{total}"))
                                .header("content-length", slice.len().to_string())
                                .body(Body::from(slice))
                                .unwrap();
                        }
                    }
                    Response::builder()
                        .status(StatusCode::OK)
                        .header("content-type", "application/octet-stream")
                        .header("accept-ranges", "bytes")
                        .header("etag", "\"v1\"")
                        .header("content-length", total.to_string())
                        .body(Body::from((*data).clone()))
                        .unwrap()
                }
            }),
        );

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        tokio::spawn(async move {
            let _ = axum::serve(listener, app).await;
        });

        let dir = std::env::temp_dir().join(format!("nf_dl_rs_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();

        // 1. Segmented download succeeds byte-for-byte
        let dest = dir.join("file.bin");
        let outcome = run_http_download(
            HttpTaskConfig {
                task_id: format!("t-seg-{}", uuid::Uuid::new_v4().simple()),
                url: format!("http://127.0.0.1:{port}/file.bin"),
                save_path: dest.clone(),
                num_connections: 4,
                cookies: String::new(),
                referrer: String::new(),
                user_agent: String::new(),
                global_limiter: RateLimiter::new(0),
                task_limiter: RateLimiter::new(0),
                pause_flag: Arc::new(AtomicBool::new(false)),
                cancel_flag: Arc::new(AtomicBool::new(false)),
                dynamic_save_path: Arc::new(Mutex::new(dest.clone())),
                min_split_bytes: 1024,
            },
            |_| {},
        )
        .await;
        assert!(matches!(outcome, DownloadOutcome::Completed { .. }), "{outcome:?}");
        assert_eq!(std::fs::read(&dest).unwrap(), *payload);

        // 2. HTML interstitial rejected
        let bad_zip = dir.join("html.zip");
        let outcome2 = run_http_download(
            HttpTaskConfig {
                task_id: format!("t-html-{}", uuid::Uuid::new_v4().simple()),
                url: format!("http://127.0.0.1:{port}/html.zip"),
                save_path: bad_zip.clone(),
                num_connections: 2,
                cookies: String::new(),
                referrer: String::new(),
                user_agent: String::new(),
                global_limiter: RateLimiter::new(0),
                task_limiter: RateLimiter::new(0),
                pause_flag: Arc::new(AtomicBool::new(false)),
                cancel_flag: Arc::new(AtomicBool::new(false)),
                dynamic_save_path: Arc::new(Mutex::new(bad_zip.clone())),
                min_split_bytes: 1024,
            },
            |_| {},
        )
        .await;
        assert!(matches!(outcome2, DownloadOutcome::Failed(_)), "{outcome2:?}");
        assert!(!bad_zip.exists());

        // 3. 403 maps to Expired
        let exp = dir.join("expired.bin");
        let outcome3 = run_http_download(
            HttpTaskConfig {
                task_id: format!("t-exp-{}", uuid::Uuid::new_v4().simple()),
                url: format!("http://127.0.0.1:{port}/expired"),
                save_path: exp.clone(),
                num_connections: 2,
                cookies: String::new(),
                referrer: String::new(),
                user_agent: String::new(),
                global_limiter: RateLimiter::new(0),
                task_limiter: RateLimiter::new(0),
                pause_flag: Arc::new(AtomicBool::new(false)),
                cancel_flag: Arc::new(AtomicBool::new(false)),
                dynamic_save_path: Arc::new(Mutex::new(exp)),
                min_split_bytes: 1024,
            },
            |_| {},
        )
        .await;
        assert!(matches!(outcome3, DownloadOutcome::Expired(_)), "{outcome3:?}");

        // 4. Flaky server (429 + early truncated EOF) auto-retries and completes byte-for-byte
        let flaky = dir.join("flaky.bin");
        let outcome4 = run_http_download(
            HttpTaskConfig {
                task_id: format!("t-flaky-{}", uuid::Uuid::new_v4().simple()),
                url: format!("http://127.0.0.1:{port}/flaky"),
                save_path: flaky.clone(),
                num_connections: 2,
                cookies: String::new(),
                referrer: String::new(),
                user_agent: String::new(),
                global_limiter: RateLimiter::new(0),
                task_limiter: RateLimiter::new(0),
                pause_flag: Arc::new(AtomicBool::new(false)),
                cancel_flag: Arc::new(AtomicBool::new(false)),
                dynamic_save_path: Arc::new(Mutex::new(flaky.clone())),
                min_split_bytes: 1024,
            },
            |_| {},
        )
        .await;
        assert!(matches!(outcome4, DownloadOutcome::Completed { .. }), "{outcome4:?}");
        assert_eq!(std::fs::read(&flaky).unwrap(), *payload);

        let _ = std::fs::remove_dir_all(&dir);
    }
}
