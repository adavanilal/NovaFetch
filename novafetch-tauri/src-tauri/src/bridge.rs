use crate::manager::DownloadManager;
use crate::models::EnqueueRequest;
use crate::utils::{constant_time_eq, is_safe_save_folder, is_valid_download_source};
use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::IntoResponse;
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};
use std::sync::Arc;
use tokio::net::TcpListener;

const MAX_BODY_BYTES: usize = 5 * 1024 * 1024;

#[derive(Clone)]
pub struct BridgeState {
    pub manager: Arc<DownloadManager>,
    pub token: String,
    pub on_focus: Arc<dyn Fn() + Send + Sync>,
    pub on_incoming: Arc<dyn Fn(String) + Send + Sync>,
}

fn check_auth(headers: &HeaderMap, expected: &str) -> bool {
    if expected.is_empty() {
        return false;
    }
    headers
        .get("x-novafetch-token")
        .and_then(|v| v.to_str().ok())
        .map(|provided| constant_time_eq(provided.trim(), expected))
        .unwrap_or(false)
}

fn json_resp(status: StatusCode, body: Value) -> impl IntoResponse {
    (
        status,
        [
            ("cache-control", "no-store"),
            ("x-content-type-options", "nosniff"),
        ],
        Json(body),
    )
}

async fn ping_handler() -> impl IntoResponse {
    json_resp(
        StatusCode::OK,
        json!({
            "ok": true,
            "daemon": "novafetch-desktop",
            "version": env!("CARGO_PKG_VERSION")
        }),
    )
}

async fn focus_handler(State(st): State<BridgeState>, headers: HeaderMap) -> impl IntoResponse {
    if !check_auth(&headers, &st.token) {
        return json_resp(StatusCode::UNAUTHORIZED, json!({ "ok": false, "error": "unauthorized" }));
    }
    (st.on_focus)();
    json_resp(
        StatusCode::OK,
        json!({
            "ok": true,
            "focused": true,
            "version": env!("CARGO_PKG_VERSION")
        }),
    )
}

