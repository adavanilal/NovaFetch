#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use novafetch_lib::native_host::{
    ensure_native_host_registered, is_native_host_invocation, notify_running_instance,
    run_native_host_stdio,
};
use novafetch_lib::utils::is_valid_download_source;

#[cfg(windows)]
fn acquire_single_instance_lock() -> bool {
    use windows_sys::Win32::Foundation::{GetLastError, ERROR_ALREADY_EXISTS};
    use windows_sys::Win32::System::Threading::CreateMutexW;
    let name: Vec<u16> = "Local\\NovaFetch_Desktop_SingleInstance_v2\0"
        .encode_utf16()
        .collect();
    unsafe {
        let handle = CreateMutexW(std::ptr::null(), 0, name.as_ptr());
        if handle.is_null() {
            return true;
        }
        GetLastError() != ERROR_ALREADY_EXISTS
    }
}

#[cfg(not(windows))]
fn acquire_single_instance_lock() -> bool {
    true
}

fn main() {
    let args: Vec<String> = std::env::args().collect();

    // 1. Instant zero-GUI Native Messaging Host mode (<10 ms startup!)
    if is_native_host_invocation(&args) {
        let code = run_native_host_stdio();
        std::process::exit(code);
    }

    // 2. CLI Extension Registration flag
    if let Some(pos) = args.iter().position(|a| a == "--register-extension") {
        let ext_id = args.get(pos + 1).map(|s| s.as_str());
        let ok = ensure_native_host_registered(ext_id).is_ok();
        std::process::exit(if ok { 0 } else { 1 });
    }

    // 3. Single-instance guard (forward focus + optional URL/magnet to running app)
    let allow_multi = args.iter().any(|a| a == "--allow-multi");
    if !allow_multi && !acquire_single_instance_lock() {
        let url_arg = args.iter().skip(1).find(|a| is_valid_download_source(a));
        notify_running_instance(url_arg.map(|s| s.as_str()));
        std::process::exit(0);
    }

    novafetch_lib::run();
}
