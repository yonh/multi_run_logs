//! multi_run_logs 服务端：聚合各设备上报的打卡记录（SPEC §4/§6）。
//! 客户端持有权威状态，服务端只做聚合存储与查询。

use std::sync::{Arc, Mutex};

use axum::{
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode},
    middleware::{self, Next},
    response::Response,
    routing::{get, post, put},
    Json, Router,
};
use chrono::{Local, Utc};
use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Value};
use tower_http::cors::{Any, CorsLayer};

type Db = Arc<Mutex<Connection>>;

#[derive(Clone)]
struct AppState {
    db: Db,
}

fn now_iso() -> String {
    Utc::now().to_rfc3339()
}

fn today() -> String {
    Local::now().format("%Y-%m-%d").to_string()
}

/// status 完成度排序：confirmed > opened > none（SPEC §4 冲突规则）。
fn status_rank(s: &str) -> i32 {
    match s {
        "confirmed" => 2,
        "opened" => 1,
        _ => 0,
    }
}

/// 当日完成判定（SPEC §3）：auto → opened/confirmed；manual → confirmed。
fn is_done(mode: &str, status: &str) -> bool {
    match mode {
        "manual" => status == "confirmed",
        _ => status == "opened" || status == "confirmed",
    }
}

fn err(status: StatusCode, msg: impl Into<String>) -> (StatusCode, Json<Value>) {
    (status, Json(json!({"error": msg.into()})))
}

type ApiResult = Result<Json<Value>, (StatusCode, Json<Value>)>;

fn init_db(conn: &Connection) -> rusqlite::Result<()> {
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS devices(
            device_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tracked_apps(
            device_id TEXT NOT NULL,
            package_name TEXT NOT NULL,
            label TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'auto',
            enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(device_id, package_name)
        );
        CREATE TABLE IF NOT EXISTS daily_records(
            device_id TEXT NOT NULL,
            date TEXT NOT NULL,
            package_name TEXT NOT NULL,
            open_count INTEGER NOT NULL DEFAULT 0,
            first_open_at TEXT,
            last_open_at TEXT,
            status TEXT NOT NULL DEFAULT 'none',
            confirmed_at TEXT,
            PRIMARY KEY(device_id, date, package_name)
        );",
    )
}

/// 中间件：带 X-Device-Id 的每个请求都刷新该设备 last_seen_at（SPEC §3）。
async fn touch_last_seen(
    State(state): State<AppState>,
    headers: HeaderMap,
    req: axum::extract::Request,
    next: Next,
) -> Response {
    if let Some(id) = headers.get("x-device-id").and_then(|v| v.to_str().ok()) {
        if !id.is_empty() {
            let db = state.db.clone();
            let id = id.to_string();
            let _ = tokio::task::spawn_blocking(move || {
                if let Ok(conn) = db.lock() {
                    let _ = conn.execute(
                        "UPDATE devices SET last_seen_at=?1 WHERE device_id=?2",
                        params![now_iso(), id],
                    );
                }
            })
            .await;
        }
    }
    next.run(req).await
}

// ---------- 数据类型 ----------

#[derive(Deserialize)]
struct PutDeviceBody {
    name: String,
}

#[derive(Deserialize)]
struct InApp {
    package_name: String,
    label: String,
    #[serde(default = "default_mode")]
    mode: String,
    #[serde(default = "default_true")]
    enabled: bool,
    #[serde(default)]
    sort_order: i64,
}

fn default_mode() -> String {
    "auto".into()
}
fn default_true() -> bool {
    true
}

#[derive(Deserialize)]
struct PutAppsBody {
    apps: Vec<InApp>,
}

#[derive(Deserialize)]
struct InRecord {
    package_name: String,
    #[serde(default)]
    open_count: i64,
    #[serde(default)]
    first_open_at: Option<String>,
    #[serde(default)]
    last_open_at: Option<String>,
    #[serde(default = "default_status")]
    status: String,
    #[serde(default)]
    confirmed_at: Option<String>,
}

fn default_status() -> String {
    "none".into()
}

#[derive(Deserialize)]
struct SyncBody {
    date: String,
    records: Vec<InRecord>,
}

#[derive(Deserialize)]
struct DateQuery {
    date: Option<String>,
}

