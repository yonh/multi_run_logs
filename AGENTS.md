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

## 快慢双脑加速闭环（`tools/fast_agent/cli.py`）

在保留手工远程操作的同时，对于已有视觉技能的游戏（如《悠悠时光》`com.knqly.yysg`），优先使用 `tools/fast_agent/cli.py` 执行经验驱动的快慢双脑闭环：

1. **System-1 本地快速感知与安全防护**：
   - `yysg_skill.py` 在 `<25ms`（实测 ~14–15ms）内完成场景分类与槽位识别。
   - `ForbiddenZoneGuard` 在发包前零延迟校验目标坐标，触及广告/提现禁点区直接抛 `ForbiddenZoneViolation` 拦截，零网络请求。
   - `DeviceController` 使用 HTTP keep-alive、`wait_for_settle` 动态稳定检测与序列中场切屏安全刹车（`cancel_pending`），支持在服务端/设备具备 `"macro"` 能力时以 `--macro` 批量下发。
2. **经验蒸馏（`experience_db.py` → `docs/game-skills/<pkg>.experience.json`）**：
   - **Q-table 剪枝**：依据 `ROI diff` 自动奖惩（有效变化 `+1.0`、无响应 `-0.4`、触发弹层/陷阱 `-1.5`），连续无效动作（如 `growing_timer`）自动剪枝跳过。
   - **AIMD 步间延迟自适应**：干净有效操作按 `×0.88` 向下收敛（默认 `650ms` 起步，下限 `140ms`），异常回退 `×1.35`。
   - **256-bit 弹层 dHash 反射**：遇到已知非棋盘弹层直接按学到的安全关闭方式毫秒级处理。
3. **Slow-Brain 按需介入与反哺**：
   - 仅当 `cli.py run` 返回 `NEEDS_SLOW_BRAIN` 并落盘 `/tmp/fast_agent_unknown/<frame>.jpg` 时，由 LLM 看图识别。
   - 确认为安全可关闭弹层后，调用 `cli.py teach-popup --image <path> --action <tap|back> [--x X --y Y] --label <name> --notes "<why_safe>"` 注入 System-1 反射记忆，后续同款弹层零 LLM 往返自动处理。
4. **常用命令**：
   - `inspect`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py inspect --image live --device <ID>`
   - `run`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py run --device <ID> --max-cycles 4`
   - `stats`：`/opt/homebrew/bin/python3.14 tools/fast_agent/cli.py stats --pkg com.knqly.yysg`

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
