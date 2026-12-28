pub mod bridge;
pub mod downloader;
pub mod manager;
pub mod models;
pub mod native_host;
pub mod storage;
pub mod torrent;
pub mod utils;
pub mod video;

use bridge::{start_bridge_server, BridgeState};
use manager::DownloadManager;
use models::{
    AppSettings, BridgeStatus, DownloadsSnapshot, EnqueueRequest, HashResult, QueueConfig,
    SettingsPatch, SidecarStatus, TorrentProbeInfo, VideoProbeInfo,
};
use regex::Regex;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;
use storage::Storage;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, State, WindowEvent};
use utils::{compute_file_hash, get_or_create_bridge_token, is_valid_download_source};

struct AppState {
    manager: Arc<DownloadManager>,
}

#[tauri::command]
fn get_snapshot(state: State<'_, AppState>) -> DownloadsSnapshot {
    state.manager.snapshot()
}

#[tauri::command]
fn get_settings(state: State<'_, AppState>) -> AppSettings {
    state.manager.get_settings()
}

#[tauri::command]
fn update_settings(state: State<'_, AppState>, patch: SettingsPatch) -> AppSettings {
    state.manager.update_settings(patch)
}

#[tauri::command]
fn get_sidecar_status() -> SidecarStatus {
    video::detect_sidecars()
}

#[tauri::command]
fn get_app_version() -> String {
    env!("CARGO_PKG_VERSION").to_string()
}

#[tauri::command]
fn enqueue_download(state: State<'_, AppState>, req: EnqueueRequest) -> Result<String, String> {
    if !is_valid_download_source(&req.url) {
        return Err("Enter a valid http(s):// URL, magnet:? link, or .torrent path.".into());
    }
    state.manager.enqueue(req)
}

#[tauri::command]
fn pause_download(state: State<'_, AppState>, task_id: String) {
    state.manager.pause(&task_id);
}

#[tauri::command]
fn resume_download(state: State<'_, AppState>, task_id: String) {
    state.manager.resume(&task_id);
}

#[tauri::command]
fn cancel_download(state: State<'_, AppState>, task_id: String) {
    state.manager.cancel(&task_id);
}

#[tauri::command]
fn delete_download(state: State<'_, AppState>, task_id: String, delete_file: bool) {
    state.manager.delete(&task_id, delete_file);
}

#[tauri::command]
fn pause_all(state: State<'_, AppState>) {
    state.manager.pause_all();
}

#[tauri::command]
fn resume_all(state: State<'_, AppState>) {
    state.manager.resume_all();
}

#[tauri::command]
fn clear_completed(state: State<'_, AppState>) {
    let _ = state.manager.storage.clear_completed();
}

#[tauri::command]
fn set_task_speed_limit(state: State<'_, AppState>, task_id: String, bytes_per_sec: u64) {
    state.manager.set_task_speed_limit(&task_id, bytes_per_sec);
}

#[tauri::command]
fn update_task_destination(
    state: State<'_, AppState>,
    task_id: String,
    filename: Option<String>,
    save_folder: Option<String>,
) -> Result<String, String> {
    state
        .manager
        .update_task_destination(&task_id, filename.as_deref(), save_folder.as_deref())
}

#[tauri::command]
fn refresh_task_url(
    state: State<'_, AppState>,
    task_id: String,
    new_url: String,
) -> Result<String, String> {
    match state
        .manager
        .refresh_task_url(Some(&task_id), new_url.trim(), None, None, None, None)?
    {
        Some(id) => Ok(id),
        None => Err("Task not found".into()),
    }
}

#[tauri::command]
fn configure_queue(state: State<'_, AppState>, cfg: QueueConfig) -> Result<Vec<QueueConfig>, String> {
    state.manager.configure_queue(cfg)
}

#[tauri::command]
fn set_queue_active(
    state: State<'_, AppState>,
    name: String,
    active: bool,
) -> Result<Vec<QueueConfig>, String> {
    state.manager.set_queue_active(&name, active)
}

#[tauri::command]
async fn probe_video(url: String) -> Result<VideoProbeInfo, String> {
    video::probe_video(&url).await
}

#[tauri::command]
async fn probe_torrent(source: String) -> Result<TorrentProbeInfo, String> {
    torrent::inspect_torrent_source(&source).await
}

