use md5::Md5;
use rand::RngCore;
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::sync::Mutex;
use url::Url;

const VIDEO_PLATFORMS: &[&str] = &[
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "facebook.com",
    "reddit.com",
];

pub fn get_app_data_dir() -> PathBuf {
    let base = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("USERPROFILE").map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    let dir = base.join("NovaFetch");
    let _ = fs::create_dir_all(&dir);
    dir
}

pub fn get_temp_dir() -> PathBuf {
    let dir = std::env::temp_dir().join("NovaFetch_temp");
    let _ = fs::create_dir_all(&dir);
    dir
}

pub fn get_default_downloads_folder() -> String {
    let base = std::env::var_os("USERPROFILE")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("HOME").map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    let dl = base.join("Downloads");
    let _ = fs::create_dir_all(&dl);
    dl.to_string_lossy().to_string()
}

pub fn get_bridge_token_path() -> PathBuf {
    get_app_data_dir().join("bridge.token")
}

pub fn get_or_create_bridge_token() -> String {
    if let Ok(env_tok) = std::env::var("NOVAFETCH_BRIDGE_TOKEN") {
        let trimmed = env_tok.trim();
        if !trimmed.is_empty() {
            return trimmed.to_string();
        }
    }
    let path = get_bridge_token_path();
    if let Ok(existing) = fs::read_to_string(&path) {
        let trimmed = existing.trim();
        if trimmed.len() >= 16 {
            return trimmed.to_string();
        }
    }
    let mut bytes = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut bytes);
    let token = hex::encode(bytes);
    let _ = fs::write(&path, &token);
    token
}