async fn enqueue_handler(
    State(st): State<BridgeState>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> impl IntoResponse {
    if !check_auth(&headers, &st.token) {
        return json_resp(StatusCode::UNAUTHORIZED, json!({ "ok": false, "error": "unauthorized" }));
    }
    let url = body.get("url").and_then(|v| v.as_str()).unwrap_or("").trim();
    if !is_valid_download_source(url) {
        return json_resp(StatusCode::BAD_REQUEST, json!({ "ok": false, "error": "invalid_url" }));
    }
    let save_folder = body
        .get("saveFolder")
        .and_then(|v| v.as_str())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    if let Some(ref f) = save_folder {
        if !is_safe_save_folder(f) {
            return json_resp(
                StatusCode::BAD_REQUEST,
                json!({ "ok": false, "error": "invalid_save_folder" }),
            );
        }
    }
    let connections = match body.get("connections") {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => n.as_u64().map(|v| v as u32),
        _ => {
            return json_resp(
                StatusCode::BAD_REQUEST,
                json!({ "ok": false, "error": "invalid_params" }),
            );
        }
    };
    let speed_limit = match body.get("speedLimit") {
        None | Some(Value::Null) => None,
        Some(Value::Number(n)) => n.as_u64(),
        _ => {
            return json_resp(
                StatusCode::BAD_REQUEST,
                json!({ "ok": false, "error": "invalid_params" }),
            );
        }
    };

    let req = EnqueueRequest {
        url: url.to_string(),
        filename: body.get("suggestedFilename").and_then(|v| v.as_str()).map(|s| s.to_string()),
        save_folder,
        connections,
        format_id: body.get("formatId").and_then(|v| v.as_str()).map(|s| s.to_string()),
        queue_name: body.get("queueName").and_then(|v| v.as_str()).map(|s| s.to_string()),
        speed_limit,
        is_video: body.get("isVideo").and_then(|v| v.as_bool()),
        referrer: body.get("referrer").and_then(|v| v.as_str()).map(|s| s.to_string()),
        cookies: body.get("cookies").and_then(|v| v.as_str()).map(|s| s.to_string()),
        user_agent: body.get("userAgent").and_then(|v| v.as_str()).map(|s| s.to_string()),
    };

    match st.manager.enqueue(req) {
        Ok(id) => {
            (st.on_incoming)(id.clone());
            json_resp(StatusCode::OK, json!({ "ok": true, "jobId": id, "source": "desktop-app" }))
        }
        Err(e) => json_resp(StatusCode::INTERNAL_SERVER_ERROR, json!({ "ok": false, "error": e })),
    }
}

async fn enqueue_batch_handler(
    State(st): State<BridgeState>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> impl IntoResponse {
    if !check_auth(&headers, &st.token) {
        return json_resp(StatusCode::UNAUTHORIZED, json!({ "ok": false, "error": "unauthorized" }));
    }
    let Some(items) = body.get("items").and_then(|v| v.as_array()) else {
        return json_resp(StatusCode::BAD_REQUEST, json!({ "ok": false, "error": "empty_batch" }));
    };
    if items.is_empty() {
        return json_resp(StatusCode::BAD_REQUEST, json!({ "ok": false, "error": "empty_batch" }));
    }
    let default_q = body.get("queueName").and_then(|v| v.as_str()).map(|s| s.to_string());
    let mut job_ids = Vec::new();
    for item in items {
        let url = item.get("url").and_then(|v| v.as_str()).unwrap_or("").trim();
        if !is_valid_download_source(url) {
            continue;
        }
        let req = EnqueueRequest {
            url: url.to_string(),
            filename: item
                .get("suggestedFilename")
                .or_else(|| item.get("filename"))
                .and_then(|v| v.as_str())
                .map(|s| s.to_string()),
            referrer: item.get("referrer").and_then(|v| v.as_str()).map(|s| s.to_string()),
            cookies: item.get("cookies").and_then(|v| v.as_str()).map(|s| s.to_string()),
            user_agent: item.get("userAgent").and_then(|v| v.as_str()).map(|s| s.to_string()),
            format_id: item.get("formatId").and_then(|v| v.as_str()).map(|s| s.to_string()),
            queue_name: item
                .get("queueName")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .or_else(|| default_q.clone()),
            ..Default::default()
        };
        if let Ok(id) = st.manager.enqueue(req) {
            job_ids.push(id);
        }
    }
    if job_ids.is_empty() {
        return json_resp(StatusCode::BAD_REQUEST, json!({ "ok": false, "error": "invalid_url" }));
    }
    json_resp(
        StatusCode::OK,
        json!({ "ok": true, "jobIds": job_ids, "count": job_ids.len(), "source": "desktop-app" }),
    )
}

async fn refresh_url_handler(
    State(st): State<BridgeState>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> impl IntoResponse {
    if !check_auth(&headers, &st.token) {
        return json_resp(StatusCode::UNAUTHORIZED, json!({ "ok": false, "error": "unauthorized" }));
    }
    let url = body.get("url").and_then(|v| v.as_str()).unwrap_or("").trim();
    let low = url.to_lowercase();
    if !low.starts_with("http://") && !low.starts_with("https://") {
        return json_resp(StatusCode::BAD_REQUEST, json!({ "ok": false, "error": "invalid_url" }));
    }
    let job_id = body.get("jobId").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let cookies = body.get("cookies").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let referrer = body.get("referrer").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let ua = body.get("userAgent").and_then(|v| v.as_str()).filter(|s| !s.is_empty());
    let suggested = body.get("suggestedFilename").and_then(|v| v.as_str()).filter(|s| !s.is_empty());

    match st.manager.refresh_task_url(job_id, url, cookies, referrer, ua, suggested) {
        Ok(Some(id)) => json_resp(StatusCode::OK, json!({ "ok": true, "jobId": id, "refreshed": true })),
        Ok(None) => json_resp(StatusCode::NOT_FOUND, json!({ "ok": false, "error": "no_matching_expired_task" })),
        Err(e) => json_resp(StatusCode::INTERNAL_SERVER_ERROR, json!({ "ok": false, "error": e })),
    }
}

async fn list_jobs_handler(State(st): State<BridgeState>, headers: HeaderMap) -> impl IntoResponse {
    if !check_auth(&headers, &st.token) {
        return json_resp(StatusCode::UNAUTHORIZED, json!({ "ok": false, "error": "unauthorized" }));
    }
    // DownloadTask marks `cookies` with #[serde(skip_serializing)] so cookies are never exposed
    let tasks = st.manager.get_live_tasks();
    json_resp(StatusCode::OK, serde_json::to_value(tasks).unwrap_or_else(|_| json!([])))
}

async fn get_job_handler(
    State(st): State<BridgeState>,
    headers: HeaderMap,
    Path(id): Path<String>,
) -> impl IntoResponse {
    if !check_auth(&headers, &st.token) {
        return json_resp(StatusCode::UNAUTHORIZED, json!({ "ok": false, "error": "unauthorized" }));
    }
    match st.manager.get_live_task(&id) {
        Some(task) => json_resp(StatusCode::OK, serde_json::to_value(task).unwrap_or_else(|_| json!({}))),
        None => json_resp(StatusCode::NOT_FOUND, json!({ "ok": false, "error": "not_found" })),
    }
}

pub fn build_router(state: BridgeState) -> Router {
    Router::new()
        .route("/ping", post(ping_handler))
        .route("/focus", post(focus_handler))
        .route("/enqueue", post(enqueue_handler))
        .route("/enqueue-batch", post(enqueue_batch_handler))
        .route("/refresh-url", post(refresh_url_handler))
        .route("/jobs", get(list_jobs_handler))
        .route("/jobs/{id}", get(get_job_handler))
        .layer(DefaultBodyLimit::max(MAX_BODY_BYTES))
        .with_state(state)
}

pub async fn start_bridge_server(port: u16, state: BridgeState) -> Result<u16, String> {
    let listener = TcpListener::bind(("127.0.0.1", port))
        .await
        .map_err(|e| e.to_string())?;
    let bound_port = listener.local_addr().map_err(|e| e.to_string())?.port();
    let app = build_router(state);
    tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    Ok(bound_port)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::storage::Storage;

    #[tokio::test]
    async fn bridge_auth_cookie_redaction_and_guards() {
        let dir = std::env::temp_dir().join(format!("nf_bridge_rs_{}", uuid::Uuid::new_v4()));
        std::fs::create_dir_all(&dir).unwrap();
        let st = Arc::new(Storage::open(&dir.join("test.db")).unwrap());
        let mgr = DownloadManager::new(st);
        let token = "test-secret-token-123456".to_string();
        let port = start_bridge_server(
            0,
            BridgeState {
                manager: mgr.clone(),
                token: token.clone(),
                on_focus: Arc::new(|| {}),
                on_incoming: Arc::new(|_| {}),
            },
        )
        .await
        .unwrap();

        let client = reqwest::Client::new();
        let base = format!("http://127.0.0.1:{port}");

        // /ping is public
        let ping = client.post(format!("{base}/ping")).send().await.unwrap();
        assert_eq!(ping.status().as_u16(), 200);

        // /jobs without token -> 401 and no wildcard CORS
        let unauth = client.get(format!("{base}/jobs")).send().await.unwrap();
        assert_eq!(unauth.status().as_u16(), 401);
        assert!(unauth.headers().get("access-control-allow-origin").is_none());

        // /enqueue unsafe saveFolder -> 400
        let bad_dir = client
            .post(format!("{base}/enqueue"))
            .header("X-NovaFetch-Token", &token)
            .header("Content-Type", "application/json")
            .body(
                json!({
                    "url": "https://example.com/a.zip",
                    "saveFolder": "C:\\Windows\\System32"
                })
                .to_string(),
            )
            .send()
            .await
            .unwrap();
        assert_eq!(bad_dir.status().as_u16(), 400);

        // /refresh-url rejects magnet:?
        let bad_ref = client
            .post(format!("{base}/refresh-url"))
            .header("X-NovaFetch-Token", &token)
            .header("Content-Type", "application/json")
            .body(
                json!({
                    "url": "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                })
                .to_string(),
            )
            .send()
            .await
            .unwrap();
        assert_eq!(bad_ref.status().as_u16(), 400);

        // Enqueue with cookie -> GET /jobs never exposes cookie
        let enq = client
            .post(format!("{base}/enqueue"))
            .header("X-NovaFetch-Token", &token)
            .header("Content-Type", "application/json")
            .body(
                json!({
                    "url": "https://example.com/secret.bin",
                    "cookies": "SESSION=topsecret"
                })
                .to_string(),
            )
            .send()
            .await
            .unwrap();
        assert_eq!(enq.status().as_u16(), 200);

        let jobs_text = client
            .get(format!("{base}/jobs"))
            .header("X-NovaFetch-Token", &token)
            .send()
            .await
            .unwrap()
            .text()
            .await
            .unwrap();
        let jobs: Value = serde_json::from_str(&jobs_text).unwrap();
        let arr = jobs.as_array().unwrap();
        assert_eq!(arr.len(), 1);
        assert!(arr[0].get("cookies").is_none());

        mgr.shutdown();
        let _ = std::fs::remove_dir_all(&dir);
    }
}
