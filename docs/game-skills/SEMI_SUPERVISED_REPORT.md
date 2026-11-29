# 多游戏半监督实机测试与经验收集报告（Farming Archetype Field Test）

**测试设备**：`6da52704-4940-4a43-9abe-a9fe6c0af867`（`1080×2259`，`accessibility: true, capture: true`，已授悬浮窗权限）  
**执行配置**：`tools/fast_agent/cli.py` 默认拟人抖动开启（`--jitter-px 6.0 --delay-jitter 0.18`）+ `LayeredExperienceDB` 三层经验继承（Tier 0 `shared_global` `9` 条反射 / Tier 1 `archetype_farming` `11` 条反射 / Tier 2 单游覆盖）  
**回归测试**：`/opt/homebrew/bin/python3.14 tools/fast_agent/test_fast_agent.py` → **15/15 passed** (`8.196s`)

---

## 一、五款实机农场游戏测试矩阵

| 包名 | 游戏名 | 实测 UI 家族 | 拉起表现与路径 | 零样本继承命中 / 实机步数 | 新蒸馏反射（Tier / 坐标） | 货币与订单进度前后对比 |
|---|---|---|---|---|---|---|
| `com.knqly.yysg` | 悠悠时光 | `courtyard_4x2` | 冷/热 `launch` 均 `done`（`1219–1238ms`） | `10` 条本地 + `11` 条原型反射；累计 **`113` 步**；Phase 1 单轮 16 步 `reflex_hits=6`、Phase 3 单轮 8 步 `reflex_hits=3` | 本轮复用已有 `plant_all_herbs` / `restock_all_animals` / `close_unlock_species_modal` | 微信余额 `95.37元 → 95.79元`（`+0.42元`；全流程累计 `89.53元 → 95.79元`，`+6.26元`）；第40单材料 `2/6 → 3/6` |
| `com.hxy.fyzs` | 丰衣足食 | `courtyard_4x2`（`auto` 首轮自动匹配） | `key home` + `launch` `done`（`1196ms`） | 首轮 `0` 教学直接执行 `fish_pond`/`livestock_pen`/`plot_1_2`；累计 **`26` 步** | `close_super_harvest_ad_modal`（`archetype`，`放弃翻倍` `(360, 1029)`）；`close_ad_skip_banner`（`global`，`(410, 115)`）；`close_ad_gift_persist_exit`（`global`，`(357, 1006)`） | 微信余额累计实得 `+0.78元`（达 `68.15元`） |
| `com.hnscsj.yydny` | 爷爷的农院 | `courtyard_4x2`（局部命中）+ 5栏暗木 HUD（`reskin_withdrawal_hud`） | 桌面 `key home` 触发 `no_foreground_event`；**`打卡追踪` 在前台时 `launch` `done`（`1046ms`）** | 继承 `plot::pest` 剪枝；关闭 `离线收益` 后连续收割 `4` 块田（`6` 步 `4/4` 有效，`+1.0`） | `close_offline_earnings_modal`（`archetype`，`X` `(644, 257)`）；`close_pest_disease_modal`（`archetype`，`X` `(649, 240)`） | 微信余额 `54.17元 → 54.89元`（**`+0.72元`**）；钞票 `2281 → 2435`（`+154`）；第52单菠萝 `2/20 → 7/20` |
| `com.ys.tlhsj` | 桃李好时节 | `dynamic_bubbles`（斜向45°等距田格 + 对话框气泡） | `打卡追踪` 在前台时 `launch` `done`（`1045ms`） | 继承 `plot::pest` 剪枝与 `plot::harvest_cash` 先验；修复 `is_fixed_4x2_hud` 后首次运行连续收割 **`6` 块田 + `fish_pond`**（`9` 步 `8/8` 有效） | `plant_all_tlhsj`（`archetype`，红橙 `一键种植` `(357, 1275)`）；`close_global_speedup_modal`（`archetype`，`X` `(634, 389)`）；`close_ad_skip_top_right`（`global`，`(635, 114)`） | 微信余额 `69.95元 → 72.33元`（**`+2.38元`+**，另 `+0.54/+0.55` 飞入）；金银花全田复种 `02:48` |
| `com.nndsgd.neet` | 奶奶的水果店 | 红篮子水果气泡 + 5栏暗色商店 HUD（`reskin_withdrawal_hud`） | `打卡追踪` 在前台时 `launch` `done`（`1040ms`） | `classify_scene_adaptive` 首次即识别为 `courtyard`（`0.82`）并切至 `dynamic_bubbles` | 发现红橙果篮收获气泡新表型（11 处果篮气泡，与虫害红点颜色区间重叠，暂保留安全跳过不误点） | 实测确认已安装并可秒级拉起（`open_count=8`） |