pub fn constant_time_eq(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let mut diff: u8 = 0;
    for (x, y) in ab.iter().zip(bb.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

pub fn percent_decode_lossy(input: &str) -> String {
    url::form_urlencoded::parse(format!("v={}", input.replace('+', "%2B")).as_bytes())
        .next()
        .map(|(_, v)| v.to_string())
        .unwrap_or_else(|| input.to_string())
}

pub fn sanitize_filename(raw: &str) -> String {
    let decoded = percent_decode_lossy(raw);
    let mut out = String::with_capacity(decoded.len());
    for ch in decoded.chars() {
        match ch {
            '/' | '\\' => out.push('-'),
            '|' | ':' => out.push_str(" - "),
            '<' | '>' | '"' | '?' | '*' => {}
            c if (c as u32) < 0x20 => {}
            c if c.is_whitespace() => out.push(' '),
            c => out.push(c),
        }
    }
    let mut collapsed = String::with_capacity(out.len());
    let mut prev_space = false;
    let mut prev_dash = false;
    for ch in out.chars() {
        if ch == ' ' {
            if !prev_space {
                collapsed.push(' ');
            }
            prev_space = true;
            prev_dash = false;
        } else if ch == '-' {
            if !prev_dash {
                collapsed.push('-');
            }
            prev_dash = true;
            prev_space = false;
        } else {
            collapsed.push(ch);
            prev_space = false;
            prev_dash = false;
        }
    }
    let trimmed = collapsed.trim_matches(|c| c == '.' || c == ' ').to_string();
    if trimmed.is_empty() {
        "download".to_string()
    } else {
        trimmed
    }
}

pub fn get_unique_filepath(path: &Path) -> PathBuf {
    if !path.exists() {
        return path.to_path_buf();
    }
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let stem = path
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("download");
    let ext = path.extension().and_then(|s| s.to_str());
    let mut i = 1usize;
    loop {
        let candidate_name = match ext {
            Some(e) if !e.is_empty() => format!("{stem} ({i}).{e}"),
            _ => format!("{stem} ({i})"),
        };
        let candidate = parent.join(candidate_name);
        if !candidate.exists() {
            return candidate;
        }
        i += 1;
    }
}

pub fn get_category_for_filename(filename: &str) -> String {
    let ext = Path::new(filename)
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    match ext.as_str() {
        "mp4" | "mkv" | "avi" | "mov" | "wmv" | "flv" | "webm" | "m4v" | "ts" | "3gp" | "m2ts" => {
            "Video"
        }
        "mp3" | "flac" | "aac" | "ogg" | "wav" | "m4a" | "wma" | "opus" | "alac" => "Music",
        "zip" | "rar" | "7z" | "tar" | "gz" | "bz2" | "xz" | "iso" | "dmg" | "pkg" => "Compressed",
        "pdf" | "doc" | "docx" | "xls" | "xlsx" | "ppt" | "pptx" | "txt" | "epub" | "csv"
        | "vtt" | "srt" | "ttml" => "Document",
        "exe" | "msi" | "bat" | "cmd" | "apk" | "deb" | "rpm" | "appimage" | "jar" => "Program",
        "torrent" => "Torrent",
        _ => "Other",
    }
    .to_string()
}

pub fn is_video_platform_url(raw: &str) -> bool {
    if let Ok(parsed) = Url::parse(raw.trim()) {
        if let Some(host) = parsed.host_str() {
            let low = host.to_lowercase();
            return VIDEO_PLATFORMS.iter().any(|p| low.contains(p));
        }
    }
    false
}

pub fn is_torrent_url(raw: &str) -> bool {
    let low = raw.trim().to_lowercase();
    if low.starts_with("magnet:?") {
        return true;
    }
    let clean = low.split('?').next().unwrap_or("").split('#').next().unwrap_or("");
    clean.ends_with(".torrent")
}

pub fn is_subtitle_url(raw: &str) -> bool {
    if is_torrent_url(raw) {
        return false;
    }
    let low = raw.trim().to_lowercase();
    let clean = low.split('?').next().unwrap_or("");
    clean.ends_with(".vtt")
        || clean.ends_with(".srt")
        || clean.ends_with(".ttml")
        || low.contains("api/timedtext")
}

pub fn is_video_url(raw: &str) -> bool {
    if is_torrent_url(raw) || is_subtitle_url(raw) {
        return false;
    }
    if is_video_platform_url(raw) {
        return true;
    }
    let low = raw.to_lowercase();
    low.contains(".m3u8") || low.contains(".mpd")
}

pub fn is_valid_download_source(raw: &str) -> bool {
    let s = raw.trim();
    let low = s.to_lowercase();
    if low.starts_with("http://") || low.starts_with("https://") {
        return Url::parse(s).is_ok();
    }
    if low.starts_with("magnet:?") && low.contains("xt=urn:btih:") {
        return true;
    }
    let local = if low.starts_with("file://") {
        &s[7..]
    } else {
        s
    };
    local.to_lowercase().ends_with(".torrent") && Path::new(local).is_file()
}

pub fn is_safe_save_folder(folder: &str) -> bool {
    if folder.trim().is_empty() {
        return false;
    }
    let candidate = Path::new(folder.trim());
    let resolved = if candidate.exists() {
        candidate.canonicalize().ok()
    } else {
        // Walk up until an existing parent is found
        let mut p = candidate.to_path_buf();
        let mut suffix = Vec::new();
        while !p.exists() {
            if let Some(name) = p.file_name() {
                suffix.push(name.to_os_string());
                if !p.pop() {
                    break;
                }
            } else {
                break;
            }
        }
        p.canonicalize().ok().map(|mut base| {
            for part in suffix.into_iter().rev() {
                base.push(part);
            }
            base
        })
    };
    let Some(resolved) = resolved else {
        return false;
    };
    let norm = resolved.to_string_lossy().to_lowercase().replace('/', "\\");
    let blocked = [
        "\\start menu\\programs\\startup",
        "\\windows\\system32",
        "\\windows\\syswow64",
        "\\program files\\",
        "\\program files (x86)\\",
    ];
    if blocked.iter().any(|m| norm.contains(m)) {
        return false;
    }
    let mut allowed_roots = vec![std::env::temp_dir()];
    if let Some(home) = std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")) {
        allowed_roots.push(PathBuf::from(home));
    }
    allowed_roots.into_iter().any(|r| {
        if let Ok(canon) = r.canonicalize() {
            resolved.starts_with(canon)
        } else {
            false
        }
    })
}

pub fn is_unexpected_html(content_type: &str, save_path: &str) -> bool {
    let ct = content_type.to_lowercase();
    if !ct.contains("text/html") && !ct.contains("application/xhtml") {
        return false;
    }
    let ext = Path::new(save_path)
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    !matches!(
        ext.as_str(),
        "" | "html" | "htm" | "xhtml" | "php" | "asp" | "aspx"
    )
}

pub fn compute_file_hash(path: &Path, algorithm: &str) -> std::io::Result<String> {
    let mut file = File::open(path)?;
    let mut buf = vec![0u8; 256 * 1024];
    match algorithm.to_lowercase().as_str() {
        "md5" => {
            let mut hasher = Md5::new();
            loop {
                let n = file.read(&mut buf)?;
                if n == 0 {
                    break;
                }
                hasher.update(&buf[..n]);
            }
            Ok(hex::encode(hasher.finalize()))
        }
        _ => {
            let mut hasher = Sha256::new();
            loop {
                let n = file.read(&mut buf)?;
                if n == 0 {
                    break;
                }
                hasher.update(&buf[..n]);
            }
            Ok(hex::encode(hasher.finalize()))
        }
    }
}

pub fn guess_filename_from_url(raw: &str) -> String {
    let clean = raw.split('?').next().unwrap_or(raw).split('#').next().unwrap_or(raw);
    let last = clean.rsplit('/').next().unwrap_or("").trim();
    if last.is_empty() {
        "download".to_string()
    } else {
        sanitize_filename(last)
    }
}

pub fn now_unix_f64() -> f64 {
    use std::time::{SystemTime, UNIX_EPOCH};
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

struct BucketState {
    tokens: f64,
    last: Instant,
}

#[derive(Clone)]
pub struct RateLimiter {
    rate: Arc<AtomicU64>,
    state: Arc<Mutex<BucketState>>,
}

impl RateLimiter {
    pub fn new(bytes_per_sec: u64) -> Self {
        Self {
            rate: Arc::new(AtomicU64::new(bytes_per_sec)),
            state: Arc::new(Mutex::new(BucketState {
                tokens: bytes_per_sec as f64,
                last: Instant::now(),
            })),
        }
    }

    pub fn rate(&self) -> u64 {
        self.rate.load(Ordering::Relaxed)
    }

    pub fn set_rate(&self, bytes_per_sec: u64) {
        self.rate.store(bytes_per_sec, Ordering::Relaxed);
    }

    pub async fn consume(&self, num_bytes: usize, stop: &AtomicBool) {
        if num_bytes == 0 {
            return;
        }
        loop {
            if stop.load(Ordering::Relaxed) {
                return;
            }
            let rate = self.rate();
            if rate == 0 {
                return;
            }
            let wait = {
                let mut st = self.state.lock().await;
                let now = Instant::now();
                let elapsed = now.duration_since(st.last).as_secs_f64();
                st.last = now;
                st.tokens = (st.tokens + elapsed * rate as f64).min(rate as f64);
                let needed = num_bytes as f64;
                if st.tokens >= needed {
                    st.tokens -= needed;
                    return;
                }
                let deficit = needed - st.tokens;
                (deficit / rate as f64).min(0.2)
            };
            tokio::time::sleep(Duration::from_secs_f64(wait.max(0.005))).await;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_and_classify() {
        assert_eq!(
            sanitize_filename("Day 3 - Morning | DSA: Array | 23/10/2026 [1080p].mp4"),
            "Day 3 - Morning - DSA - Array - 23-10-2026 [1080p].mp4"
        );
        assert_eq!(sanitize_filename(".."), "download");
        assert!(is_video_url("https://www.youtube.com/watch?v=abc"));
        assert!(!is_video_url("https://cdn.example.com/movie.mp4"));
        assert!(is_torrent_url("magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"));
        assert!(!is_safe_save_folder(r"C:\Windows\System32"));
        assert!(constant_time_eq("abc123", "abc123"));
        assert!(!constant_time_eq("abc123", "abc124"));
    }
}
