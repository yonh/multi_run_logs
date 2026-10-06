# multi_run_logs — 打卡追踪系统 SPEC

## 1. 产品概述

安卓"打卡监督"系统。每台手机安装本 App，用户选定一组需要每天打开的目标 App
（如健身、学习、签到类 App）。本 App 监测这些目标 App 今天是否被打开过、
打开几次，并上报到服务端。另有一个"总览"页面可查看所有已注册设备上
各目标 App 的打卡状态。

### 打卡模式（每个目标 App 二选一）

- `auto`   — 只要检测到目标 App 被打开（进入前台），即视为当日已完成打卡。
- `manual` — 检测到打开后状态为"待确认"，用户必须回到本 App 手工点击
             "确认打卡"才算完成。

## 2. 系统组成

```
multi_run_logs/
├── lib/            # Flutter App（Android 为主）
├── android/
├── test/
├── server/         # Rust 服务端 + Dockerfile + docker-compose.yml
└── docs/SPEC.md    # 本文件（唯一权威接口契约）
```

- 服务端与 App 通过 HTTP JSON REST API 通信。
- 简单实现：客户端持有权威状态，定时/按需把当日记录同步到服务端；
  服务端只做聚合存储与查询（冲突策略：后写覆盖，见 §5）。

## 3. 数据模型

### Device（设备）
| 字段 | 类型 | 说明 |
|---|---|---|
| device_id | string(uuid) | 客户端首次启动生成，持久化在本地 |
| name | string | 用户可改，如 "小明的手机" |
| created_at | ISO8601 | |
| last_seen_at | ISO8601 | 服务端每次收到请求即更新 |

### TrackedApp（每台设备自己的监控清单）
| 字段 | 类型 | 说明 |
|---|---|---|
| package_name | string | Android 包名，主键 |
| label | string | 展示名 |
| mode | "auto" \| "manual" | 打卡模式 |
| enabled | bool | 停用即不监控、不参与当日检查 |
| sort_order | int | 列表排序 |

### DailyRecord（每日记录，主键 = device_id + date + package_name）
| 字段 | 类型 | 说明 |
|---|---|---|
| date | string "YYYY-MM-DD" | 设备本地日期 |
| package_name | string | |
| open_count | int | 当日检测到进入前台的次数 |
| first_open_at | ISO8601 \| null | |
| last_open_at | ISO8601 \| null | |
| status | "none" \| "opened" \| "confirmed" | none=未打开; opened=已打开(auto=已完成, manual=待确认); confirmed=手工确认完成 |
| confirmed_at | ISO8601 \| null | manual 模式下用户点确认的时间 |

**当日完成判定**：`auto` → status ∈ {opened, confirmed}；
`manual` → status = confirmed。

## 4. HTTP API（服务端实现，前缀 /api/v1）

客户端在 header 带 `X-Device-Id: <uuid>`。无鉴权（内网工具）。

| 方法 | 路径 | 说明 |
|---|---|---|
| PUT | `/api/v1/devices/{device_id}` | upsert 设备。body: `{name}`。返回设备对象 |
| GET | `/api/v1/devices` | 所有设备列表（含 last_seen_at、今日完成率 done/total） |
| PUT | `/api/v1/devices/{device_id}/apps` | 整体替换监控清单。body: `{apps: [{package_name,label,mode,enabled,sort_order}]}` |
| GET | `/api/v1/devices/{device_id}/apps` | 读回监控清单 |
| POST | `/api/v1/devices/{device_id}/sync` | 上传当日（或指定日期）记录。body: `{date, records: [DailyRecord]}`。冲突处理：以 (device_id,date,package_name) 为键 upsert；open_count 取较大值；status 取更"完成"的值（confirmed > opened > none）；时间戳取客户端值 |
| GET | `/api/v1/devices/{device_id}/status?date=YYYY-MM-DD` | 该设备当日每个监控 App 的 DailyRecord + mode + 完成判定 |
| GET | `/api/v1/summary?date=YYYY-MM-DD` | 总览：所有设备 → 各自 enabled 监控 App 的状态（master 视图） |
| GET | `/api/v1/health` | `{"ok":true}` |