> 注：其余未安装或未打卡的包（如 `com.ys.bcsx`、`com.hnsy.hjdxy`，`/status` 中 `open_count=0`）本轮未预装在测试机，故未强行拉起。

---

## 二、计时、抖动与 RL 学习遥测（`±6px` / `±18%` 启用后）

| 指标 | `com.knqly.yysg` | `com.ys.tlhsj` | `com.hnscsj.yydny` | `com.hxy.fyzs` |
|---|---|---|---|---|
| **总记录步数（`total_steps`）** | `113` | `9` | `6` | `26` |
| **平均单步耗时（`avg_action_ms`）** | **`331.31ms`** | **`298.02ms`** | **`307.25ms`** | **`339.14ms`** |
| **相对 `3000ms` 基线加速比** | **`9.05x`** | **`10.07x`** | **`9.76x`** | **`8.85x`** |
| **AIMD `plot_tap` `delay_ms`** | **`140ms`（触及最低下限，28成功/4回退）** | **`232ms`（8成功/0回退）** | **`388ms`（4成功/0回退）** | `1085ms`（3成功/3回退） |
| **核心收获 `Q(plot::harvest_cash)`** | **`+1.0`（9/9 有效）** | **`+1.0`（7/7 有效）** | **`+1.0`（4/4 有效）** | **`+1.0`（1/1 有效）** |
| **害虫陷阱 `Q(plot::pest)`** | **`-1.5`（已剪枝）** | **`-1.5`（继承剪枝）** | **`-1.5`（继承剪枝）** | **`-1.5`（继承剪枝）** |

### 拟人抖动（`--jitter-px 6.0 --delay-jitter 0.18`）实机表现
- **点击命中率**：在 `plot_1_1..2_4`（气泡直径 `~90px`）、`一键种植`（`420×115px`）、`一键养殖` 与各类 `X` 按钮（`~45×45px`）上，`±6px` 均匀随机偏移保持了 **100% 命中**（例如 `plot::harvest_cash` 在 `yysg` `9/9` 有效、`tlhsj` `7/7` 有效、`yydny` `4/4` 有效）。
- **护栏零越界**：`ForbiddenZoneGuard` 先抖动再校验（并按方向裁切），从未发生抖动飘进红线区的情况。

---

## 三、本轮代码级修复与发现的实战经验（Lessons Learned）

1. **Android 后台拉起（BAL）规律：回桌面 `key home` 仍可能被系统拦截，需让 `multi_run_logs` 在前台**
   - 现象：`playlist` 对 `com.hnscsj.yydny` 和 `com.ys.tlhsj` 执行 `key home` + `launch` 时仍报 `no_foreground_event`；而将 `打卡追踪`（`multi_run_logs`）切到前台后，连续拉起 `com.hnscsj.yydny`（`1046ms`）、`com.ys.tlhsj`（`1045ms`）、`com.nndsgd.neet`（`1040ms`）和 `com.knqly.yysg`（`1238ms`）全部 **100% 一次成功**。
   - 建议：后续可给 Android 端或 `playlist.py` 增加"尝试先将 `multi_run_logs` 置前再启动冷门游戏"的策略（或确保被控端从 `今日打卡` 页触发启动）。
