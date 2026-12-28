use crate::utils::{get_app_data_dir, get_or_create_bridge_token};
use serde_json::{json, Value};
use std::io::{self, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::time::Duration;

pub const HOST_NAME: &str = "com.novafetch.host";
pub const HOST_VERSION: u32 = 2;
pub const DEFAULT_DAEMON_ADDR: &str = "127.0.0.1:7878";
pub const DEFAULT_EXTENSION_ORIGIN: &str = "chrome-extension://domjcojclakifehfaeloecpdiedpgnpn/";
const MAX_NATIVE_MESSAGE: usize = 10 * 1024 * 1024;

pub fn is_native_host_invocation(args: &[String]) -> bool {
    args.iter()
        .skip(1)
        .any(|a| a == "--native-host" || a.starts_with("chrome-extension://"))
}

pub fn validate_extension_id(ext_id: &str) -> Result<String, String> {
    let clean = ext_id.trim().to_lowercase();
    if clean.len() != 32 || !clean.bytes().all(|b| (b'a'..=b'p').contains(&b)) {
        return Err("Invalid extension ID. Expected 32 lowercase characters in range a-p.".into());
    }
    Ok(clean)
}

fn normalize_origins(origins: Vec<String>) -> Vec<String> {
    let mut out = Vec::new();
    for raw in origins {
        let low = raw.trim().to_lowercase();
        let id = low
            .strip_prefix("chrome-extension://")
            .unwrap_or(&low)
            .trim_end_matches('/');
        if let Ok(valid) = validate_extension_id(id) {
            let norm = format!("chrome-extension://{valid}/");
            if !out.contains(&norm) {
                out.push(norm);
            }
        }
    }
    out
}

pub fn load_allowed_origins() -> Vec<String> {
    let mut candidates = Vec::new();
    let app_dir = get_app_data_dir();
    for fname in ["settings.json", "com.novafetch.host.json"] {
        let p = app_dir.join(fname);
        if let Ok(raw) = std::fs::read_to_string(p) {
            if let Ok(val) = serde_json::from_str::<Value>(&raw) {
                if let Some(arr) = val.get("allowed_origins").and_then(|v| v.as_array()) {
                    for entry in arr {
                        if let Some(s) = entry.as_str() {
                            candidates.push(s.to_string());
                        }
                    }
                }
            }
        }
    }
    let norm = normalize_origins(candidates);
    if norm.is_empty() {
        vec![DEFAULT_EXTENSION_ORIGIN.to_string()]
    } else {
        norm
    }
}

pub fn load_allowed_extension_ids() -> Vec<String> {
    load_allowed_origins()
        .into_iter()
        .filter_map(|o| {
            o.strip_prefix("chrome-extension://")
                .map(|s| s.trim_end_matches('/').to_string())
        })
        .collect()
}

pub fn save_extension_id(ext_id: &str) -> Result<Vec<String>, String> {
    let valid = validate_extension_id(ext_id)?;
    let new_origin = format!("chrome-extension://{valid}/");
    let mut merged = vec![new_origin];
    merged.extend(load_allowed_origins());
    let normalized = normalize_origins(merged);

    let settings_path = get_app_data_dir().join("settings.json");
    let mut root = std::fs::read_to_string(&settings_path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default();
    root.insert("allowed_origins".into(), json!(normalized));
    let _ = std::fs::write(
        &settings_path,
        serde_json::to_string_pretty(&Value::Object(root)).unwrap_or_else(|_| "{}".into()),
    );
    let _ = ensure_native_host_registered(None);
    Ok(normalized
        .into_iter()
        .filter_map(|o| {
            o.strip_prefix("chrome-extension://")
                .map(|s| s.trim_end_matches('/').to_string())
        })
        .collect())
}

pub fn write_native_manifest(allowed_origins: Option<Vec<String>>) -> Result<PathBuf, String> {
    let app_dir = get_app_data_dir();
    let exe_path = std::env::current_exe().map_err(|e| e.to_string())?;
    let origins = allowed_origins
        .map(normalize_origins)
        .filter(|v| !v.is_empty())
        .unwrap_or_else(load_allowed_origins);

    let manifest = json!({
        "name": HOST_NAME,
        "description": "NovaFetch Native Messaging Bridge",
        "path": exe_path.to_string_lossy(),
        "type": "stdio",
        "allowed_origins": origins,
    });
    let manifest_path = app_dir.join(format!("{HOST_NAME}.json"));
    std::fs::write(
        &manifest_path,
        serde_json::to_string_pretty(&manifest).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    Ok(manifest_path)
}

#[cfg(windows)]
pub fn register_windows_registry(manifest_path: &PathBuf) {
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;
    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let path_str = manifest_path.to_string_lossy().to_string();
    for key_path in [
        format!(r"Software\Google\Chrome\NativeMessagingHosts\{HOST_NAME}"),
        format!(r"Software\Microsoft\Edge\NativeMessagingHosts\{HOST_NAME}"),
    ] {
        if let Ok((key, _)) = hkcu.create_subkey(&key_path) {
            let _ = key.set_value("", &path_str);
        }
    }
}

#[cfg(not(windows))]
pub fn register_windows_registry(_manifest_path: &PathBuf) {}

#[cfg(windows)]
pub fn register_magnet_handler() -> Result<bool, String> {
    use winreg::enums::HKEY_CURRENT_USER;
    use winreg::RegKey;
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let exe_str = exe.to_string_lossy();
    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let (base, _) = hkcu
        .create_subkey(r"Software\Classes\magnet")
        .map_err(|e| e.to_string())?;
    base.set_value("", &"URL:Magnet Protocol")
        .map_err(|e| e.to_string())?;
    base.set_value("URL Protocol", &"")
        .map_err(|e| e.to_string())?;
    let (icon, _) = base.create_subkey("DefaultIcon").map_err(|e| e.to_string())?;
    let _ = icon.set_value("", &format!("\"{exe_str}\",0"));
    let (cmd, _) = base
        .create_subkey(r"shell\open\command")
        .map_err(|e| e.to_string())?;
    cmd.set_value("", &format!("\"{exe_str}\" \"%1\""))
        .map_err(|e| e.to_string())?;
    Ok(true)
}

#[cfg(not(windows))]
pub fn register_magnet_handler() -> Result<bool, String> {
    Ok(false)
}

pub fn ensure_native_host_registered(ext_id: Option<&str>) -> Result<PathBuf, String> {
    if let Some(id) = ext_id {
        let _ = save_extension_id(id)?;
    }
    let manifest_path = write_native_manifest(None)?;
    register_windows_registry(&manifest_path);
    Ok(manifest_path)
}

// ── Wire Protocol (4-byte LE length prefix + UTF-8 JSON) ─────────────────────

pub fn decode_native_message<R: Read>(reader: &mut R) -> io::Result<Option<Value>> {
    let mut len_buf = [0u8; 4];
    match reader.read_exact(&mut len_buf) {
        Ok(()) => {}
        Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => return Ok(None),
        Err(e) => return Err(e),
    }
    let msg_len = u32::from_le_bytes(len_buf) as usize;
    if msg_len == 0 || msg_len > MAX_NATIVE_MESSAGE {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            format!("Invalid native message length: {msg_len}"),
        ));
    }
    let mut body = vec![0u8; msg_len];
    reader.read_exact(&mut body)?;
    let parsed: Value = serde_json::from_slice(&body)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e.to_string()))?;
    if !parsed.is_object() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Native message JSON root must be an object",
        ));
    }
    Ok(Some(parsed))
}