所有响应 JSON。错误：`{"error":"..."}` + 合理 HTTP 状态码。

## 5. Flutter App 需求

### 技术要点
- 目标 Android（API 26+）；desktop/iOS 不需要可用。
- **打开检测**：用 Android `UsageStatsManager.queryEvents` 轮询当日
  `MOVE_TO_FOREGROUND` / `ACTIVITY_RESUMED` 事件，筛选监控包名。
  需要"使用情况访问"特殊权限（`PACKAGE_USAGE_STATS`）：
  App 启动时检测授权状态，未授权则引导用户跳转
  `android.settings.USAGE_ACCESS_SETTINGS`。
  轮询时机：App 进入前台时 + 前台运行时每 30s + 每次"打开目标App"后延迟复查。
  （可选 stretch：WorkManager 每 15min 后台轮询。）
- **已安装 App 列表**：用于"添加监控"页选择目标。
- **拉起目标 App**：`launcherActivity` intent。
- **本地存储**：监控清单 + 每日记录持久化（sqflite 或等价物）。
- **服务端同步**：App resume / 记录变化 / 手动下拉刷新时调用 sync 接口。
- **设备身份**：首次启动生成 uuid 存 SharedPreferences；设置页可改设备名、
  服务端地址（默认 `http://10.0.2.2:8080`，模拟器可达宿主机）。

### 页面
1. **今日打卡**（首页）：监控 App 列表，每项显示图标/名称/打开次数/状态
   （未完成·灰，已打开·黄，已完成·绿），按钮："打开"（拉起目标 App）、
   manual 模式显示"确认打卡"。顶部显示今日完成度 x/y。
2. **监控管理**：列出已安装 App（搜索过滤），勾选添加；每项可切换
   auto/manual 模式、停用、删除。
3. **总览**（master）：从服务端拉 `/summary`，按设备分组展示各设备打卡情况。
4. **设置**：设备名、服务端地址、使用情况访问权限状态与跳转授权、手动同步按钮。

### 边界情况
- 无权限/无网时 App 仍本地可用，恢复后补传。
- manual 确认后不应被后续 sync 降级（见 §4 sync 冲突规则）。
- 跨天：日期变化后记录归零（以设备本地日期为准）。

## 6. 服务端需求

- Rust（推荐 axum + rusqlite/SQLite，可自行选型，需满足 §4 API）。
- 数据持久化到容器内 `/data/app.db`（volume 挂载）。
- `server/Dockerfile`：多阶段构建（rust 镜像 build → slim runtime）。
- `server/docker-compose.yml`：build + `8080:8080` 端口映射 + `./data:/data`。
- `server/test_api.sh`：curl 驱动的端到端 API 测试脚本，覆盖 §4 全部接口
  与 §5 冲突规则（manual confirmed 不被 opened 覆盖等）。
- `server/README.md`：构建/运行/测试命令。

## 6.5 远程指令（v2，本分支新增）

主控端（另一台手机的总览页 / Mac 浏览器 `/console`）向指定设备下发指令；被控端
通过常驻前台服务长轮询拉取并执行。

### 指令端点（同样挂 /api/v1）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/devices/{id}/commands` | 下发指令。body: `{type:"launch"\|"home", package_name?}`。201 → `{id, type, status:"pending", created_at, expires_at, attempt:1}` |
| GET | `/devices/{id}/commands?after_id=&wait=25&limit=20` | **被控端长轮询**：服务端挂起至有新指令或 wait 秒超时。返回 `{commands:[...], server_time}` |
| GET | `/devices/{id}/commands?state=&limit=` | 主控端查历史/进度 |
| POST | `/devices/{id}/commands/{cmd_id}/ack` | body: `{status:"accepted"\|"done"\|"failed"\|"skipped", detail?, evidence?}`。幂等：重复 ack 不改终态，attempt+1 |

