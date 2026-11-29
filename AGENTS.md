# AGENTS.md — 远程操控手机玩游戏

本项目自带"电脑远程控制 Android 手机"能力（SPEC §6.5/§6.6）。
Agent 可以通过服务端 API 直接在被控手机上玩游戏。

## 环境就绪检查

1. Rust 服务端：`curl http://localhost:8080/api/v1/health` → `{"ok":true}`
2. 找被控设备：`GET /api/v1/devices`，选 `last_seen_at` 在分钟级内的 Android 设备
   （桌面主控端也会注册为设备，靠 meta 区分）
3. 能力检查：`GET /api/v1/devices/{id}/meta`
   - `capture:true` + `GET .../frame` 返回 JPEG → 看得见
   - `accessibility:true` → 摸得着；`false` 时 tap/swipe/key 全部回执 `accessibility_off`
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
| 查回执 | `GET .../commands?limit=N` → status: pending/accepted/done/failed/skipped |

## 坐标系（重要）

- 指令坐标 = **设备逻辑像素**（`meta.screen_w/screen_h`，本机 1080×2259）
- frame JPEG 宽 720px（高 1506），读取图片在对话里显示约 504×1054
- 换算：**device = 图中坐标 × (1080 / 图中宽)**，即 JPEG 坐标 ×1.5、对话图坐标 ×2.14

## 省操作的关键：批量下发

每条指令的链路延迟约 2-4s（长轮询 + 执行 + ack），逐条发很慢。
**一次循环尽量规划好 3-5 步操作连续发出**（shell 循环 POST），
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
2. 循环：拉 frame → 看图规划 → **批量发 tap/swipe** → 验收回执+新帧。
3. 弹出广告/图鉴/奖励页 → 按通则关掉，回到棋盘。
4. 关卡结算页（过关/失败）→ 截图存档到 `~/workspaces/tmp/phone-frames/`，
   并把本局经验回写游戏技能文档。
