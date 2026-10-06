//! multi_run_logs 服务端：聚合各设备上报的打卡记录（SPEC §4/§6），
//! 并承接主控端下发的远程指令（SPEC §6.5）。
//! 客户端持有权威打卡状态，服务端只做聚合存储与查询。

mod console;

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration as StdDuration, Instant};

use axum::{
    extract::{Path, Query, State},
    http::{header::CONTENT_TYPE, HeaderMap, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post, put},
    Json, Router,
};
use chrono::{DateTime, Duration, Local, Utc};
use rusqlite::{params, Connection, OptionalExtension};
use serde::Deserialize;
use serde_json::{json, Value};
use tokio::sync::Notify;
use tower_http::cors::{Any, CorsLayer};

type Db = Arc<Mutex<Connection>>;

#[derive(Clone)]
struct AppState {
    db: Db,
    /// 每设备一个唤醒器：新指令入库后唤醒该设备上挂起的长轮询（SPEC §6.5）。
    notify: Arc<Mutex<HashMap<String, Arc<Notify>>>>,
    /// 长轮询写 last_seen_at 的节流记录（每设备 >60s 才写一次）。
    seen_write: Arc<Mutex<HashMap<String, DateTime<Utc>>>>,
    /// 指令 TTL 秒数（默认 300 = 5min）与重投间隔秒数（默认 90）。
    cmd_ttl_secs: i64,
    cmd_retry_secs: i64,
    /// 非空时 POST /commands 与 GET /console 需要 X-Admin-Token 或 ?token=。
    console_token: String,
}

/// 长轮询 last_seen_at 写入节流：每设备最多 60s 一次（SPEC §6.5）。
const SEEN_THROTTLE_SECS: i64 = 60;
/// 长轮询 wait 上限，避免单个连接长期占用。
const POLL_MAX_WAIT_SECS: u64 = 120;
const CMD_STATES: [&str; 6] = ["pending", "accepted", "done", "failed", "skipped", "expired"];
const CMD_TERMINAL: [&str; 4] = ["done", "failed", "skipped", "expired"];

fn now_iso() -> String {
    Utc::now().to_rfc3339()
}

/// 指令表时间戳：固定宽度 UTC，便于在 SQLite 里直接做字符串比较（TTL/重投判定）。
fn ts(t: DateTime<Utc>) -> String {
    t.format("%Y-%m-%dT%H:%M:%S%.3fZ").to_string()
}

fn ts_now() -> String {
    ts(Utc::now())
}

fn ts_ago(secs: i64) -> String {
    ts(Utc::now() - Duration::seconds(secs))
}

fn ts_plus(secs: i64) -> String {
    ts(Utc::now() + Duration::seconds(secs))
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

fn is_terminal_cmd(status: &str) -> bool {
    CMD_TERMINAL.contains(&status)
}

fn err(status: StatusCode, msg: impl Into<String>) -> (StatusCode, Json<Value>) {
    (status, Json(json!({ "error": msg.into() })))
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
        );
        CREATE TABLE IF NOT EXISTS commands(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id TEXT NOT NULL,
            type TEXT NOT NULL,
            package_name TEXT,
            status TEXT NOT NULL DEFAULT 'pending',
            attempt INTEGER NOT NULL DEFAULT 1,
            detail TEXT,
            evidence TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            delivered_at TEXT,
            acked_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_commands_device ON commands(device_id, id);
        CREATE INDEX IF NOT EXISTS idx_commands_state ON commands(device_id, status);",
    )?;
    // 老库迁移（SPEC §6.5 新增字段）：补列，不动已有数据。
    add_column(conn, "daily_records", "remote_triggered", "INTEGER NOT NULL DEFAULT 0")?;
    for (col, decl) in [
        ("evidence", "TEXT"),
        ("delivered_at", "TEXT"),
        ("acked_at", "TEXT"),
    ] {
        add_column(conn, "commands", col, decl)?;
    }
    Ok(())
}

fn add_column(conn: &Connection, table: &str, column: &str, decl: &str) -> rusqlite::Result<()> {
    let mut stmt = conn.prepare(&format!("PRAGMA table_info({table})"))?;
    let mut rows = stmt.query([])?;
    while let Some(r) = rows.next()? {
        let name: String = r.get(1)?;
        if name == column {
            return Ok(());
        }
    }
    drop(rows);
    drop(stmt);
    conn.execute_batch(&format!("ALTER TABLE {table} ADD COLUMN {column} {decl}"))
}

