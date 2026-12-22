# AGENTS.md — 远程操控手机玩游戏

本项目自带"电脑远程控制 Android 手机"能力（SPEC §6.5/§6.6/§6.7）。
Agent 可以通过服务端 API 直接在被控手机上玩游戏，并可通过 `tools/fast_agent/cli.py` 走「System-1 本地快速视觉 + 经验蒸馏」闭环加速。

## 环境就绪检查

1. Rust 服务端：`curl http://localhost:8080/api/v1/health` → `{"ok":true}`
2. 找被控设备：`GET /api/v1/devices`，选 `last_seen_at` 在分钟级内的 Android 设备
   （桌面主控端也会注册为设备，靠 meta 区分）
3. 能力检查：`GET /api/v1/devices/{id}/meta`
   - `capture:true` + `GET .../frame` 返回 JPEG → 看得见
   - `accessibility:true` → 摸得着；`false` 时 tap/swipe/key 全部回执 `accessibility_off`
   - `capabilities`（如 `["macro","ui_dump"]`）、`active_package`、`window_seq` → §6.7 扩展能力状态
4. 看不见/摸不着就叫用户开权限：无障碍（已下载服务里开 multi_run_logs）、
   投屏（App 设置页"开启实时投屏"同意一次即可，token 存活期间免再授权）。

## 指令 API（都在服务端，无需直连手机）

| 操作 | 请求 |
|---|---|
| 看画面 | `GET /api/v1/devices/{id}/frame` → JPEG（无帧或 >10s 旧 → 204） |
| 点击 | `POST .../commands` `{"type":"tap","args":{"x":X,"y":Y}}` |
| 滑动 | `{"type":"swipe","args":{"x1":X1,"y1":Y1,"x2":X2,"y2":Y2,"duration_ms":300}}` |
| 按键 | `{"type":"key","args":{"key":"back"\|"home"\|"recents"}}` |
| 拉起 App | `{"type":"launch","args":{},"package_name":"com.x.y"}` |
| 批量动作宏（§6.7） | `POST .../commands` `{"type":"macro","steps":[...],"expect_package":"...","abort_on_window_change":true}`（1..25 步，支持 `tap`/`swipe`/`key`/`wait`） |
| 采集 UI 树（§6.7） | `POST .../commands` `{"type":"ui_dump"}` → 完成后 `GET /api/v1/devices/{id}/ui` 取最近上报节点树（最多 150 节点；`POST .../ui` 由被控端上报） |
| 安全刹车（§6.7） | `POST /api/v1/devices/{id}/commands/cancel_pending` → 将设备所有 `pending`/`accepted` 指令置为 `skipped`（`detail="cancelled_by_guardrail"`） |
| 查回执 | `GET .../commands?limit=N` → status: pending/accepted/done/failed/skipped |

## 坐标系（重要）

- 指令坐标 = **设备逻辑像素**（`meta.screen_w/screen_h`，本机 1080×2259）
- frame JPEG 宽 720px（高 1506），读取图片在对话里显示约 504×1054
- 换算：**device = 图中坐标 × (1080 / 图中宽)**，即 JPEG 坐标 ×1.5、对话图坐标 ×2.14

## 快慢双脑加速闭环与三层经验继承（`tools/fast_agent/cli.py`）

在保留手工远程操作的同时，对于已有视觉技能或同品类换皮游戏（`docs/game-skills/game_registry.json` 覆盖全部 28 款 App，其中 11 款归类为 `farming` 原型），优先使用 `tools/fast_agent/cli.py` 执行经验驱动的快慢双脑闭环：

1. **System-1 本地快速感知与安全防护**：
   - `yysg_skill.py`（`courtyard_4x2` 固定田格）与 `archetypes.py` `FarmingArchetypeRunner`（支持 `courtyard_4x2` 及皮肤自适应 `dynamic_bubbles` 动态气泡扫描，配合 `classify_scene_adaptive` 容忍不同底色/草地/池塘换皮）在 `<25ms` 内完成场景分类与可点位识别。
   - `ForbiddenZoneGuard` 在发包前零延迟校验目标坐标（`make_yysg_guard()` 拦截庭院红线区；`make_yysg_modal_guard()` 仅在已验证非 `courtyard` 弹层/子页上放行安全 `X` 与左上 `<` 返回），触及禁止区直接抛 `ForbiddenZoneViolation` 拦截，零网络请求。
   - `DeviceController` 使用 HTTP keep-alive、`wait_for_settle` 动态稳定检测与序列中场切屏安全刹车（`cancel_pending`），支持在服务端/设备具备 `"macro"` 能力时以 `--macro` 批量下发。