#[tauri::command]
async fn verify_task_hash(
    state: State<'_, AppState>,
    task_id: String,
    expected: String,
) -> Result<HashResult, String> {
    let task = state
        .manager
        .storage
        .get_task(&task_id)
        .map_err(|e| e.to_string())?
        .ok_or("Task not found")?;
    let path = task.save_path;
    let exp_clean = expected.trim().to_lowercase();
    let algo = if exp_clean.len() == 32 {
        "md5"
    } else {
        "sha256"
    };
    let algo_owned = algo.to_string();
    let digest = tokio::task::spawn_blocking(move || compute_file_hash(Path::new(&path), &algo_owned))
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?;
    let matched = if exp_clean.is_empty() {
        None
    } else {
        Some(digest.to_lowercase() == exp_clean)
    };
    Ok(HashResult {
        algorithm: algo.into(),
        digest,
        matched,
    })
}

#[tauri::command]
fn open_file(path: String) -> Result<(), String> {
    if !Path::new(&path).exists() {
        return Err("File not found on disk".into());
    }
    #[cfg(windows)]
    {
        std::process::Command::new("cmd")
            .args(["/C", "start", "", &path])
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn reveal_in_folder(path: String) -> Result<(), String> {
    #[cfg(windows)]
    {
        let p = Path::new(&path);
        if p.exists() {
            std::process::Command::new("explorer")
                .args(["/select,", &path])
                .spawn()
                .map_err(|e| e.to_string())?;
        } else if let Some(parent) = p.parent() {
            if parent.exists() {
                std::process::Command::new("explorer")
                    .arg(parent.to_string_lossy().to_string())
                    .spawn()
                    .map_err(|e| e.to_string())?;
            }
        }
    }
    Ok(())
}

#[tauri::command]
fn open_folder(path: String) -> Result<(), String> {
    #[cfg(windows)]
    {
        if Path::new(&path).exists() {
            std::process::Command::new("explorer")
                .arg(&path)
                .spawn()
                .map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}

#[tauri::command]
fn register_extension_id(state: State<'_, AppState>, extension_id: String) -> Result<Vec<String>, String> {
    let ids = native_host::save_extension_id(&extension_id)?;
    state.manager.update_settings(SettingsPatch {
        extension_ids: Some(ids.clone()),
        ..Default::default()
    });
    Ok(ids)
}

#[tauri::command]
fn register_magnet_handler() -> Result<bool, String> {
    native_host::register_magnet_handler()
}

fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

fn handle_completion_action(app: &AppHandle, action: &str) {
    if action == "Exit NovaFetch" {
        if let Some(st) = app.try_state::<AppState>() {
            st.manager.shutdown();
        }
        app.exit(0);
    } else if action == "Sleep PC" {
        #[cfg(windows)]
        unsafe {
            windows_sys::Win32::System::Power::SetSuspendState(0, 1, 0);
        }
    }
}

fn setup_tray(app: &AppHandle, manager: Arc<DownloadManager>) -> tauri::Result<()> {
    let show_i = MenuItem::with_id(app, "show", "Open NovaFetch", true, None::<&str>)?;
    let pause_i = MenuItem::with_id(app, "pause_all", "Pause all", true, None::<&str>)?;
    let resume_i = MenuItem::with_id(app, "resume_all", "Resume all", true, None::<&str>)?;
    let sep = PredefinedMenuItem::separator(app)?;
    let quit_i = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show_i, &pause_i, &resume_i, &sep, &quit_i])?;

    let mut builder = TrayIconBuilder::with_id("novafetch-tray")
        .menu(&menu)
        .tooltip("NovaFetch")
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id.as_ref() {
            "show" => show_main_window(app),
            "pause_all" => manager.pause_all(),
            "resume_all" => manager.resume_all(),
            "quit" => {
                manager.shutdown();
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        });

    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    let _ = builder.build(app)?;
    Ok(())
}

pub fn run() {
    let _ = native_host::ensure_native_host_registered(None);
    let storage = Arc::new(Storage::open_default().expect("Failed to open SQLite database"));
    let manager = DownloadManager::new(storage);
    let manager_for_setup = manager.clone();
    let token = get_or_create_bridge_token();

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .manage(AppState { manager })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                // Hide to tray instead of quitting so browser bridge stays active
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .setup(move |app| {
            let handle = app.handle().clone();
            let mgr = manager_for_setup.clone();

            let handle_action = handle.clone();
            mgr.set_completion_action_handler(Arc::new(move |_q, action| {
                handle_completion_action(&handle_action, &action);
            }));

            let _ = setup_tray(&handle, mgr.clone());

            // Start async scheduler, local HTTP bridge, live snapshot emitter, and clipboard watcher
            let rt_mgr = mgr.clone();
            let rt_handle = handle.clone();
            tauri::async_runtime::spawn(async move {
                rt_mgr.start_scheduler();

                let focus_h = rt_handle.clone();
                let inc_h = rt_handle.clone();
                let bridge_state = BridgeState {
                    manager: rt_mgr.clone(),
                    token,
                    on_focus: Arc::new(move || show_main_window(&focus_h)),
                    on_incoming: Arc::new(move |tid| {
                        let _ = inc_h.emit("downloads:incoming", tid);
                    }),
                };

                match start_bridge_server(7878, bridge_state).await {
                    Ok(port) => rt_mgr.set_bridge_status(BridgeStatus {
                        online: true,
                        host: "127.0.0.1".into(),
                        port,
                        error: None,
                    }),
                    Err(err) => rt_mgr.set_bridge_status(BridgeStatus {
                        online: false,
                        host: "127.0.0.1".into(),
                        port: 7878,
                        error: Some(err),
                    }),
                }

                // Live push emitter (smooth ~250 ms updates, zero frontend polling)
                let snap_mgr = rt_mgr.clone();
                let snap_h = rt_handle.clone();
                tokio::spawn(async move {
                    loop {
                        let snap = snap_mgr.snapshot();
                        let _ = snap_h.emit("downloads:snapshot", &snap);
                        tokio::time::sleep(Duration::from_millis(250)).await;
                    }
                });

                // Optional clipboard monitor
                let clip_mgr = rt_mgr.clone();
                let clip_h = rt_handle.clone();
                tokio::spawn(async move {
                    let re = Regex::new(
                        r"(?i)^(magnet:\?xt=urn:btih:.+|https?://.+(\.(zip|rar|7z|tar|gz|exe|msi|iso|mp4|mkv|webm|mp3|m4a|pdf|m3u8|mpd|torrent)(\?.*)?|(youtube\.com/watch|youtu\.be/|vimeo\.com/)))",
                    )
                    .unwrap();
                    let mut last_seen = String::new();
                    loop {
                        tokio::time::sleep(Duration::from_millis(1400)).await;
                        if !clip_mgr.get_settings().clipboard_monitor {
                            continue;
                        }
                        let text = tokio::task::spawn_blocking(|| {
                            arboard::Clipboard::new().ok().and_then(|mut c| c.get_text().ok())
                        })
                        .await
                        .ok()
                        .flatten();
                        if let Some(raw) = text {
                            let trimmed = raw.trim().to_string();
                            if trimmed != last_seen && re.is_match(&trimmed) {
                                last_seen = trimmed.clone();
                                show_main_window(&clip_h);
                                let _ = clip_h.emit("clipboard:url", trimmed);
                            }
                        }
                    }
                });
            });

            // Forward initial CLI URL/magnet argument into Add modal
            let args: Vec<String> = std::env::args().collect();
            if let Some(url_arg) = args.iter().skip(1).find(|a| is_valid_download_source(a)) {
                let h = handle.clone();
                let u = url_arg.clone();
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(Duration::from_millis(450)).await;
                    let _ = h.emit("clipboard:url", u);
                });
            }

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_snapshot,
            get_settings,
            update_settings,
            get_sidecar_status,
            get_app_version,
            enqueue_download,
            pause_download,
            resume_download,
            cancel_download,
            delete_download,
            pause_all,
            resume_all,
            clear_completed,
            set_task_speed_limit,
            update_task_destination,
            refresh_task_url,
            configure_queue,
            set_queue_active,
            probe_video,
            probe_torrent,
            verify_task_hash,
            open_file,
            reveal_in_folder,
            open_folder,
            register_extension_id,
            register_magnet_handler,
        ])
        .run(tauri::generate_context!())
        .expect("error while running NovaFetch");
}