/// 中间件：带 X-Device-Id 的每个请求都刷新该设备 last_seen_at（SPEC §3）；
/// 长轮询（路径以 /commands 结尾）按设备节流，避免 5s 一写 SQLite（SPEC §6.5）。
async fn touch_last_seen(
    State(state): State<AppState>,
    headers: HeaderMap,
    req: axum::extract::Request,
    next: Next,
) -> Response {
    if let Some(id) = headers.get("x-device-id").and_then(|v| v.to_str().ok()) {
        if !id.is_empty() {
            let throttled = req.uri().path().ends_with("/commands");
            if !(throttled && !due_last_seen_write(&state, id)) {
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
    }
    next.run(req).await
}

/// 节流判断：距上次写入超过 60s 才允许写。
fn due_last_seen_write(state: &AppState, device_id: &str) -> bool {
    let mut guard = state.seen_write.lock().unwrap();
    let now = Utc::now();
    let due = match guard.get(device_id) {
        Some(prev) => now.signed_duration_since(*prev).num_seconds() >= SEEN_THROTTLE_SECS,
        None => true,
    };
    if due {
        guard.insert(device_id.to_string(), now);
    }
    due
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
    #[serde(default)]
    remote_triggered: bool,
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

#[derive(Deserialize, Default)]
struct CommandsQuery {
    #[serde(default)]
    after_id: Option<i64>,
    #[serde(default)]
    wait: Option<u64>,
    #[serde(default)]
    limit: Option<i64>,
    #[serde(default)]
    state: Option<String>,
    #[serde(default)]
    token: Option<String>,
}

#[derive(Deserialize)]
struct PostCommandBody {
    #[serde(rename = "type")]
    kind: String,
    #[serde(default)]
    package_name: Option<String>,
}

#[derive(Deserialize)]
struct AckBody {
    status: String,
    #[serde(default)]
    detail: Option<String>,
    #[serde(default)]
    evidence: Option<String>,
}

#[derive(Deserialize, Default)]
struct ConsoleQuery {
    #[serde(default)]
    token: Option<String>,
}

fn app_json(device_id: &str, r: &rusqlite::Row) -> rusqlite::Result<Value> {
    let mode: String = r.get(3)?;
    let status: String = r.get(8)?;
    let enabled: i64 = r.get(4)?;
    let remote: i64 = r.get(11).unwrap_or(0);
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
        "remote_triggered": remote != 0,
        "done": is_done(&mode, &status),
    }))
}

// ---------- 打卡记录 handlers ----------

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
                r.last_open_at, r.confirmed_at, COALESCE(r.remote_triggered,0)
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

/// 未终结且未过期的指令数（/devices、/summary 每设备字段）。
fn pending_count(conn: &Connection, device_id: &str) -> rusqlite::Result<i64> {
    conn.query_row(
        "SELECT COUNT(*) FROM commands
         WHERE device_id=?1 AND status IN ('pending','accepted') AND expires_at>?2",
        params![device_id, ts_now()],
        |r| r.get(0),
    )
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
            let pending = pending_count(&conn, &id)
                .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            out.push(json!({
                "device_id": id, "name": name, "created_at": created,
                "last_seen_at": seen, "done": done, "total": total,
                "pending_commands": pending,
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
/// first=最早 / last|confirmed=最新（与客户端 merge 语义一致，保证不降级）；
/// remote_triggered 取或（远程标记一旦置上不被普通记录清掉，SPEC §6.5）。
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
            let existing: Option<(i64, Option<String>, Option<String>, String, Option<String>, i64)> = tx
                .query_row(
                    "SELECT open_count,first_open_at,last_open_at,status,confirmed_at,
                            COALESCE(remote_triggered,0)
                     FROM daily_records WHERE device_id=?1 AND date=?2 AND package_name=?3",
                    params![device_id, body.date, rec.package_name],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?, r.get(5)?)),
                )
                .optional()
                .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            let (oc, first, last, status, confirmed, remote) = match existing {
                None => (
                    rec.open_count,
                    rec.first_open_at.clone(),
                    rec.last_open_at.clone(),
                    rec.status.clone(),
                    rec.confirmed_at.clone(),
                    rec.remote_triggered as i64,
                ),
                Some((eoc, efirst, elast, estatus, econf, eremote)) => {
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
                        if eremote != 0 || rec.remote_triggered { 1 } else { 0 },
                    )
                }
            };
            tx.execute(
                "INSERT INTO daily_records(device_id,date,package_name,open_count,
                    first_open_at,last_open_at,status,confirmed_at,remote_triggered)
                 VALUES(?1,?2,?3,?4,?5,?6,?7,?8,?9)
                 ON CONFLICT(device_id,date,package_name) DO UPDATE SET
                    open_count=excluded.open_count, first_open_at=excluded.first_open_at,
                    last_open_at=excluded.last_open_at, status=excluded.status,
                    confirmed_at=excluded.confirmed_at, remote_triggered=excluded.remote_triggered",
                params![
                    device_id, body.date, rec.package_name, oc, first, last, status, confirmed, remote
                ],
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
            let pending = pending_count(&conn, &id)
                .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
            out.push(json!({
                "device_id": id, "name": name, "last_seen_at": seen,
                "done": done, "total": total, "pending_commands": pending,
                "apps": apps,
            }));
        }
        Ok(Json(json!({"date": date, "devices": out})))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