2. **三层跨换皮经验继承架构（`LayeredExperienceDB`）**：
   - **Tier 0 — 全局共享（`docs/game-skills/shared_global.experience.json`）**：跨游戏通用广告 SDK / 提现 / 退出确认 / 签到等弹层反射（如 `天降红包`、`年末回馈`、`可玩广告退出确认`）。
   - **Tier 1 — 品类原型（`docs/game-skills/archetype_<genre>.experience.json`，如 `archetype_farming.experience.json`）**：同类经营换皮游戏共享的 Q-table（如 `plot::pest` 剪枝 `-1.5`）、AIMD 冷启动延迟与通用抽屉反射（如 `种植药材` `一键种植`、`动物药材` `一键养殖`、`药房`）。
   - **Tier 2 — 单款游戏覆盖（`docs/game-skills/<pkg>.experience.json`）**：记录该款游戏的专属 Q 值、实机 AIMD `delay_ms` 与特例弹层。
   - **去背景中心卡片匹配（`card_dhash_hex`）**：除全屏 256-bit `dhash_hex`（`max_hamming=24`）外，额外计算中心卡片区域 `[0.15w..0.85w, 0.22h..0.78h]` 的 `card_dhash_hex`（`max_card_hamming=22`、`max_card_rgb_l1=55.0`），确保相同弹窗在不同游戏背景上也能直接命中。
3. **经验蒸馏与反哺**：
   - **Q-table 剪枝与正向抽屉归因**：依据 `ROI diff` 与命中反射自动奖惩；打开已知生产性抽屉（非 `close_*` 反射）时直接归因为父动作有效（`+1.0`），而广告陷阱（如 `plot::pest`）触发 `-1.5` 并自动剪枝。
   - **AIMD 步间延迟自适应**：干净有效操作按 `×0.88` 向下收敛（默认 `650ms` 起步，下限 `140ms`），异常回退 `×1.35`。
   - **Slow-Brain 按需反哺**：仅当 `cli.py run` / `playlist` 返回 `NEEDS_SLOW_BRAIN` 并落盘 `/tmp/fast_agent_unknown/<frame>.jpg` 时由 LLM 看图，随后用 `--scope` 注入对应层级：
     - `--scope global`：广告 SDK / 提现页 / 通用退出弹层
     - `--scope archetype`：同品类农场通用抽屉（种菜/养殖/制药）
     - `--scope pkg`：仅限当前游戏的特殊界面
4. **多游戏收割种菜自动轮转（`cli.py playlist`）**：
   - `playlist.py` 按 `清弹窗 → 收割 → 种菜/养殖 → 制作 → 进冷却秒切下一款` 自动轮转多款农场游戏（默认从 `/status` 读取被控端追踪列表，或 `--packages` 指定；冷却状态持久化在 `docs/game-skills/playlist_state.json`，默认冷却 `150s`）。
   - **BAL 后台拉起兜底**：若 Android 后台拉起 `launch` 返回失败，`playlist` 自动发送 `key home` 回到桌面后重试一次 `launch`；若仍因系统限制失败，需在被控端 `multi_run_logs` 设置页授予 **悬浮窗权限（`SYSTEM_ALERT_WINDOW`）**。