pub fn encode_native_message(payload: &Value) -> Vec<u8> {
    let body = serde_json::to_vec(payload).unwrap_or_else(|_| b"{}".to_vec());
    let mut out = Vec::with_capacity(4 + body.len());
    out.extend_from_slice(&(body.len() as u32).to_le_bytes());
    out.extend_from_slice(&body);
    out
}

pub fn write_native_message<W: Write>(writer: &mut W, payload: &Value) -> io::Result<()> {
    let framed = encode_native_message(payload);
    writer.write_all(&framed)?;
    writer.flush()
}

// ── Zero-overhead synchronous loopback HTTP POST ──────────────────────────────

pub fn post_local_bridge(addr: &str, path: &str, body_json: &str, timeout_ms: u64) -> Result<(u16, String), String> {
    let host_port = addr
        .trim_start_matches("http://")
        .trim_end_matches('/');
    let socket_addr: SocketAddr = host_port
        .parse()
        .map_err(|e| format!("Invalid bridge addr '{host_port}': {e}"))?;

    let mut stream = TcpStream::connect_timeout(&socket_addr, Duration::from_millis(timeout_ms))
        .map_err(|e| format!("connect failed: {e}"))?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(timeout_ms)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(timeout_ms)));

    let token = get_or_create_bridge_token();
    let req = format!(
        "POST {path} HTTP/1.1\r\nHost: {host_port}\r\nContent-Type: application/json\r\nX-NovaFetch-Host: {HOST_VERSION}\r\nX-NovaFetch-Token: {token}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body_json}",
        body_json.len()
    );
    stream.write_all(req.as_bytes()).map_err(|e| e.to_string())?;
    stream.flush().map_err(|e| e.to_string())?;

    let mut resp = String::new();
    stream.read_to_string(&mut resp).map_err(|e| e.to_string())?;
    let (head, body) = resp
        .split_once("\r\n\r\n")
        .ok_or_else(|| "Malformed HTTP response".to_string())?;
    let status: u16 = head
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|s| s.parse().ok())
        .unwrap_or(500);
    Ok((status, body.to_string()))
}