// ---------- 远程指令（SPEC §6.5） ----------

const CMD_COLS: &str = "id,device_id,type,package_name,status,attempt,detail,evidence,\
                        created_at,updated_at,expires_at,delivered_at,acked_at";

fn command_json(r: &rusqlite::Row) -> rusqlite::Result<Value> {
    Ok(json!({
        "id": r.get::<_, i64>(0)?,
        "device_id": r.get::<_, String>(1)?,
        "type": r.get::<_, String>(2)?,
        "package_name": r.get::<_, Option<String>>(3)?,
        "status": r.get::<_, String>(4)?,
        "attempt": r.get::<_, i64>(5)?,
        "detail": r.get::<_, Option<String>>(6)?,
        "evidence": r.get::<_, Option<String>>(7)?,
        "created_at": r.get::<_, String>(8)?,
        "updated_at": r.get::<_, String>(9)?,
        "expires_at": r.get::<_, String>(10)?,
        "delivered_at": r.get::<_, Option<String>>(11)?,
        "acked_at": r.get::<_, Option<String>>(12)?,
    }))
}

/// CONSOLE_TOKEN 校验：空 token = 内网开放；缺 token → 401，错 token → 403。
fn require_admin(
    state: &AppState,
    headers: &HeaderMap,
    query_token: Option<&str>,
) -> Option<(StatusCode, Json<Value>)> {
    if state.console_token.is_empty() {
        return None;
    }
    let provided = headers
        .get("x-admin-token")
        .and_then(|v| v.to_str().ok())
        .or(query_token);
    match provided {
        Some(t) if t == state.console_token => None,
        Some(_) => Some(err(StatusCode::FORBIDDEN, "invalid admin token")),
        None => Some(err(StatusCode::UNAUTHORIZED, "admin token required")),
    }
}

fn device_notify(state: &AppState, device_id: &str) -> Arc<Notify> {
    let mut guard = state.notify.lock().unwrap();
    guard
        .entry(device_id.to_string())
        .or_insert_with(|| Arc::new(Notify::new()))
        .clone()
}

fn clamp_limit(v: Option<i64>, default: i64, max: i64) -> i64 {
    v.unwrap_or(default).clamp(1, max)
}

fn device_exists(conn: &Connection, device_id: &str) -> rusqlite::Result<bool> {
    conn.query_row(
        "SELECT 1 FROM devices WHERE device_id=?1",
        params![device_id],
        |_| Ok(()),
    )
    .optional()
    .map(|v| v.is_some())
}

/// 拉取一次可投递指令：先把过期的置 expired（不再投递），再取新指令
/// （id > after_id）与到重投时间的指令（>retry_secs 无终态 ack，attempt+1）。
fn deliver_commands(
    conn: &mut Connection,
    device_id: &str,
    after_id: i64,
    limit: i64,
    retry_secs: i64,
) -> rusqlite::Result<Vec<Value>> {
    let now = ts_now();
    let tx = conn.transaction()?;
    tx.execute(
        "UPDATE commands SET status='expired', detail=COALESCE(detail,'ttl_expired'), updated_at=?1
         WHERE device_id=?2 AND status IN ('pending','accepted') AND expires_at<=?1",
        params![now, device_id],
    )?;
    let mut stmt = tx.prepare(&format!(
        "SELECT {CMD_COLS} FROM commands
         WHERE device_id=?1 AND status IN ('pending','accepted') AND expires_at>?2
           AND (id > ?3 OR (delivered_at IS NOT NULL AND delivered_at <= ?4))
         ORDER BY id LIMIT ?5"
    ))?;
    let mut out: Vec<Value> = stmt
        .query_map(
            params![device_id, now, after_id, ts_ago(retry_secs), limit],
            |r| command_json(r),
        )?
        .collect::<rusqlite::Result<_>>()?;
    drop(stmt);
    for cmd in out.iter_mut() {
        let redeliver = !cmd["delivered_at"].is_null();
        let attempt = cmd["attempt"].as_i64().unwrap_or(1) + i64::from(redeliver);
        cmd["attempt"] = json!(attempt);
        cmd["delivered_at"] = json!(now);
        tx.execute(
            "UPDATE commands SET attempt=?1, delivered_at=?2, updated_at=?2 WHERE id=?3",
            params![attempt, now, cmd["id"].as_i64().unwrap_or_default()],
        )?;
    }
    tx.commit()?;
    Ok(out)
}

