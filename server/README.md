# multi_run_logs 服务端

Rust (axum + rusqlite/SQLite) 实现的打卡聚合服务 + 远程指令下发（契约见 `docs/SPEC.md` §4、§6.5）。

## 运行

```bash
# Docker（推荐）
docker compose -f server/docker-compose.yml up --build
# 数据落在 server/data/app.db（volume ./data:/data → /data/app.db）

# 本地开发
cd server && DB_PATH=./data/app.db cargo run --release
```

## 测试

```bash
# 端到端 API 测试（覆盖 §4 全部接口、冲突合并规则、§6.5 远程指令）
BASE=http://localhost:8080 server/test_api.sh
```

脚本会自行在 `server/.tmp/` 下起一个临时实例（短 TTL + `CONSOLE_TOKEN`）来验证
过期、重投与 token 校验；其余用例打的是 `BASE` 上已在跑的服务。临时文件与测试库
都落在 `server/.tmp/`（不写 `/tmp`）。

## 说明

- 宽松 CORS（tower-http `CorsLayer::permissive` 等价配置），默认无鉴权（内网工具）。
- 所有请求（除约定外）可带 `X-Device-Id` header；中间件据此刷新
  `devices.last_seen_at`。**长轮询端点（路径以 `/commands` 结尾）按设备节流，
  每 60s 才写一次**，避免前台服务 5s 一轮询把 SQLite 写爆。
- `POST /devices/{id}/sync` 合并规则：open_count 取较大、status 取更"完成"
  （confirmed>opened>none，manual 已确认不被 opened 降级）、时间戳合并取
  first=最早 / last、confirmed=最新、`remote_triggered` 取或。
- `GET /devices` 与 `GET /summary` 返回各设备 done/total（仅 enabled 应用计入）
  与 `pending_commands`（未终结且未过期的指令数）。
- 环境变量：`PORT`（默认 8080）、`DB_PATH`（默认 /data/app.db）、
  `CONSOLE_TOKEN`、`COMMAND_TTL_SECS`（默认 300）、`COMMAND_RETRY_SECS`（默认 90）。
  后两个只用于测试时缩短时间窗，正常部署不用设置。

## 远程指令（SPEC §6.5）

### 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/devices/{id}/commands` | 下发指令。body `{type:"launch"\|"home", package_name?}` → 201 指令对象 |
| GET | `/api/v1/devices/{id}/commands?after_id=&wait=&limit=` | 被控端长轮询：服务端挂起至有新指令或 wait 秒超时 |
| GET | `/api/v1/devices/{id}/commands?state=&limit=` | 主控端查历史/进度（不带 state = 全量倒序） |
| POST | `/api/v1/devices/{id}/commands/{cmd_id}/ack` | body `{status:"accepted"\|"done"\|"failed"\|"skipped", detail?, evidence?}` |
| GET | `/console` | 内嵌静态 HTML 控制台（列表 + "远程打开" + 轮询指令状态） |

### 语义

- 状态机：`pending → accepted → done | failed | skipped | expired`。
- TTL：`expires_at = created_at + 5min`；过期的指令置 `expired`，不再投递。
- 重投：`pending`/`accepted` 且距上次投递 >90s 仍无终态 ack，下次拉取重发、
  `attempt+1`（重投不受 `after_id` 限制；客户端按 `command_id` 持久去重）。
- 幂等：重复 ack 不改终态，只 `attempt+1`，响应里
  `changed=false, duplicate=true`，`note` 取 `duplicate_ack` / `already_terminal`；
  TTL 已过时的迟到 ack 置 `expired` 并回 `note="ttl_expired"`。
- 长轮询用 `tokio::time::timeout` + 每设备 `tokio::sync::Notify` 挂起，不 sleep
  占线程；新指令入库即唤醒该设备的所有挂起请求。`wait` 上限 120s。
- `CONSOLE_TOKEN` 非空时 `POST /commands` 与 `GET /console` 需要
  `X-Admin-Token` header 或 `?token=` 匹配（缺失 401、错误 403）；为空保持内网开放
  ——**内网之外务必设置该变量**。被控端长轮询与 ack 不需要 token。
- `POST /sync` 接受记录里的 `remote_triggered`（默认 false，取或合并），并在
  `status` / `summary` 每条记录上透出。