pub fn notify_running_instance(url_arg: Option<&str>) -> bool {
    let addr = std::env::var("NOVAFETCH_DAEMON_URL").unwrap_or_else(|_| DEFAULT_DAEMON_ADDR.to_string());
    let focused = matches!(post_local_bridge(&addr, "/focus", "{}", 1500), Ok((200, _)));
    if let Some(u) = url_arg {
        let body = json!({ "url": u }).to_string();
        let _ = post_local_bridge(&addr, "/enqueue", &body, 2000);
    }
    focused
}

pub fn handle_native_payload(payload: &Value) -> Value {
    let daemon_addr = std::env::var("NOVAFETCH_DAEMON_URL")
        .unwrap_or_else(|_| DEFAULT_DAEMON_ADDR.to_string());
    let mut action = payload
        .get("action")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();

    if action == "ping" {
        let (online, daemon_version) = match post_local_bridge(&daemon_addr, "/ping", "{}", 1500) {
            Ok((200, body)) => match serde_json::from_str::<Value>(&body) {
                Ok(v) => (
                    v.get("ok").and_then(|x| x.as_bool()).unwrap_or(false),
                    v.get("version").cloned().unwrap_or(Value::Null),
                ),
                Err(_) => (false, Value::Null),
            },
            _ => (false, Value::Null),
        };
        return json!({
            "ok": true,
            "bridge": DEFAULT_DAEMON_ADDR,
            "version": env!("CARGO_PKG_VERSION"),
            "hostVersion": HOST_VERSION,
            "daemonOnline": online,
            "daemonVersion": daemon_version,
        });
    }

    if action.is_empty() && payload.get("url").is_some() {
        action = "enqueue".to_string();
    }

    let route = match action.as_str() {
        "enqueue" => "/enqueue",
        "enqueue_batch" => "/enqueue-batch",
        "refresh_url" => "/refresh-url",
        _ => return json!({ "ok": false, "error": format!("unknown_action: {action}") }),
    };

    if action == "enqueue" {
        let url = payload.get("url").and_then(|v| v.as_str()).unwrap_or("").trim();
        let low = url.to_lowercase();
        let ok = low.starts_with("http://")
            || low.starts_with("https://")
            || (low.starts_with("magnet:?") && low.contains("xt=urn:btih:"));
        if !ok {
            return json!({ "ok": false, "error": "invalid_url" });
        }
    } else if action == "enqueue_batch" {
        let empty = payload
            .get("items")
            .and_then(|v| v.as_array())
            .map(|a| a.is_empty())
            .unwrap_or(true);
        if empty {
            return json!({ "ok": false, "error": "empty_batch" });
        }
    } else if action == "refresh_url" {
        let url = payload.get("url").and_then(|v| v.as_str()).unwrap_or("").trim().to_lowercase();
        if !url.starts_with("http://") && !url.starts_with("https://") {
            return json!({ "ok": false, "error": "invalid_url" });
        }
    }

    let body = serde_json::to_string(payload).unwrap_or_else(|_| "{}".to_string());
    match post_local_bridge(&daemon_addr, route, &body, 5000) {
        Ok((_, resp_body)) => serde_json::from_str::<Value>(&resp_body)
            .unwrap_or_else(|_| json!({ "ok": false, "error": "invalid_daemon_response" })),
        Err(_) => json!({
            "ok": false,
            "error": "NovaFetch Desktop is not running on 127.0.0.1:7878",
        }),
    }
}

pub fn run_native_host_stdio() -> i32 {
    let mut stdin = io::stdin().lock();
    let mut stdout = io::stdout().lock();
    match decode_native_message(&mut stdin) {
        Ok(Some(payload)) => {
            let response = handle_native_payload(&payload);
            let _ = write_native_message(&mut stdout, &response);
            0
        }
        Ok(None) => 0,
        Err(e) => {
            let _ = write_native_message(
                &mut stdout,
                &json!({ "ok": false, "error": format!("malformed_request: {e}") }),
            );
            0
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn framing_and_extension_validation() {
        let msg = json!({ "action": "ping", "note": "utf8-✓" });
        let wire = encode_native_message(&msg);
        let decoded = decode_native_message(&mut wire.as_slice()).unwrap().unwrap();
        assert_eq!(decoded, msg);
        assert!(validate_extension_id("ABCDEFGHIJKLMNOPabcdefghijklmnop").is_ok());
        assert!(validate_extension_id("bad-id").is_err());
    }
}
