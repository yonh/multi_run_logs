# multi_run_logs 服务端

Rust (axum + rusqlite/SQLite) 实现的打卡聚合服务 + 远程指令下发 + 实时远控帧中继
（契约见 `docs/SPEC.md` §4、§6.5、§6.6）。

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
# 端到端 API 测试（覆盖 §4 全部接口、冲突合并规则、§6.5 远程指令、§6.6 实时远控）
BASE=http://localhost:8080 server/test_api.sh
```

脚本会自行在 `server/.tmp/` 下起一个临时实例（短 TTL + 短帧新鲜期 + `CONSOLE_TOKEN`）
来验证过期、重投、帧过期与 token 校验；其余用例打的是 `BASE` 上已在跑的服务。临时文件与
测试库都落在 `server/.tmp/`（不写 `/tmp`）。

## 说明

- 宽松 CORS（tower-http `CorsLayer::permissive` 等价配置），默认无鉴权（内网工具）。
- 所有请求（除约定外）可带 `X-Device-Id` header；中间件据此刷新
  `devices.last_seen_at`。**高频轮询/推流路径（`/commands` 长轮询、`/frames` 推帧、
  `/frames/stream`、`/frame` 轮询）按设备节流，每 60s 才写一次**，避免前台服务
  5s 一轮询、3fps 一推帧把 SQLite 写爆。
- `POST /devices/{id}/sync` 合并规则：open_count 取较大、status 取更"完成"
  （confirmed>opened>none，manual 已确认不被 opened 降级）、时间戳合并取
  first=最早 / last、confirmed=最新、`remote_triggered` 取或。
- `GET /devices` 与 `GET /summary` 返回各设备 done/total（仅 enabled 应用计入）
  与 `pending_commands`（未终结且未过期的指令数）。
- 截屏帧与设备 meta 只在内存里中继（进程重启即失效），**不写 SQLite**。
- 环境变量：`PORT`（默认 8080）、`DB_PATH`（默认 /data/app.db）、
  `CONSOLE_TOKEN`、`COMMAND_TTL_SECS`（默认 300）、`COMMAND_RETRY_SECS`（默认 90）、
  `FRAME_STALE_SECS`（默认 10）。后三个只用于测试时缩短时间窗，正常部署不用设置。

## 远程指令（SPEC §6.5）

### 端点

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/devices/{id}/commands` | 下发指令。body `{type, package_name?, args?}` → 201 指令对象（type 白名单见 §6.6） |
| GET | `/api/v1/devices/{id}/commands?after_id=&wait=&limit=` | 被控端长轮询：服务端挂起至有新指令或 wait 秒超时 |
| GET | `/api/v1/devices/{id}/commands?state=&limit=` | 主控端查历史/进度（不带 state = 全量倒序） |
| POST | `/api/v1/devices/{id}/commands/{cmd_id}/ack` | body `{status:"accepted"\|"done"\|"failed"\|"skipped", detail?, evidence?}` |
| GET | `/console` | 内嵌静态 HTML 控制台（列表 + "远程打开" + "实时控制" + 轮询指令状态） |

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

## 实时远控（SPEC §6.6）

在 §6.5 的指令通道上加手势/按键/投屏指令，并提供截屏帧与 meta 的**内存中继**。

### 指令类型（白名单，非法 = 400）

`launch | home | tap | swipe | key | view_start | view_stop`

| type | 参数 | 说明 |
|---|---|---|
| `launch` | `package_name`（必填） | 拉起目标 App（§6.5 语义不变） |
| `home` | 无 | 回到本 App 打卡页 |
| `tap` | `x`, `y`（必填，须为数值） | 无障碍 `dispatchGesture` 点击 |
| `swipe` | `x1`,`y1`,`x2`,`y2`,`duration_ms`（必填，须为数值） | 滑动手势 |
| `key` | `key`（必填，`back\|home\|recents`） | `performGlobalAction` |
| `view_start` / `view_stop` | 无 | 开始/停止截屏推流（被控端缺 MediaProjection 授权时回 `skipped need_consent`） |

