# multi_run_logs

安卓「打卡监督」系统：每台手机装上本 App，选定一组需要每天打开的目标 App
（健身、学习、签到类），自动记录它们今天是否被打开过、打开几次，并同步到
自建服务端汇总。另附一套**电脑远程控制 Android 手机**的能力（投屏 + 点击/
滑动/按键注入），以及基于该能力的游戏自动化实验工具链。

An Android "check-in accountability" system with a self-hosted Rust sync server,
plus a remote-control layer (screen capture + input injection) and an
experience-driven game-automation toolchain built on top of it.

## 系统组成

```
multi_run_logs/
├── lib/               # Flutter App（Android 为主，也跑桌面主控端）
├── android/           # 原生侧：无障碍服务、投屏采集、指令执行
├── server/            # Rust 服务端 + Dockerfile + docker-compose.yml
├── tools/fast_agent/  # 快慢双脑远控加速闭环（本地视觉 + 三层经验继承）
├── docs/SPEC.md       # 接口契约（唯一权威）
└── docs/game-skills/  # 各游戏技能文档与经验库
```

## 核心功能

### 打卡追踪

- 每台设备维护自己的监控清单（目标 App 列表，各自设置 `auto` / `manual` 模式）：
  - `auto`：检测到目标 App 进入前台即视为当日已打卡；
  - `manual`：检测到打开后为「待确认」，须回到本 App 手工确认才算完成。
- App 内可一键拉起目标 App，并统计打开次数。
- 总览页查看所有已注册设备上各目标 App 的当日打卡状态。
- 客户端持有权威状态，定时/按需同步到服务端；服务端只做聚合存储与查询。

### 远程控制（仅用于自己的设备）

- 实时投屏（MJPEG / JPEG 帧）、点击 / 滑动 / 按键注入、批量动作宏；
- UI 树采集（`ui_dump`）、待执行指令安全刹车（`cancel_pending`）；
- 桌面主控端 + Web console，可多设备宫格监控。
- **使用前提**：在被控手机上手动授予无障碍与投屏权限；仅限控制自己拥有的设备。

### fast_agent 自动化实验（tools/fast_agent/）

- System-1 本地快速视觉（<25ms 场景分类、禁点区发包前拦截）；
- 三层跨换皮经验继承（全局弹层反射 / 品类原型 / 单款游戏覆盖），
  Q-table 剪枝 + AIMD 步间延迟自适应；
- 多游戏收割种菜自动轮转（`cli.py playlist`）；
- 可选本地 VLM 桥接（LM Studio），shadow-mode 只建议不执行。

## 快速开始

### 服务端（Docker）

```bash
cd server
docker compose up -d
curl http://localhost:8080/api/v1/health   # {"ok":true}
```

### Android App

```bash
flutter pub get
flutter run    # 或 flutter build apk
```

装好后在系统「已下载的服务」中开启 multi_run_logs 无障碍服务；
需要投屏时在 App 设置页同意一次「开启实时投屏」。

## 文档

- 接口契约与数据模型：[docs/SPEC.md](docs/SPEC.md)
- Agent 远程操控指南：[AGENTS.md](AGENTS.md)
- 服务端说明：[server/README.md](server/README.md)

## 免责声明

本项目包含远程控制 Android 设备的能力（投屏与输入注入）。请仅在你自己
拥有的设备上、获得明确授权后使用。作者不对任何滥用行为负责。

## License

[MIT](LICENSE)
