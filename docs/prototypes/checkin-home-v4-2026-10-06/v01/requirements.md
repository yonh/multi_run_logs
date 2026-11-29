# 今日打卡首页 · 双抽屉需求评审 · v01

范围：今日打卡首页的分组、卡片抽屉和同步体验；本次迁移旧原型并整理需求，未授权实施业务代码。

原始请求：技能帮我优化首页，提供未打卡程序和已打卡程序的分别同步线上，一个在上一个在下的应用卡片抽屉的形式UI设计

此文件由 review.json 生成；已确认文字与画板确认分别记录。

## REQ-001 · confirmed

首页用上下两个应用卡片抽屉，分别承载未打卡与已打卡程序。

来源：用户本轮提供的原始提示词；仅确认两个分组及上下形式，不推定折叠规则。

依赖：无

验收：

- 给定存在未完成和已完成项目，查看首页时可分别找到两个抽屉，不再混为一个列表。

## REQ-002 · proposed

采用现有 isDone 判定，未打卡在上、已打卡在下；手动待确认归未打卡，保留打开和确认打卡入口。

来源：E-001/E-002 现有完成判定与保留能力；上组未打卡、下组已打卡为候选布局。

依赖：REQ-001

验收：

- 给定 auto opened、manual opened、manual confirmed 三项，上组含 manual opened，下组含另两项。
- 给定手动待确认项，确认后它进入已打卡组，进度与两组计数一致。

## REQ-003 · unresolved

两组分别向线上同步；需明确指按组独立上传还是全量上传下分别展示结果。

来源：原话“分别同步线上”存在两种旧稿解释，待 Q-001。

依赖：REQ-002

验收：

- 按 Q-001 的选择检查按钮请求范围；若按组上传，请求中不能包含另一组记录。
- 不能使用全局同步成功时间冒充两组各自成功。

## REQ-004 · proposed

建议单列应用卡片，默认未打卡展开、已打卡收起，两组可独立展开。

来源：候选设计建议，卡片形态待 Q-002，默认展开待 Q-006；未引用测试模拟回答。

依赖：REQ-001

验收：

- 卡片形态与 Q-002 选择一致；打开和确认操作可达。
- 首次进入的展开状态与 Q-006 选择一致；点击组标题只改变该组展开状态。

## REQ-005 · unresolved

分组同步后，定义自动/下拉同步范围以及状态迁移中的上传快照。

来源：E-003 说明现有 refreshAll 会全量同步；Q-003/Q-004 待答。

依赖：REQ-003

验收：

- 点击上组同步期间确认一个项目后，请求范围、展示状态与最终选定快照规则一致。
- 返回 App 和下拉刷新触发的请求范围与已确认策略一致。

## REQ-006 · proposed

保留权限警告、打开/确认入口；分别设计无监控、全部完成和同步失败状态。

来源：修复历史原型混合状态、遗漏确认按钮；新失败反馈仍为建议。

依赖：REQ-002, REQ-003

验收：

- 无启用应用时显示添加入口和 0/0；全部完成时总数等于已打卡数，不能同时显示无监控提示。
- 上传失败不回退本地打卡结果；显示可识别失败信息与重试入口。

## 事实证据

- E-001：当前首页按 enabledApps 混排，manual opened 显示确认打卡；保留权限警告和整页空态。；来源：lib/pages/today_page.dart: TodayPage.build / _CheckinTile.build（2026-10-06 源码读取，未运行 App）
- E-002：auto 的 opened/confirmed 和 manual 的 confirmed 才算完成。；来源：lib/core/models.dart: isDone
- E-003：syncNow 使用全局 syncing、lastSyncAt、lastSyncError，并 postSync(currentDate, records.values.toList()) 全量上传；refreshAll 调用 syncNow。；来源：lib/core/checkin_store.dart: syncNow / refreshAll
- E-004：历史 A 主张全量同步下的组内状态；历史 B 主张点击仅推本组，语义冲突；两者都不是用户已确认设计。；来源：/tmp/prototypes/checkin-home-drawer-2026-10-06/gen.py 与 /tmp/home-drawer-prototype-2026-10-06/gen.py

## 验证记录

- 已读取 today_page.dart、models.dart 和 checkin_store.dart；未运行真实 Flutter App。
- 旧原型仅作需求迁移证据，没有将旧图或模拟测试回答视为用户批准。
- 真实 Chrome 查看 01-home.svg 与 02-states.svg：中文、计数和操作入口可读；源码重绘为示意而非像素级截图。
- 真实 Chrome 检查 index.html：1440px 与 390px 视口无横向溢出；两张 SVG 加载正常。
- 评审组件经 Chrome 验证空反馈/空答案拦截、草稿恢复和清空、导出 Blob 内容；未实际写入下载目录。
- 前向测试发现捆绑问题后拆分形态与默认展开；同步范围不附带快照选择，源码事实不再作为用户取舍题。