fn query_commands(
    conn: &Connection,
    device_id: &str,
    state: Option<&str>,
    limit: i64,
) -> rusqlite::Result<Vec<Value>> {
    let mut stmt = conn.prepare(&format!(
        "SELECT {CMD_COLS} FROM commands
         WHERE device_id=?1 AND (?2 IS NULL OR status=?2)
         ORDER BY id DESC LIMIT ?3"
    ))?;
    let rows = stmt.query_map(params![device_id, state, limit], |r| command_json(r))?;
    rows.collect()
}

async fn poll_once(
    state: &AppState,
    device_id: &str,
    after_id: i64,
    limit: i64,
) -> Result<Vec<Value>, (StatusCode, Json<Value>)> {
    let db = state.db.clone();
    let device_id = device_id.to_string();
    let retry = state.cmd_retry_secs;
    tokio::task::spawn_blocking(move || {
        let mut conn = db.lock().unwrap();
        deliver_commands(&mut conn, &device_id, after_id, limit, retry)
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

fn poll_response(commands: Vec<Value>) -> Json<Value> {
    Json(json!({"commands": commands, "server_time": now_iso()}))
}

/// 被控端长轮询：服务端挂起至有新指令或 wait 秒超时。
/// 用 tokio::time::timeout + Notify 挂起当前任务，不占线程、不 sleep 轮询。
async fn long_poll(
    state: &AppState,
    device_id: &str,
    after_id: i64,
    limit: i64,
    wait_secs: u64,
) -> ApiResult {
    let deadline = Instant::now() + StdDuration::from_secs(wait_secs.min(POLL_MAX_WAIT_SECS));
    let notify = device_notify(state, device_id);
    loop {
        let cmds = poll_once(state, device_id, after_id, limit).await?;
        if !cmds.is_empty() {
            return Ok(poll_response(cmds));
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Ok(poll_response(Vec::new()));
        }
        // 先注册再复查，关闭"查库 → 注册等待"之间的竞态窗口；
        // notify_one 的 permit 也覆盖注册更晚的情况。
        let notified = notify.notified();
        tokio::pin!(notified);
        let cmds = poll_once(state, device_id, after_id, limit).await?;
        if !cmds.is_empty() {
            return Ok(poll_response(cmds));
        }
        if tokio::time::timeout(remaining, &mut notified).await.is_err() {
            // 超时后最后再取一次，覆盖"正好卡在超时瞬间投递"的情况。
            let cmds = poll_once(state, device_id, after_id, limit).await?;
            return Ok(poll_response(cmds));
        }
    }
}

/// 主控端下发指令：201 + 指令对象（SPEC §6.5）。
async fn post_command(
    State(s): State<AppState>,
    Path(device_id): Path<String>,
    headers: HeaderMap,
    Query(q): Query<CommandsQuery>,
    Json(body): Json<PostCommandBody>,
) -> Response {
    if let Some(e) = require_admin(&s, &headers, q.token.as_deref()) {
        return e.into_response();
    }
    let kind = body.kind.trim().to_string();
    let package_name = body
        .package_name
        .map(|p| p.trim().to_string())
        .filter(|p| !p.is_empty());
    if kind != "launch" && kind != "home" {
        return err(StatusCode::BAD_REQUEST, "type must be launch or home").into_response();
    }
    if kind == "launch" && package_name.is_none() {
        return err(StatusCode::BAD_REQUEST, "launch requires package_name").into_response();
    }
    let db = s.db.clone();
    let created = ts_now();
    let expires = ts_plus(s.cmd_ttl_secs);
    let dev = device_id.clone();
    let result = tokio::task::spawn_blocking(move || {
        let mut conn = db.lock().unwrap();
        let exists = device_exists(&conn, &dev).map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        if !exists {
            return Err(err(StatusCode::NOT_FOUND, "device not registered"));
        }
        let tx = conn
            .transaction()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        tx.execute(
            "INSERT INTO commands(device_id,type,package_name,status,attempt,
                created_at,updated_at,expires_at)
             VALUES(?1,?2,?3,'pending',1,?4,?4,?5)",
            params![dev, kind, package_name, created, expires],
        )
        .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let id = tx.last_insert_rowid();
        tx.commit()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let mut stmt = conn
            .prepare(&format!("SELECT {CMD_COLS} FROM commands WHERE id=?1"))
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let cmd = stmt
            .query_row(params![id], |r| command_json(r))
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(cmd)
    })
    .await;
    match result {
        Ok(Ok(cmd)) => {
            // 唤醒该设备上挂起的长轮询：notify_waiters 叫醒已注册的，
            // notify_one 留一个 permit，覆盖此刻正在查库的等待者。
            let notify = device_notify(&s, &device_id);
            notify.notify_waiters();
            notify.notify_one();
            (StatusCode::CREATED, Json(cmd)).into_response()
        }
        Ok(Err(e)) => e.into_response(),
        Err(e) => err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()).into_response(),
    }
}

/// GET /devices/{id}/commands：
/// - 带 wait（无 state）= 被控端长轮询；- 带 state = 主控端查历史/进度。
async fn get_commands(
    State(s): State<AppState>,
    Path(device_id): Path<String>,
    Query(q): Query<CommandsQuery>,
) -> ApiResult {
    if let Some(state) = q.state.as_deref() {
        if !state.is_empty() {
            if !CMD_STATES.contains(&state) {
                return Err(err(
                    StatusCode::BAD_REQUEST,
                    format!("state must be one of {}", CMD_STATES.join("|")),
                ));
            }
            let limit = clamp_limit(q.limit, 50, 200);
            let db = s.db.clone();
            let dev = device_id.clone();
            let state = state.to_string();
            return tokio::task::spawn_blocking(move || {
                let conn = db.lock().unwrap();
                let cmds = query_commands(&conn, &dev, Some(&state), limit)
                    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
                Ok(poll_response(cmds))
            })
            .await
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        }
    }
    let limit = clamp_limit(q.limit, 20, 200);
    let after_id = q.after_id.unwrap_or(0).max(0);
    if let Some(wait) = q.wait.filter(|w| *w > 0) {
        return long_poll(&s, &device_id, after_id, limit, wait).await;
    }
    let db = s.db.clone();
    tokio::task::spawn_blocking(move || {
        let conn = db.lock().unwrap();
        let cmds = query_commands(&conn, &device_id, None, limit)
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(poll_response(cmds))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

/// POST /devices/{id}/commands/{cmd_id}/ack：
/// pending → accepted → done|failed|skipped（SPEC §6.5）；
/// 重复 ack 幂等：终态不变，attempt+1；TTL 已过且无终态 → 置 expired。
async fn post_ack(
    State(s): State<AppState>,
    Path((device_id, cmd_id)): Path<(String, i64)>,
    Json(body): Json<AckBody>,
) -> ApiResult {
    let target = body.status.trim().to_string();
    if !["accepted", "done", "failed", "skipped"].contains(&target.as_str()) {
        return Err(err(
            StatusCode::BAD_REQUEST,
            "status must be accepted|done|failed|skipped",
        ));
    }
    let db = s.db.clone();
    let now = ts_now();
    tokio::task::spawn_blocking(move || {
        let mut conn = db.lock().unwrap();
        let tx = conn
            .transaction()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let mut stmt = tx
            .prepare(&format!(
                "SELECT {CMD_COLS} FROM commands WHERE id=?1 AND device_id=?2"
            ))
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        let row: Option<Value> = stmt
            .query_row(params![cmd_id, device_id], |r| command_json(r))
            .optional()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        drop(stmt);
        let mut cmd = match row {
            Some(c) => c,
            None => return Err(err(StatusCode::NOT_FOUND, "command not found")),
        };
        let current: String = cmd["status"].as_str().unwrap_or("pending").to_string();
        let expires: String = cmd["expires_at"].as_str().unwrap_or_default().to_string();

        let (status, note, changed) = if is_terminal_cmd(&current) {
            (current.clone(), Some("already_terminal"), false)
        } else if !expires.is_empty() && expires <= now {
            // TTL 已过且此前没有终态 ack：不接受迟到的终态，置 expired。
            ("expired".into(), Some("ttl_expired"), false)
        } else if current == target {
            (current.clone(), Some("duplicate_ack"), false)
        } else {
            (target, None, true)
        };
        let attempt = cmd["attempt"].as_i64().unwrap_or(1) + i64::from(!changed);
        cmd["status"] = json!(status);
        cmd["attempt"] = json!(attempt);
        cmd["updated_at"] = json!(now);
        cmd["acked_at"] = json!(now);
        if let Some(d) = body.detail.as_deref() {
            cmd["detail"] = json!(d);
        } else if note == Some("ttl_expired") {
            cmd["detail"] = json!("ttl_expired");
        }
        if let Some(e) = body.evidence.as_deref() {
            cmd["evidence"] = json!(e);
        }
        tx.execute(
            "UPDATE commands SET status=?1, attempt=?2, detail=?3, evidence=?4,
                updated_at=?5, acked_at=?5 WHERE id=?6",
            params![
                cmd["status"].as_str().unwrap_or_default(),
                attempt,
                cmd["detail"].as_str(),
                cmd["evidence"].as_str(),
                now,
                cmd_id
            ],
        )
        .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        tx.commit()
            .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
        Ok(Json(json!({
            "ok": true, "changed": changed, "duplicate": !changed,
            "note": note, "command": cmd,
        })))
    })
    .await
    .map_err(|e| err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?
}

/// GET /console：内嵌静态 HTML（无外部资源）。CONSOLE_TOKEN 非空时需校验。
async fn get_console(
    State(s): State<AppState>,
    headers: HeaderMap,
    Query(q): Query<ConsoleQuery>,
) -> Response {
    if let Some(e) = require_admin(&s, &headers, q.token.as_deref()) {
        return e.into_response();
    }
    let literal = if s.console_token.is_empty() {
        String::from("\"\"")
    } else {
        // 转义成合法 JS 字符串字面量（顺带防止 </script> 之类截断脚本块）。
        let escaped = s
            .console_token
            .replace('\\', "\\\\")
            .replace('"', "\\\"")
            .replace('<', "\\u003c")
            .replace('\n', "\\n")
            .replace('\r', "\\r");
        format!("\"{escaped}\"")
    };
    let html = console::CONSOLE_HTML.replace("__CONSOLE_TOKEN__", &literal);
    ([(CONTENT_TYPE, "text/html; charset=utf-8")], html).into_response()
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
        notify: Arc::new(Mutex::new(HashMap::new())),
        seen_write: Arc::new(Mutex::new(HashMap::new())),
        cmd_ttl_secs: std::env::var("COMMAND_TTL_SECS")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(300),
        cmd_retry_secs: std::env::var("COMMAND_RETRY_SECS")
            .ok()
            .and_then(|v| v.parse().ok())
            .unwrap_or(90),
        console_token: std::env::var("CONSOLE_TOKEN").unwrap_or_default(),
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
        .route(
            "/devices/{device_id}/commands",
            post(post_command).get(get_commands),
        )
        .route(
            "/devices/{device_id}/commands/{cmd_id}/ack",
            post(post_ack),
        )
        .route("/summary", get(get_summary))
        .layer(middleware::from_fn_with_state(
            state.clone(),
            touch_last_seen,
        ))
        .with_state(state.clone());

    // 宽松 CORS（内网工具，无鉴权）。
    let cors = CorsLayer::new()
        .allow_origin(Any)
        .allow_methods(Any)
        .allow_headers(Any);

    let port = std::env::var("PORT").unwrap_or_else(|_| "8080".into());
    let addr = format!("0.0.0.0:{port}");
    println!(
        "listening on {addr}, db={db_path}, cmd_ttl={}s, cmd_retry={}s, console_token={}",
        state.cmd_ttl_secs,
        state.cmd_retry_secs,
        if state.console_token.is_empty() {
            "off"
        } else {
            "on"
        }
    );

    let app = Router::new()
        .route("/console", get(get_console))
        .route("/api/v1/console", get(get_console))
        .nest("/api/v1", api)
        .layer(cors)
        .with_state(state);
    let listener = tokio::net::TcpListener::bind(&addr).await.expect("bind");
    axum::serve(listener, app).await.expect("serve");
}