5. **常用命令**：
   - `inspect`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py inspect --image live --device <ID> --pkg <PKG>`
   - `run`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py run --device <ID> --pkg <PKG> --max-cycles 4`
   - `teach-popup`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py teach-popup --image <path> --action <tap|back> [--x X --y Y] --label <name> --scope <pkg|archetype|global> --notes "<why_safe>"`
   - `preview-tap`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py preview-tap --image live --device <ID> --point x,y[,label] --coord-space frame --crop-w 180 --crop-h 90 --zoom 5 --output /tmp/tap_preview.jpg`（先把候选点画到实时截图/裁剪图上，确认后再发点击）
   - `save-tap-profile`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py save-tap-profile --device <ID> --pkg <PKG> --action <function> --x X --y Y --coord-space frame`（把验证有效的坐标按设备+游戏+功能沉淀到 `docs/game-skills/coordinate_profiles.json`；不同手机不可直接复用）
   - `playlist`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py playlist --device <ID> --genre farming --max-cycles 4 --on-unknown skip`
   - `stats`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py stats --pkg <PKG>`
   - `vlm-probe`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py vlm-probe --image live --device <ID> --instruction "<单步目标>"`（直连 LM Studio，只输出/换算 MAI mobile_use 动作，不执行）
   - `vlm-act`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py vlm-act --device <ID> --pkg <PKG> --instruction "<单步目标>" --roi x1,y1,x2,y2[,name] [--profile-action <已验证动作>|--snap-point x,y] [--expect-scene courtyard|modal_popup|subpage] [--execute]`（默认 dry-run；真实 click 必须显式给 `--roi`）
   - `vlm-benchmark`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py vlm-benchmark --cases <cases.jsonl> --model mai-ui-2b-v2 --output <report.json>`（离线评估视觉框命中率、协议解析率、延迟、相对已验证执行点的距离和 `forbidden_box` 安全违规率）
   - `run/playlist --vlm-shadow`：未知弹层触发 `NEEDS_SLOW_BRAIN` 时，调用本地 VLM 记录一步安全关闭/返回建议并附着到 JSON，但永远不执行；用于积累 shadow-mode 数据，不是自动接管。

**本地 VLM 桥接安全原则**：小模型输出只是动作建议，不是可信指令。生产路径必须经过 `mobile_use` 协议解析、`999×999 → frame → device` 坐标换算、ROI 白名单、`ForbiddenZoneGuard`、可选已验证坐标 profile/snap 纠偏，以及术后场景验证。几何上落入目标框不等于真实热区命中；`cmd_status=done` 和像素 `roi_diff` 也不等于业务成功，关键动作必须尽可能用 `--expect-scene` 或人工新帧验收。

## 省操作的关键：批量下发

每条指令的链路延迟约 2-4s（长轮询 + 执行 + ack），逐条发很慢。
- 优先使用 §6.7 `macro` 原语或 `tools/fast_agent/cli.py run` 序列执行；
- 手工操控时，**一次循环尽量规划好 3-5 步操作连续发出**（shell 循环 POST），
  发完 sleep 后拉一次 frame 统一验收，比"发一条看一次"快数倍。
  注意动画未结束时坐标可能漂移，给每步之间留 2-3s。

## 游戏技能文档（读我 → 上手 → 回写）

- 玩某个游戏前，先读 `docs/game-skills/<游戏名>.md`（没有就边玩边建）。
- 玩的过程中总结的经验——界面布局、坐标、规则、坑——**回写进该文档**，
  下次接续不用从零摸索。
- 技能文档只放本目录，不写全局 skills。

## 广告与弹层处理通则

这些赚钱小游戏到处是广告入口，原则：**只点关闭，不点利益按钮**。

- 「立即提现」「解锁（视频图标）」「领取×N」类按钮 → 一律不点
  （触发微信登录/视频广告/提现流程，打断游玩）。
- 弹层优先找 **X 关闭**（常在右上）或 **左上角返回箭头**；
  找不到就发 `key back`（系统返回键）兜底。
- 奖励确认按钮（「已获得」「知道了」）可以点，点完通常自动关闭。
- 视频广告真打开了：等右上角倒计时出现 X 再关；或 key back 连发试退出。
- 底部「刷新」「排序」等道具带 `+`/视频角标，免费次数用完会进广告，注意。

## 远程玩游戏的节奏

1. `launch` 拉起游戏 → 拉 frame 确认进入。
2. 循环：优先走 `tools/fast_agent/cli.py run`；手工则拉 frame → 看图规划 → **批量发 tap/swipe/macro** → 验收回执+新帧。
3. 弹出广告/图鉴/奖励页 → 按通则关掉（或 `teach-popup` 注册 System-1 反射），回到棋盘。
4. 关卡结算页（过关/失败）→ 截图存档到 `~/workspaces/tmp/phone-frames/`，
   并把本局经验回写游戏技能文档。
