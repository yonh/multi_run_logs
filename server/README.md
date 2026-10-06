# multi_run_logs 服务端

Rust (axum + rusqlite/SQLite) 实现的打卡聚合服务，契约见 `docs/SPEC.md` §4。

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
# 端到端 API 测试（覆盖 §4 全部接口与冲突合并规则）
BASE=http://localhost:8080 server/test_api.sh
```

## 说明

- 宽松 CORS（tower-http `CorsLayer::permissive` 等价配置），无鉴权（内网工具）。
- 所有请求（除约定外）可带 `X-Device-Id` header；中间件据此刷新
  `devices.last_seen_at`。
- `POST /devices/{id}/sync` 合并规则：open_count 取较大、status 取更"完成"
  （confirmed>opened>none，manual 已确认不被 opened 降级）、时间戳合并取
  first=最早 / last、confirmed=最新。
- `GET /devices` 与 `GET /summary` 返回各设备 done/total（仅 enabled 应用计入）。
- 环境变量：`PORT`（默认 8080）、`DB_PATH`（默认 /data/app.db）。
