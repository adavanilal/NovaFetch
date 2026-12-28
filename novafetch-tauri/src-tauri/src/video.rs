use crate::downloader::{DownloadOutcome, DownloadProgress};
use crate::models::{SidecarStatus, VideoFormatOption, VideoProbeInfo};
use crate::utils::{get_app_data_dir, get_temp_dir, get_unique_filepath, is_video_platform_url, sanitize_filename, RateLimiter};
use regex::Regex;
use serde_json::Value;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::Command;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn which_binary(name: &str) -> Option<PathBuf> {
    let exe_name = if cfg!(windows) {
        format!("{name}.exe")
    } else {
        name.to_string()
    };

    // 1. Next to NovaFetch.exe
    if let Ok(cur) = std::env::current_exe() {
        if let Some(dir) = cur.parent() {
            let p = dir.join(&exe_name);
            if p.is_file() {
                return Some(p);
            }
            let p2 = dir.join("bin").join(&exe_name);
            if p2.is_file() {
                return Some(p2);
            }
        }
    }

    // 2. %APPDATA%\NovaFetch\bin\
    let app_bin = get_app_data_dir().join("bin").join(&exe_name);
    if app_bin.is_file() {
        return Some(app_bin);
    }

    // 3. Python Scripts folder (common Windows pip user install location)
    if cfg!(windows) && name == "yt-dlp" {
        if let Some(appdata) = std::env::var_os("APPDATA") {
            let py_base = PathBuf::from(appdata).join("Python");
            if let Ok(entries) = std::fs::read_dir(py_base) {
                for e in entries.flatten() {
                    let cand = e.path().join("Scripts").join("yt-dlp.exe");
                    if cand.is_file() {
                        return Some(cand);
                    }
                }
            }
        }
    }

    // 4. PATH
    if let Some(path_var) = std::env::var_os("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let cand = dir.join(&exe_name);
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    None
}

pub fn find_yt_dlp() -> Option<PathBuf> {
    which_binary("yt-dlp")
}

pub fn find_ffmpeg() -> Option<PathBuf> {
    which_binary("ffmpeg")
}

pub fn detect_sidecars() -> SidecarStatus {
    let yt = find_yt_dlp();
    let yt_ver = yt.as_ref().and_then(|exe| {
        let mut cmd = std::process::Command::new(exe);
        cmd.arg("--version");
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        cmd.output()
            .ok()
            .filter(|o| o.status.success())
            .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
            .filter(|s| !s.is_empty())
    });
    SidecarStatus {
        yt_dlp_path: yt.map(|p| p.to_string_lossy().to_string()),
        yt_dlp_version: yt_ver,
        ffmpeg_path: find_ffmpeg().map(|p| p.to_string_lossy().to_string()),
    }
}

pub async fn probe_video(url: &str) -> Result<VideoProbeInfo, String> {
    let yt_exe = find_yt_dlp().ok_or_else(|| {
        "yt-dlp not found. Install yt-dlp or place yt-dlp.exe in %APPDATA%\\NovaFetch\\bin\\."
            .to_string()
    })?;

    let mut cmd = Command::new(yt_exe);
    cmd.args(["-J", "--no-playlist", "--no-warnings", url])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if let Some(ff) = find_ffmpeg() {
        cmd.arg("--ffmpeg-location").arg(ff);
    }
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);

    let output = cmd.output().await.map_err(|e| e.to_string())?;
    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return Ok(VideoProbeInfo {
            title: "Video Download".into(),
            duration: 0.0,
            uploader: String::new(),
            formats: vec![],
            error: Some(if err.is_empty() {
                "yt-dlp probe failed".into()
            } else {
                err
            }),
        });
    }

    let info: Value = serde_json::from_slice(&output.stdout).map_err(|e| e.to_string())?;
    let title = sanitize_filename(info.get("title").and_then(|v| v.as_str()).unwrap_or("Video"));
    let duration = info.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let uploader = info
        .get("uploader")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    let mut seen_h = std::collections::HashSet::new();
    let mut formats = Vec::new();
    if let Some(arr) = info.get("formats").and_then(|v| v.as_array()) {
        for f in arr {
            let h = f.get("height").and_then(|v| v.as_u64()).unwrap_or(0);
            let ext = f.get("ext").and_then(|v| v.as_str()).unwrap_or("mp4");
            if h > 0 && (ext == "mp4" || ext == "webm") && seen_h.insert(h) {
                let fid = f
                    .get("format_id")
                    .and_then(|v| v.as_str())
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| format!("{h}p"));
                let size = f
                    .get("filesize")
                    .or_else(|| f.get("filesize_approx"))
                    .and_then(|v| v.as_u64())
                    .unwrap_or(0);
                formats.push(VideoFormatOption {
                    format_id: fid,
                    resolution: format!("{h}p"),
                    ext: ext.to_string(),
                    label: format!("{h}p {}", ext.to_uppercase()),
                    filesize: size,
                });
            }
        }
    }
    formats.sort_by(|a, b| {
        let ha: u64 = a.resolution.trim_end_matches('p').parse().unwrap_or(0);
        let hb: u64 = b.resolution.trim_end_matches('p').parse().unwrap_or(0);
        hb.cmp(&ha)
    });
    formats.push(VideoFormatOption {
        format_id: "bestaudio".into(),
        resolution: "Audio".into(),
        ext: "m4a".into(),
        label: "Audio M4A (HQ)".into(),
        filesize: 0,
    });

    Ok(VideoProbeInfo {
        title,
        duration,
        uploader,
        formats,
        error: None,
    })
}