- 参数**原样透传**：body 里除 `type`/`package_name` 外的字段存进 `commands.args`
  （新增列，老库自动补），长轮询与历史查询都回带 `args`，被控端直接执行。
- 兼容 Flutter 主控端 `commandRequestBody`：body 里 `args` 子对象与平铺字段都会被
  归一到同一份 `args`，所以 `cmd.args.x` 与 `cmd.x` 都取得到值。
- 状态机 / TTL / 重投 / ack 幂等完全复用 §6.5，无新增语义。

### 帧中继与 meta 端点（纯内存，不入库）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/v1/devices/{id}/frames?w=&h=` | body = JPEG 字节。存最新帧+时间戳到 `Mutex<HashMap>`，并唤醒该设备全部 stream 订阅者。→ 200 `{ok,bytes,seq,w,h,received_at}`；空 body = 400；单帧上限 8MB |
| GET | `/api/v1/devices/{id}/frame` | 最新帧 `image/jpeg`；无帧或 >`FRAME_STALE_SECS`(10s) 旧 → **204**。响应头附带 `X-Frame-Seq` 与被控端上报的 `X-Frame-W/H` |
| GET | `/api/v1/devices/{id}/frames/stream` | `multipart/x-mixed-replace; boundary=mrlframeboundary` MJPEG 流，浏览器 `<img>` 直接播；`?timeout=<秒>` 可让流主动收尾（测试用，默认常驻，上限 3600s） |
| POST | `/api/v1/devices/{id}/meta` | body `{screen_w,screen_h,accessibility,capture}` → 200 `{ok,meta}`；分辨率须为正整数、能力位须为布尔，否则 400 |
| GET | `/api/v1/devices/{id}/meta` | 回报 `{device_id,screen_w,screen_h,accessibility,capture,updated_at}`；未上报 → **404** |

实现要点：

- 每设备一个 `tokio::sync::watch<u64>` 承载"有新帧"信号 + 全局单调帧序号；
  每个 stream 订阅者独立挂起（`timeout_at` + `changed().await`，不 sleep 占线程），
  新帧到达即推**最新**一帧，慢订阅者只丢帧不排队。客户端断开 → body 被丢弃，
  订阅随之结束，中继不受影响。
- 只保留每设备最新一帧，内存占用与设备数线性相关；帧/ meta 均为进程内状态，
  重启后需被控端重推（`GET /frame` 会先给 204）。

### /view 实时控制页

- `/console` 每设备新增"实时控制"按钮 → 新开 `/view?id={device_id}`（带 token 时
  同时带上 `token`）。
- `/view`（别名 `/api/v1/view`）单文件内嵌 HTML，无 CDN/外部资源：
  - `<img src=/api/v1/devices/{id}/frames/stream>` 播 MJPEG（`<img>` 不能带自定义
    header，所以 token 走流 URL 的 `?token=`）；
  - 点击 → `tap`、拖拽 → `swipe`（位移 >6px 判定为滑动），坐标按
    `meta.screen_w/h ÷ <img> 显示尺寸` 换算；meta 缺失时用 `GET /frame` 响应头里的
    `X-Frame-W/H` 兜底，都没有则禁用点击并提示；
  - 工具条：返回 / 主页 / 最近任务（`key`）+ 开始投屏 / 停止投屏（`view_start`/`view_stop`）；
  - 轮询 `GET /meta` 显示分辨率、无障碍与投屏状态，轮询 `GET /commands?limit=1`
    显示最新指令的 ack 结果角标（含 detail 与 attempt）；
  - 页面内所有请求（GET/POST）都带 `X-Admin-Token`。
- `CONSOLE_TOKEN` 非空时 `/view`、`/frames`、`/frame`、`/frames/stream`、`/meta`
  同样要求 `X-Admin-Token` header 或 `?token=`（缺失 401、错误 403）；
  被控端推帧/长轮询/ack 若需要，可在 URL 上带 `?token=`。