### 语义规则

- 状态机：`pending → accepted → done | failed | skipped | expired`。
- TTL：`expires_at = created_at + 5min`；过期置 `expired`，不再投递。
- 重投：`accepted`/`pending` 且 90s 无终态 ack → 下次拉取时重发，`attempt+1`。客户端按 `command_id` 持久去重。
- 指令类型：`launch`（拉起 package_name）、`home`（拉起本 App 回打卡页）。
- 锁屏门禁：被控端执行前 `KeyguardManager.isDeviceLocked()` 为 true → 直接 ack `skipped` + `detail:"device_locked"`，不执行。
- 远程标记：`launch` 成功（检测到目标 ACTIVITY_RESUMED）写入当日记录时标记
  `remote_triggered=true`，随 sync 上行；总览/状态接口透出该字段。
- 长轮询端点的 last_seen 更新要做节流（每设备 ≤1 次/60s），避免 5s 一写 SQLite。
- 鉴权：环境变量 `CONSOLE_TOKEN` 非空时，`POST /commands` 与 `GET /console`
  要求 `X-Admin-Token` header 或 `?token=` 匹配；为空保持内网开放（文档注明风险）。

### 服务端扩展字段

- `GET /devices` 与 `/summary` 每设备增加 `pending_commands`（int）。
- `status`/`summary` 的每条记录增加 `remote_triggered`（bool，默认 false）。
- `GET /console`：Rust 内嵌静态 HTML（无外部依赖/CDN），列出设备+监控 App，
  每项有"远程打开"按钮并轮询显示指令状态。
- `test_api.sh` 扩展覆盖：下发→长轮询拉到→ack 状态机流转→幂等→TTL 过期→
  token 校验（设 CONSOLE_TOKEN 时 401/403）。

### Flutter/原生端

- `android/.../RemoteService.kt`：`FOREGROUND_SERVICE_SPECIAL_USE` 前台服务，
  循环长轮询 → 执行（`pm.getLaunchIntentForPackage` + `FLAG_ACTIVITY_NEW_TASK`）
  → `UsageStats` 复查（1s/6s/16s）→ 直接 ack。闭环在 Kotlin 侧，不经 Dart。
- Manifest 增加：`SYSTEM_ALERT_WINDOW`、`POST_NOTIFICATIONS`、
  `FOREGROUND_SERVICE`、`FOREGROUND_SERVICE_SPECIAL_USE`、`RECEIVE_BOOT_COMPLETED`；
  service 声明 `foregroundServiceType="specialUse"`。
- 权限：检测 SAW 授予状态 + 跳 `Settings.ACTION_MANAGE_OVERLAY_PERMISSION`；
  Android 13+ 请求 POST_NOTIFICATIONS。SAW 未授也能执行（前台时 BAL 不拦），
  只是后台拉起不可靠——设置页显示能力状态。
- Dart：`api.dart` 加 commands 客户端；总览页每设备每 App 加"远程打开"按钮 +
  指令状态回显（pending/done/failed/skipped/expired）；设置页加"远控能力"体检
  （SAW/通知/前台服务三项）。`DailyRecord` 加 `remoteTriggered` 字段，今日打卡页
  对已确认/已完成的远程记录显示"远程"小标记。
- BootReceiver：开机自启 RemoteService（被控端常驻）。

## 7. 验收标准（DoD）

- [ ] `docker compose -f server/docker-compose.yml up --build` 可启动，health 通过。
- [ ] `server/test_api.sh` 全绿（覆盖全部接口与冲突合并）。
- [ ] `flutter analyze` 无 error；`flutter test` 通过。
- [ ] `flutter build apk --debug` 成功。
- [ ] 模拟器上：安装 → 授予使用情况访问权限 → 添加监控 App → 点"打开"
      拉起目标 App → 回本 App 看到 open_count≥1、auto 模式变绿、manual
      模式可确认 → 总览页能看到本设备数据。
