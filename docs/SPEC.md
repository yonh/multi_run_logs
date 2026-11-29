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

## 6.6 实时远控（v3，本分支新增）

在 §6.5 指令通道上扩展为实时控制：被控端截屏推流 + 无障碍手势注入；
Mac 端用同一 Flutter 代码库编译出桌面应用查看与操作。

### 指令类型扩展（沿用 commands 状态机/ack/TTL/重投）

`type` 扩展为：`launch|home|tap|swipe|key|view_start|view_stop`。

- `tap`：`{x,y}` —— 设备屏幕逻辑坐标点击（无障碍 dispatchGesture）
- `swipe`：`{x1,y1,x2,y2,duration_ms}` —— 滑动手势
- `key`：`{key:"back"|"home"|"recents"}` —— performGlobalAction
- `view_start`：开始截屏推流（需已有 MediaProjection token，否则 ack
  `skipped` + `detail:"need_consent"`，手机端弹通知引导用户在 App 内授权）
- `view_stop`：停止推流

服务端对 type 校验放宽为白名单集合；未知字段透传（args 进 JSONObject 原样存取）。

### 帧中继（服务端内存，不入库）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/devices/{id}/frames?w=&h=` | 被控端推 JPEG 帧（body=image/jpeg；w/h=设备逻辑分辨率）。内存保存最新帧+时间戳，唤醒该设备的 stream 订阅者。节流入库：不写 SQLite |
| GET | `/devices/{id}/frame` | 返回最新帧 image/jpeg；无帧或 >10s 旧 → 204 |
| GET | `/devices/{id}/frames/stream` | `multipart/x-mixed-replace` MJPEG 流（浏览器 <img> 可直接播） |
| POST | `/devices/{id}/meta` | body `{screen_w,screen_h,accessibility:bool,capture:bool}` 被控端状态上报，内存保存 |
| GET | `/devices/{id}/meta` | 返回上述 meta（主控端做坐标缩放与能力显示）；无 → 404 |

### /console 与 /view 页面（服务端内嵌 HTML）

- `/console` 每设备追加"实时控制"按钮 → `/view?id={device_id}`。
- `/view` 页：`<img src=/api/v1/devices/{id}/frames/stream>`；点击/拖拽换算远端坐标
  （meta.screen_w/h ÷ 显示尺寸）→ POST tap/swipe 指令；工具条：返回/主页/最近任务/
  开始投屏/停止投屏；显示指令 ack 结果与 meta 能力状态。
- CONSOLE_TOKEN 非空时 /view 与 /frames*、/meta 同样校验。

### Android 被控端

- `RemoteAccessibilityService`（accessibility service，`canPerformGestures` +
  `canRetrieveWindowContent`，res/xml 声明）：tap/swipe→dispatchGesture，
  key→performGlobalAction(BACK/HOME/RECENTS)。未启用时执行 ack
  `failed accessibility_off`。服务启用状态上报 meta。
- `CaptureService`：FGS `mediaProjection` 类型 + `FOREGROUND_SERVICE_MEDIA_PROJECTION`
  权限。持有 MediaProjection token（companion 静态，随进程存活）→ ImageReader
  （宽≤720px 等比）→ JPEG(质量~70) → POST frames（默认 ~3fps）。
- MediaProjection token 只能由 App 内 Activity `createScreenCaptureIntent` 用户点同意
  获得：设置页加"开启实时投屏"按钮走授权流；token 存活期间 view_start 即推流。
- RemoteService 分发新指令类型；进程重启后 token 失效 → view_start 回
  `skipped need_consent`。
- Manifest：accessibility service + BIND_ACCESSIBILITY_SERVICE permission、
  CaptureService + mediaProjection FGS 类型 + FOREGROUND_SERVICE_MEDIA_PROJECTION。

### macOS 主控端（同代码库 Flutter 桌面）

- `flutter config --enable-macos-desktop`；macos 工程 entitlements 加
  `com.apple.security.network.client`；Info.plist 加 ATS `NSAllowsArbitraryLoads`
  （内网 HTTP 工具）。
- `native_channel.dart` 所有 MethodChannel 调用包 `Platform.isAndroid` 或捕获
  MissingPluginException，桌面端不崩。
- 新增 RemoteViewerPage：设备选择 → ~4fps 轮 `GET /frame`（Image.memory gapless
  显示）→ 点击/拖拽手势按 meta 屏幕尺寸换算远端坐标 → POST tap/swipe/key；
  侧边栏显示设备 meta（分辨率/无障碍/投屏状态）与指令 ack。