#[allow(clippy::too_many_arguments)]
pub async fn run_video_download<F>(
    task_id: String,
    url: String,
    save_dir: PathBuf,
    filename_hint: String,
    format_id: String,
    cookies: String,
    referrer: String,
    user_agent: String,
    global_limiter: RateLimiter,
    task_limiter: RateLimiter,
    pause_flag: Arc<AtomicBool>,
    cancel_flag: Arc<AtomicBool>,
    on_progress: F,
) -> DownloadOutcome
where
    F: Fn(DownloadProgress) + Send + Sync + 'static,
{
    let Some(yt_exe) = find_yt_dlp() else {
        return DownloadOutcome::Failed(
            "yt-dlp not found. Install yt-dlp or put yt-dlp.exe in %APPDATA%\\NovaFetch\\bin\\."
                .into(),
        );
    };

    let _ = std::fs::create_dir_all(&save_dir);
    let ffmpeg = find_ffmpeg();
    let temp_dir = get_temp_dir();

    let mut chosen_fmt = if !format_id.trim().is_empty() {
        let f = format_id.trim();
        if f.chars().all(|c| c.is_ascii_digit()) {
            format!("{f}+bestaudio/best")
        } else if f.ends_with('p') && f[..f.len() - 1].chars().all(|c| c.is_ascii_digit()) {
            let h = &f[..f.len() - 1];
            format!("bestvideo[height<={h}]+bestaudio/best[height<={h}]/best")
        } else {
            f.to_string()
        }
    } else {
        "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best/b".to_string()
    };

    let is_audio_only = matches!(chosen_fmt.as_str(), "bestaudio" | "ba" | "140" | "251")
        || chosen_fmt.to_lowercase().contains("audio");
    if !is_audio_only && ffmpeg.is_none() {
        chosen_fmt = "best[ext=mp4]/best/b".to_string();
    } else if !is_audio_only && !chosen_fmt.ends_with("/best") && !chosen_fmt.ends_with("/b") {
        chosen_fmt = format!("{chosen_fmt}/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best/b");
    }

    let out_tmpl = if !filename_hint.trim().is_empty() && filename_hint != "download" {
        let stem_re = Regex::new(r"(?i)\.(mp4|m3u8|webm|ts|mkv|m4a|mp3)$").unwrap();
        let clean_stem = sanitize_filename(&stem_re.replace(&filename_hint, ""));
        let candidate = get_unique_filepath(&save_dir.join(format!("{clean_stem}.mp4")));
        let unique_stem = candidate
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or(&clean_stem);
        format!("{unique_stem}.%(ext)s")
    } else {
        "%(title)s.%(ext)s".to_string()
    };

    // NOTE: TLS verification stays ENABLED by default (no --no-check-certificates).
    let mut cmd = Command::new(yt_exe);
    cmd.arg("-f")
        .arg(&chosen_fmt)
        .arg("--no-playlist")
        .arg("--newline")
        .arg("--no-warnings")
        .arg("-P")
        .arg(format!("home:{}", save_dir.to_string_lossy()))
        .arg("-P")
        .arg(format!("temp:{}", temp_dir.to_string_lossy()))
        .arg("-o")
        .arg(&out_tmpl)
        .arg("--progress-template")
        .arg("NF_PROG|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s|%(progress.filename)s")
        .arg("--print")
        .arg("after_move:NF_DONE|%(filepath)s");

    if let Some(ff) = ffmpeg {
        cmd.arg("--ffmpeg-location").arg(ff);
    }

    let g_rate = global_limiter.rate();
    let t_rate = task_limiter.rate();
    let effective = match (g_rate > 0, t_rate > 0) {
        (true, true) => Some(g_rate.min(t_rate)),
        (true, false) => Some(g_rate),
        (false, true) => Some(t_rate),
        (false, false) => None,
    };
    if let Some(r) = effective {
        cmd.arg("--limit-rate").arg(format!("{r}"));
    }
    if !referrer.trim().is_empty() {
        cmd.arg("--referer").arg(referrer.trim());
    }
    if !user_agent.trim().is_empty() {
        cmd.arg("--user-agent").arg(user_agent.trim());
    }
    if !cookies.trim().is_empty() && !is_video_platform_url(&url) {
        cmd.arg("--add-header")
            .arg(format!("Cookie:{}", cookies.trim()));
    }
    cmd.arg(&url)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(CREATE_NO_WINDOW);

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => return DownloadOutcome::Failed(e.to_string()),
    };

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();

    let mut final_path = String::new();
    let mut last_err = String::new();

    let stderr_handle = tokio::spawn(async move {
        let mut out = String::new();
        if let Some(err_stream) = stderr {
            let mut lines = BufReader::new(err_stream).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                if !line.trim().is_empty() {
                    out = line;
                }
            }
        }
        out
    });

    if let Some(out_stream) = stdout {
        let mut lines = BufReader::new(out_stream).lines();
        loop {
            if pause_flag.load(Ordering::Relaxed) || cancel_flag.load(Ordering::Relaxed) {
                let _ = child.kill().await;
                break;
            }
            tokio::select! {
                line_res = lines.next_line() => {
                    match line_res {
                        Ok(Some(line)) => {
                            if let Some(rest) = line.strip_prefix("NF_PROG|") {
                                let parts: Vec<&str> = rest.splitn(6, '|').collect();
                                if parts.len() == 6 {
                                    let dl = parts[0].trim().parse::<u64>().unwrap_or(0);
                                    let total = parts[1].trim().parse::<u64>()
                                        .ok()
                                        .filter(|&v| v > 0)
                                        .or_else(|| parts[2].trim().parse::<u64>().ok())
                                        .unwrap_or(0);
                                    let speed = parts[3].trim().parse::<f64>().unwrap_or(0.0);
                                    let eta = parts[4].trim().parse::<f64>().unwrap_or(0.0).max(0.0) as u64;
                                    let fname_raw = parts[5].trim();
                                    let pct = if total > 0 {
                                        (dl as f64 / total as f64 * 100.0).min(100.0)
                                    } else {
                                        0.0
                                    };
                                    let fname = if !fname_raw.is_empty() && fname_raw != "NA" {
                                        Path::new(fname_raw)
                                            .file_name()
                                            .and_then(|s| s.to_str())
                                            .map(|s| s.to_string())
                                    } else {
                                        None
                                    };
                                    let spath = if !fname_raw.is_empty() && fname_raw != "NA" {
                                        Some(fname_raw.to_string())
                                    } else {
                                        None
                                    };
                                    on_progress(DownloadProgress {
                                        downloaded_bytes: dl,
                                        file_size: total,
                                        progress: pct,
                                        speed,
                                        eta,
                                        accepts_ranges: false,
                                        etag: String::new(),
                                        last_modified: String::new(),
                                        filename: fname,
                                        save_path: spath,
                                        segments: vec![],
                                        peers: None,
                                    });
                                }
                            } else if let Some(done_path) = line.strip_prefix("NF_DONE|") {
                                let trimmed = done_path.trim();
                                if !trimmed.is_empty() && Path::new(trimmed).exists() {
                                    final_path = trimmed.to_string();
                                }
                            }
                        }
                        _ => break,
                    }
                }
                _ = tokio::time::sleep(Duration::from_millis(200)) => {
                    // loop checks pause/cancel flags
                }
            }
        }
    }

    let status = child.wait().await;
    if let Ok(err_line) = stderr_handle.await {
        last_err = err_line;
    }

    if cancel_flag.load(Ordering::Relaxed) {
        return DownloadOutcome::Cancelled;
    }
    if pause_flag.load(Ordering::Relaxed) {
        return DownloadOutcome::Paused;
    }

    let ok = status.map(|s| s.success()).unwrap_or(false);
    if !ok {
        let msg = if last_err.is_empty() {
            format!("yt-dlp exited with error for {task_id}")
        } else {
            last_err
        };
        if msg.contains("403") || msg.contains("410") || msg.contains("Forbidden") {
            return DownloadOutcome::Expired(msg);
        }
        return DownloadOutcome::Failed(msg);
    }

    let actual_size = if !final_path.is_empty() {
        std::fs::metadata(&final_path).map(|m| m.len()).unwrap_or(0)
    } else {
        0
    };
    let final_filename = if !final_path.is_empty() {
        Path::new(&final_path)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("video.mp4")
            .to_string()
    } else {
        filename_hint
    };
    let final_title = Path::new(&final_filename)
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or(&final_filename)
        .to_string();

    DownloadOutcome::Completed {
        final_path,
        final_filename,
        final_title,
        file_size: actual_size,
        accepts_ranges: false,
    }
}