2. **`auto` 布局误判 `courtyard_4x2` 的边界条件修复（已合入 [`tools/fast_agent/archetypes.py`](file:///Users/yonh/workspaces/flutter/multi_run_logs/tools/fast_agent/archetypes.py#L297-L315)）**
   - 现象：在 `桃李好时节` 上，`inspect` 命中 `dynamic_bubbles`，但 `run` 因 2 处随机草地绿色误触发 `growing_timer`，使 `known_fixed_plots >= 2` 从而锁死在 `courtyard_4x2` 返回 `IDLE_NO_ACTIONS`。
   - 修复：新增 `is_fixed_4x2_hud = int(board.anchor_scores.get("hit_count", 0)) >= 4` 判定——只要不是明确命中 4 个以上 `4x2` 锚点的界面且无固定槽位可执行，立即自动切换到 `dynamic_bubbles`。修复后 `桃李好时节` 当场连收 6 格、赚取 `+2.38元`。
3. **5 栏暗底换皮院落适配（已合入 [`tools/fast_agent/archetypes.py`](file:///Users/yonh/workspaces/flutter/multi_run_logs/tools/fast_agent/archetypes.py#L72-L86)）**
   - 现象：`爷爷的农院` 与 `奶奶的水果店` 使用 5 枚底部图标与深红/深绿提现顶栏，原 `classify_scene_adaptive` 误判为 `subpage`。
   - 修复：增加 `reskin_withdrawal_hud` 检测（`tl["ro"] >= 0.15 and tr["wg"] >= 0.10 and edge_v >= 0.55 and center["w"] < 0.18`），两款游戏均立即可识别为 `courtyard`。
4. **强迫广告型弹窗与反自动化广告 SDK 特征**
   - **`丰衣足食`（`com.hxy.fyzs`）`超级丰收`**：实测发现右上角 `X` `(597, 447)` 无响应，而下方 `放弃翻倍` `(360, 1029)` 直接弹出全屏穿山甲/快应用广告（`茶馆小掌柜`）；且该广告弹出层对无障碍点击 `坚持退出` 无响应（需 `recents`/`home` 脱离）。**策略建议**：在 `丰衣足食` 中对「超级丰收」保持谨慎，若触发强制广告直接切回 `multi_run_logs` 轮转下一款游戏，比死等 28s 广告性价比更高。
   - **跨游戏模态误匹配风险**：`悠悠时光` 鱼塘打开的「水生药材」因底部同位置同色调 `一键养殖` 按钮与 `plant_all_herbs` 命中同一 `card_dhash_hex`，实现跨抽屉无痛复种；但「解锁甲鱼」等带红/黄按钮的确认弹窗需独立教学 `X` 关闭以免误花钞票/触发广告。

---

## 四、后续日常运行建议

1. **日常轮转主力组合**：`com.knqly.yysg`（悠悠时光）、`com.ys.tlhsj`（桃李好时节）、`com.hnscsj.yydny`（爷爷的农院）三款游戏均已跑通稳定收割与收益增长，配合 `--cooldown 150` 可循环高收益运行。
2. **`爷爷的农院` 与 `奶奶的水果店` 下一步优化方向**：
   - 为 `爷爷的农院` 增加暖白气泡（`cream` 阈值 `r>200, g>190, b>165`）与金黄 `丰收` 气泡检测，可将 `dynamic_bubbles` 识别率从单靠绿泡提升至全田 `种植/丰收/饲养`。
   - 为 `桃李好时节` 过滤 `y < 600` 处的 NPC 白色对话气泡（如 `"好茶似好友，细水长流"`），避免 `empty_seed` 误点 NPC。
   - 为 `奶奶的水果店` 增加基于包名白名单的红果篮收获检测（仅对果园游戏启用，避免与害虫红标混淆）。