- macOS 下主界面只显示"总览+远控"入口（今日打卡/监控管理是 Android 语义，桌面隐藏）。

## 6.7 快速远控原语（v4，本分支新增）

在 §6.6 基础上增加批量动作宏、无障碍 UI 树采集与安全刹车接口，服务于高帧率自动化代理与防误触保护。

### 新增指令类型

`CMD_TYPES` 扩展至 9 类：`launch|home|tap|swipe|key|view_start|view_stop|macro|ui_dump`。

- `macro`：单条指令顺序执行多步手势/等待（最多 25 步），降低多步操作往返延迟：
  - `steps`（必填，非空数组，1..25）：每步对象含 `type` ∈ `{tap, swipe, key, wait}` 及对应参数（`wait` 需非负数值 `ms`；`tap`/`swipe`/`key` 同单条指令校验），可选 `delay_ms`（动作后等待毫秒）。
  - 可选守护字段：`expect_package`（string，前后台包名不一致即中止并 ack `done` + `detail:"interrupted_package_changed:<pkg>"`）、`abort_on_window_change`（bool，窗口序号变化即中止并 ack `done` + `detail:"interrupted_window_changed"`）；`evidence` 返回 `{"completed_steps": N}`。
- `ui_dump`：无必填参数。被控端采集当前可见无障碍节点树（最多 150 节点），`POST /devices/{id}/ui` 上报后 ack `done`（无障碍未开启 ack `failed accessibility_off`）。

### 新增服务端端点（同样挂 /api/v1，受 `CONSOLE_TOKEN` 保护）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/devices/{id}/commands/cancel_pending` | 安全刹车：将该设备所有 `pending`/`accepted` 指令置 `skipped`（`detail="cancelled_by_guardrail"`），返回 `{"ok":true,"cancelled":N}` |
| POST | `/devices/{id}/ui` | 内存保存最新 UI 树 JSON（不落 SQLite，按 `META_TRACK_LIMIT` 淘汰最旧设备），附加 `device_id`/`seq`/`updated_at`，返回 `{"ok":true,"seq":N}` |
| GET | `/devices/{id}/ui` | 返回最新上报 UI 树 JSON；未上报 → 404 |

### meta 扩展字段

`POST/GET /devices/{id}/meta` 保持 `screen_w`/`screen_h`/`accessibility`/`capture` 严格校验不变，同时透传并保存 Android 新版上报的可选字段：`active_package`（string）、`window_seq`（int）、`capabilities`（string[]，如 `["macro","ui_dump"]`）。

### 快速代理与三层经验库（`tools/fast_agent`）

客户端侧自动化引擎（`tools/fast_agent/cli.py`）基于 §6.6/§6.7 远控原语运行快慢双脑闭环：
- **三层经验继承（`LayeredExperienceDB`）**：按 `pkg`（`<pkg>.experience.json`）→ `archetype_<genre>`（如 `archetype_farming.experience.json`）→ `shared_global`（`shared_global.experience.json`）逐级读取 Q-table、AIMD 延时与 256-bit `dhash_hex` + 中心去背景 `card_dhash_hex` 弹层反射；支持 `teach-popup --scope pkg|archetype|global`。
- **多游戏轮转调度（`playlist.py` / `cli.py playlist`）**：按 `docs/game-skills/game_registry.json`（28 款 App 映射，含 11 款 `farming` 原型）与 `docs/game-skills/playlist_state.json` 冷却记录轮转执行 `FarmingArchetypeRunner`（`courtyard_4x2` / 皮肤自适应 `dynamic_bubbles`），`launch` 遇后台限制时自动 `key home` 回桌面重试一次。

## 7. 验收标准（DoD）

- [ ] `docker compose -f server/docker-compose.yml up --build` 可启动，health 通过。
- [ ] `server/test_api.sh` 全绿（覆盖全部接口与冲突合并）。
- [ ] `flutter analyze` 无 error；`flutter test` 通过。
- [ ] `flutter build apk --debug` 成功。
- [ ] 模拟器上：安装 → 授予使用情况访问权限 → 添加监控 App → 点"打开"
      拉起目标 App → 回本 App 看到 open_count≥1、auto 模式变绿、manual
      模式可确认 → 总览页能看到本设备数据。