fn app_json(device_id: &str, r: &rusqlite::Row) -> rusqlite::Result<Value> {
    let mode: String = r.get(3)?;
    let status: String = r.get(8)?;
    let enabled: i64 = r.get(4)?;
    Ok(json!({
        "device_id": device_id,
        "package_name": r.get::<_, String>(1)?,
        "label": r.get::<_, String>(2)?,
        "mode": mode,
        "enabled": enabled != 0,
        "sort_order": r.get::<_, i64>(5)?,
        "open_count": r.get::<_, i64>(6)?,
        "first_open_at": r.get::<_, Option<String>>(7).unwrap_or(None),
        "status": status,
        "last_open_at": r.get::<_, Option<String>>(9).unwrap_or(None),
        "confirmed_at": r.get::<_, Option<String>>(10).unwrap_or(None),
        "done": is_done(&mode, &status),
    }))
}

// ---------- handlers ----------

async fn health() -> Json<Value> {
    Json(json!({"ok": true}))
}

async fn put_device(
    State(s): State<AppState>,
    Path(device_id): Path<String>,
    Json(body): Json<PutDeviceBody>,
) -> ApiResult {
    let db = s.db.clone();
    tokio::task::spawn_blocking(move || {
        let conn = db.lock().unwrap();
        let now = now_iso();
        conn.execute(
            "INSERT INTO devices(device_id,name,created_at,last_seen_at)
             VALUES(?1,?2,?3,?3)
             ON CONFLICT(device_id) DO UPDATE SET name=excluded.name",
            params![device_id, body.name, now],
        )
        .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let (name, created, seen): (String, String, String) = conn
            .query_row(
                "SELECT name,created_at,last_seen_at FROM devices WHERE device_id=?1",
                params![device_id],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
            )
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(Json(json!({
            "device_id": device_id, "name": name,
            "created_at": created, "last_seen_at": seen,
        })))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

/// 某设备当日的 apps + records 聚合行。
fn load_day(conn: &Connection, device_id: &str, date: &str) -> rusqlite::Result<Vec<Value>> {
    let mut stmt = conn.prepare(
        "SELECT a.device_id, a.package_name, a.label, a.mode, a.enabled, a.sort_order,
                COALESCE(r.open_count,0), r.first_open_at, COALESCE(r.status,'none'),
                r.last_open_at, r.confirmed_at
         FROM tracked_apps a
         LEFT JOIN daily_records r
           ON r.device_id=a.device_id AND r.date=?2 AND r.package_name=a.package_name
         WHERE a.device_id=?1
         ORDER BY a.sort_order, a.package_name",
    )?;
    let rows = stmt.query_map(params![device_id, date], |r| app_json(device_id, r))?;
    rows.collect()
}

fn day_stats(apps: &[Value]) -> (usize, usize) {
    let enabled: Vec<_> = apps
        .iter()
        .filter(|a| a["enabled"].as_bool().unwrap_or(false))
        .collect();
    let done = enabled
        .iter()
        .filter(|a| a["done"].as_bool().unwrap_or(false))
        .count();
    (done, enabled.len())
}

async fn get_devices(State(s): State<AppState>) -> ApiResult {
    let db = s.db.clone();
    tokio::task::spawn_blocking(move || {
        let conn = db.lock().unwrap();
        let mut stmt = conn
            .prepare("SELECT device_id,name,created_at,last_seen_at FROM devices ORDER BY created_at")
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let devs: Vec<(String, String, String, String)> = stmt
            .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            .collect::<rusqlite::Result<_>>()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let today = today();
        let mut out = Vec::new();
        for (id, name, created, seen) in devs {
            let apps = load_day(&conn, &id, &today)
                .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let (done, total) = day_stats(&apps);
            out.push(json!({
                "device_id": id, "name": name, "created_at": created,
                "last_seen_at": seen, "done": done, "total": total,
            }));
        }
        Ok(Json(json!({"devices": out})))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

async fn put_apps(
    State(s): State<AppState>,
    Path(device_id): Path<String>,
    Json(body): Json<PutAppsBody>,
) -> ApiResult {
    let db = s.db.clone();
    tokio::task::spawn_blocking(move || {
        let mut conn = db.lock().unwrap();
        let exists: Option<String> = conn
            .query_row(
                "SELECT device_id FROM devices WHERE device_id=?1",
                params![device_id],
                |r| r.get(0),
            )
            .optional()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        if exists.is_none() {
            return Err(err(StatusCode::NOT_FOUND, "device not registered"));
        }
        let tx = conn
            .transaction()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        tx.execute(
            "DELETE FROM tracked_apps WHERE device_id=?1",
            params![device_id],
        )
        .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        for a in &body.apps {
            tx.execute(
                "INSERT INTO tracked_apps(device_id,package_name,label,mode,enabled,sort_order)
                 VALUES(?1,?2,?3,?4,?5,?6)",
                params![
                    device_id,
                    a.package_name,
                    a.label,
                    a.mode,
                    a.enabled as i64,
                    a.sort_order
                ],
            )
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        }
        tx.commit()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let mut stmt = conn
            .prepare(
                "SELECT package_name,label,mode,enabled,sort_order FROM tracked_apps
                 WHERE device_id=?1 ORDER BY sort_order,package_name",
            )
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let apps: Vec<Value> = stmt
            .query_map(params![device_id], |r| {
                Ok(json!({
                    "package_name": r.get::<_,String>(0)?,
                    "label": r.get::<_,String>(1)?,
                    "mode": r.get::<_,String>(2)?,
                    "enabled": r.get::<_,i64>(3)? != 0,
                    "sort_order": r.get::<_,i64>(4)?,
                }))
            })
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            .collect::<rusqlite::Result<_>>()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(Json(json!({"apps": apps})))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

async fn get_apps(State(s): State<AppState>, Path(device_id): Path<String>) -> ApiResult {
    let db = s.db.clone();
    tokio::task::spawn_blocking(move || {
        let conn = db.lock().unwrap();
        let mut stmt = conn
            .prepare(
                "SELECT package_name,label,mode,enabled,sort_order FROM tracked_apps
                 WHERE device_id=?1 ORDER BY sort_order,package_name",
            )
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let apps: Vec<Value> = stmt
            .query_map(params![device_id], |r| {
                Ok(json!({
                    "package_name": r.get::<_,String>(0)?,
                    "label": r.get::<_,String>(1)?,
                    "mode": r.get::<_,String>(2)?,
                    "enabled": r.get::<_,i64>(3)? != 0,
                    "sort_order": r.get::<_,i64>(4)?,
                }))
            })
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            .collect::<rusqlite::Result<_>>()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(Json(json!({"apps": apps})))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

/// POST sync：以 (device_id,date,package_name) 为键 upsert；
/// open_count 取较大值；status 取更"完成"的值；时间戳合并取
/// first=最早 / last|confirmed=最新（与客户端 merge 语义一致，保证不降级）。
async fn post_sync(
    State(s): State<AppState>,
    Path(device_id): Path<String>,
    Json(body): Json<SyncBody>,
) -> ApiResult {
    let db = s.db.clone();
    tokio::task::spawn_blocking(move || {
        let mut conn = db.lock().unwrap();
        let tx = conn
            .transaction()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        for rec in &body.records {
            let existing: Option<(i64, Option<String>, Option<String>, String, Option<String>)> = tx
                .query_row(
                    "SELECT open_count,first_open_at,last_open_at,status,confirmed_at
                     FROM daily_records WHERE device_id=?1 AND date=?2 AND package_name=?3",
                    params![device_id, body.date, rec.package_name],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
                )
                .optional()
                .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let (oc, first, last, status, confirmed) = match existing {
                None => (
                    rec.open_count,
                    rec.first_open_at.clone(),
                    rec.last_open_at.clone(),
                    rec.status.clone(),
                    rec.confirmed_at.clone(),
                ),
                Some((eoc, efirst, elast, estatus, econf)) => {
                    let pick = |a: Option<String>, b: Option<String>, earlier: bool| {
                        match (a, b) {
                            (Some(x), Some(y)) => Some(if (x < y) == earlier { x } else { y }),
                            (x, y) => x.or(y),
                        }
                    };
                    (
                        eoc.max(rec.open_count),
                        pick(efirst, rec.first_open_at.clone(), true),
                        pick(elast, rec.last_open_at.clone(), false),
                        if status_rank(&estatus) >= status_rank(&rec.status) {
                            estatus
                        } else {
                            rec.status.clone()
                        },
                        pick(econf, rec.confirmed_at.clone(), false),
                    )
                }
            };
            tx.execute(
                "INSERT INTO daily_records(device_id,date,package_name,open_count,
                    first_open_at,last_open_at,status,confirmed_at)
                 VALUES(?1,?2,?3,?4,?5,?6,?7,?8)
                 ON CONFLICT(device_id,date,package_name) DO UPDATE SET
                    open_count=excluded.open_count, first_open_at=excluded.first_open_at,
                    last_open_at=excluded.last_open_at, status=excluded.status,
                    confirmed_at=excluded.confirmed_at",
                params![device_id, body.date, rec.package_name, oc, first, last, status, confirmed],
            )
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        }
        tx.commit()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(Json(json!({"ok": true, "synced": body.records.len()})))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

async fn get_status(
    State(s): State<AppState>,
    Path(device_id): Path<String>,
    Query(q): Query<DateQuery>,
) -> ApiResult {
    let db = s.db.clone();
    let date = q.date.unwrap_or_else(today);
    tokio::task::spawn_blocking(move || {
        let conn = db.lock().unwrap();
        let apps = load_day(&conn, &device_id, &date)
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let (done, total) = day_stats(&apps);
        Ok(Json(json!({
            "device_id": device_id, "date": date,
            "done": done, "total": total, "apps": apps,
        })))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

async fn get_summary(State(s): State<AppState>, Query(q): Query<DateQuery>) -> ApiResult {
    let db = s.db.clone();
    let date = q.date.unwrap_or_else(today);
    tokio::task::spawn_blocking(move || {
        let conn = db.lock().unwrap();
        let mut stmt = conn
            .prepare("SELECT device_id,name,last_seen_at FROM devices ORDER BY created_at")
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let devs: Vec<(String, String, String)> = stmt
            .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
            .collect::<rusqlite::Result<_>>()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let mut out = Vec::new();
        for (id, name, seen) in devs {
            // 总览只含 enabled 的监控 App（SPEC §4 master 视图）。
            let all = load_day(&conn, &id, &date)
                .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let apps: Vec<Value> = all
                .into_iter()
                .filter(|a| a["enabled"].as_bool().unwrap_or(false))
                .collect();
            let (done, total) = day_stats(&apps);
            out.push(json!({
                "device_id": id, "name": name, "last_seen_at": seen,
                "done": done, "total": total, "apps": apps,
            }));
        }
        Ok(Json(json!({"date": date, "devices": out})))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

#[tokio::main]
async fn main() {
    let db_path = std::env::var("DB_PATH").unwrap_or_else(|_| "/data/app.db".into());
    if let Some(parent) = std::path::Path::new(&db_path).parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let conn = Connection::open(&db_path).expect("open db");
    init_db(&conn).expect("init schema");

    let state = AppState {
        db: Arc::new(Mutex::new(conn)),
    };

    let api = Router::new()
        .route("/health", get(health))
        .route("/devices", get(get_devices))
        .route("/devices/{device_id}", put(put_device))
        .route(
            "/devices/{device_id}/apps",
            put(put_apps).get(get_apps),
        )
        .route("/devices/{device_id}/sync", post(post_sync))
        .route("/devices/{device_id}/status", get(get_status))
        .route("/summary", get(get_summary))
        .layer(middleware::from_fn_with_state(
            state.clone(),
            touch_last_seen,
        ))
        .with_state(state);

    // 宽松 CORS（内网工具，无鉴权）。
    let cors = CorsLayer::new()
        .allow_origin(Any)
        .allow_methods(Any)
        .allow_headers(Any);

    let app = Router::new().nest("/api/v1", api).layer(cors);
    let port = std::env::var("PORT").unwrap_or_else(|_| "8080".into());
    let addr = format!("0.0.0.0:{port}");
    println!("listening on {addr}, db={db_path}");
    let listener = tokio::net::TcpListener::bind(&addr).await.expect("bind");
    axum::serve(listener, app).await.expect("serve");
}
