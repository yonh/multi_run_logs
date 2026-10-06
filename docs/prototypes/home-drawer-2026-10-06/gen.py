#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""今日打卡首页 改前改后：未打卡置顶 + 已打卡底部抽屉 + 分区同步。
运行：python3 gen.py（lib 相对本文件 ../lib 不可用时设 UIBA_LIB）。"""
import os, sys
sys.path.insert(0, os.environ.get("UIBA_LIB", "/Users/yonh/workspaces/php/niucloud/.agents/skills/ui-before-after-prototype-v3/lib"))
from board import Board
import mobile as m
from icons import icon
from tokens import INK, SUB, MUTE, FAINT, LINE, PAGE, warn_low

# ==== 本页设计色板（设计决策，不进 lib）====
TEAL = "#00897B"          # 主题色（app.dart seedColor teal，仅用于进度条等非文字面）
TEAL_D = "#00695C"        # 深 teal：文字/实心按钮底
TEAL_BG = "#E0F2F1"
AMBER = "#8A5200"         # 待打卡/待确认文字（深一档满足对比度）
AMBER_BG = "#FFF4DE"
GREEN = "#2E7D32"         # 已完成文字/勾
GREEN_BG = "#E8F5E9"
GREY = "#9E9E9E"          # 未打卡状态点（图形元素，≥3 即可）
SUBTX = "#61666D"         # 小号次级文字（白底 ≥4.5）
ERR_BG = "#FDECEA"
ERR_TX = "#B3261E"
warn_low("#FFFFFF", TEAL_D, 4.5, "实心按钮白字")
warn_low(AMBER, AMBER_BG, 4.5, "待同步chip")
warn_low(GREEN, GREEN_BG, 4.5, "已同步chip")
warn_low(SUBTX, "#FFFFFF", 4.5, "次级文字")

W, H = 1240, 1330
PY, PW, PH = 200, 390, 820
LX, RX = 70, 755
HERE = os.path.dirname(os.path.abspath(__file__))

TABS = [("今日打卡", "check"), ("监控管理", "grid"), ("总览", "doc"), ("设置", "gear")]


def app_icon(b, x, y, s, txt, bg):
    """App 图标占位：圆角方块 + 首字。"""
    b.rect(x, y, s, s, rx=s * 0.28, fill=bg)
    b.text(x + s / 2, y + s / 2 + s * 0.18, txt, s * 0.44, "#fff", "bold", "middle")


def dot(b, x, y, color):
    b.circle(x + 4, y - 3.5, 4, fill=color)


def pill(b, x, y, w, h, label, filled=True):
    if filled:
        b.rect(x, y, w, h, rx=h / 2, fill=TEAL_D)
        b.text(x + w / 2, y + h / 2 + 4, label, 11, "#fff", "bold", "middle")
    else:
        b.rect(x, y, w, h, rx=h / 2, fill=TEAL_BG)
        b.text(x + w / 2, y + h / 2 + 4, label, 11, TEAL_D, "bold", "middle")


def chevron(b, cx, cy, up=True, color=MUTE):
    d = 5 if up else -5
    b.path(f"M{cx-7} {cy+d} L{cx} {cy-d} L{cx+7} {cy+d}", color, 2)


def status_line(b, x, y, color, text):
    dot(b, x, y, color)
    b.text(x + 14, y, text, 10.5, SUBTX)


def pending_card(b, ix, y, iw, txt, bg, label, st_color, st_text, confirm=False):
    """待打卡区卡片：图标 + 名称 + 状态行 + [确认打卡] [打开]。"""
    w = iw - 20
    m.card(b, ix + 10, y, w, 68)
    app_icon(b, ix + 24, y + 13, 42, txt, bg)
    b.text(ix + 78, y + 30, label, 13.5, INK, "bold")
    status_line(b, ix + 78, y + 52, st_color, st_text)
    bx = ix + 10 + w - 14
    pill(b, bx - 54, y + 19, 54, 30, "打开")
    if confirm:
        pill(b, bx - 54 - 8 - 74, y + 19, 74, 30, "确认打卡", filled=False)
    return y + 68


def done_card(b, ix, y, iw, txt, bg, label, st_text, synced=True):
    """抽屉内已打卡卡片：降饱和 + 绿勾 + 同步标记。"""
    w = iw - 20
    b.rect(ix + 10, y, w, 60, rx=10, fill="#FBFBFC", stroke=LINE, sw=1)
    app_icon(b, ix + 24, y + 12, 36, txt, bg)
    b.text(ix + 72, y + 28, label, 12.5, SUBTX, "bold")
    b.text(ix + 72, y + 48, st_text, 10.5, SUBTX)
    b.circle(ix + w - 46, y + 30, 9, fill=GREEN_BG)
    icon(b, ix + w - 46, y + 30, "check", GREEN, 1.6)
    b.text(ix + w - 20, y + 34, "已同步" if synced else "待同步", 9.5,
           GREEN if synced else AMBER, "normal", "end")
    return y + 60


def perm_banner(b, ix, y, iw):
    w = iw - 20
    m.card(b, ix + 10, y, w, 56, fill=ERR_BG)
    icon(b, ix + 34, y + 28, "bell", ERR_TX, 1.6)
    b.text(ix + 56, y + 24, '未授予"使用情况访问"权限', 11.5, ERR_TX, "bold")
    b.text(ix + 56, y + 42, "无法检测 App 打开，打卡将失效", 10, ERR_TX)
    b.rect(ix + w - 88, y + 15, 74, 26, rx=13, fill="none", stroke=ERR_TX, sw=1)
    b.text(ix + w - 51, y + 32, "去授权", 10.5, ERR_TX, "bold", "middle")
    return y + 56


def progress_card(b, ix, y, iw, done=2, total=5):
    w = iw - 20
    m.card(b, ix + 10, y, w, 80)
    b.text(ix + 26, y + 30, f"今日完成 {done}/{total}", 16, INK, "bold")
    b.text(ix + 10 + w - 22, y + 30, f"{int(done/total*100)}%", 15, TEAL_D, "bold", "end")
    bw = w - 52
    b.rect(ix + 26, y + 46, bw, 8, rx=4, fill="#EAECEF")
    b.rect(ix + 26, y + 46, bw * done / total, 8, rx=4, fill=TEAL)
    return y + 80


def appbar(b, ix, iy, iw, sync_text=None):
    b.rect(ix, iy, iw, 76, fill="#fff")
    m.statusbar(b, ix, iy, iw)
    b.text(ix + 18, iy + 58, "今日打卡", 18, INK, "bold")
    if sync_text:
        icon(b, ix + iw - 96, iy + 54, "clock", TEAL_D, 1.3)
        b.text(ix + iw - 82, iy + 58, sync_text, 10, SUBTX)
    b.line(ix, iy + 76, ix + iw, iy + 76, LINE, 1)


def drawer_bar(b, ix, y, iw, num_chip_mark=False):
    """底部抽屉收起态：把手 + 计数 + 迷你图标 + 同步时间 + 上箭头。"""
    w = iw - 20
    b.raw(f'<rect x="{ix+10}" y="{y}" width="{w}" height="64" rx="16" fill="#fff" filter="url(#sh)"/>')
    b.rect(ix + 10 + w / 2 - 18, y + 7, 36, 4, rx=2, fill="#DDD")
    b.text(ix + 28, y + 40, "已打卡 · 2", 14, INK, "bold")
    # 叠放迷你图标
    for i, (t, c) in enumerate([("企", "#0082EF"), ("微", "#07C160")]):
        b.circle(ix + 116 + i * 20, y + 34, 11, fill=c, stroke="#fff", sw=1.5)
        b.text(ix + 116 + i * 20, y + 38, t, 9, "#fff", "bold", "middle")
    b.circle(ix + w - 132, y + 34, 8, fill=GREEN_BG)
    icon(b, ix + w - 132, y + 34, "check", GREEN, 1.4)
    b.text(ix + w - 120, y + 38, "已同步 09:41", 10.5, SUBTX)
    chevron(b, ix + w - 34, y + 34, up=True, color=TEAL_D)
    return y + 64


# ============================================================
# 画板 1：改前 vs 改后（抽屉收起态）
# ============================================================
b = Board(W, H)
b.shadow()  # 抽屉把手栏投影
m.head(b, "今日打卡 · 首页改前改后（未打卡置顶 + 已打卡抽屉 + 分区同步）",
       "依据 lib/pages/today_page.dart 与 checkin_store.dart 源码重建，未实机截图；改后为待确认原型，演示数据均为虚构。")
m.panel_labels(b, LX, RX, PY - 24)

# ---------------- 改前 ----------------
with b.group(f"translate({LX},{PY})"):
    ix, iy, iw, ih = m.phone_frame(b, 0, 0, PW, PH)
    appbar(b, ix, iy, iw)
    y = perm_banner(b, ix, iy + 86, iw) + 8
    y = progress_card(b, ix, y, iw) + 10
    # 混合平铺的 5 个 App（现行 _CheckinTile）
    tiles = [
        ("微", "#07C160", "微信", GREEN, "已完成 · 打开 3 次", False),
        ("钉", "#1677FF", "钉钉", GREY, "未打卡 · 打开 0 次", False),
        ("飞", "#3370FF", "飞书", AMBER, "待确认 · 打开 2 次 · 手动", True),
        ("支", "#1677FF", "支付宝", GREY, "未打卡 · 打开 0 次", False),
        ("企", "#0082EF", "企业微信", GREEN, "已完成 · 打开 1 次", False),
    ]
    for t, c, name, sc, st, cf in tiles:
        y = pending_card(b, ix, y, iw, t, c, name, sc, st, confirm=cf) + 8
    m.dashed_note(b, ix + 16, y + 6, iw - 32, 96,
                  ["待打卡 / 待确认 / 已完成 混在一列", "同步状态完全不可见",
                   "完成项仍占首屏位置"])
    m.tabbar(b, ix, iy + ih - 54, iw, TABS, active=0, active_color=TEAL_D)

# ---------------- 改后（抽屉收起）----------------
with b.group(f"translate({RX},{PY})"):
    ix, iy, iw, ih = m.phone_frame(b, 0, 0, PW, PH)
    m.screen_clip(b, "scr", ix, iy, iw, ih)
    with b.group(clip="scr"):
        appbar(b, ix, iy, iw, sync_text="09:41 已同步")
        y = perm_banner(b, ix, iy + 86, iw) + 8
        y = progress_card(b, ix, y, iw) + 12
        # 待打卡分区头：标题 + 本组同步 chip
        b.text(ix + 18, y + 8, "待打卡 · 3", 15, INK, "bold")
        cw = 108
        b.rect(ix + iw - 18 - cw, y - 6, cw, 28, rx=14, fill=AMBER_BG)
        b.text(ix + iw - 18 - cw + 12, y + 12, "待同步 2", 11, AMBER, "bold")
        b.path(f"M{ix+iw-18-30} {y+9} v-8 M{ix+iw-18-34} {y+5} l4-4 4 4", AMBER, 1.8)
        y += 26
        y = pending_card(b, ix, y, iw, "钉", "#1677FF", "钉钉", GREY, "未打卡 · 打开 0 次") + 8
        y = pending_card(b, ix, y, iw, "支", "#1677FF", "支付宝", GREY, "未打卡 · 打开 0 次") + 8
        y = pending_card(b, ix, y, iw, "飞", "#3370FF", "飞书", AMBER,
                         "待确认 · 已打开 2 次 · 手动", confirm=True) + 8
        b.text(ix + iw / 2, y + 42, "完成的 App 自动收进下方抽屉", 10.5, FAINT,
               "normal", "middle")
        # 底部抽屉（收起）吸附在 tabbar 上方
        drawer_bar(b, ix, iy + ih - 54 - 70, iw)
    m.tabbar(b, ix, iy + ih - 54, iw, TABS, active=0, active_color=TEAL_D)
    for ny, n in [(iy + 58, 4), (iy + 262, 1), (iy + 310, 2), (iy + ih - 98, 3)]:
        m.num_chip(b, ix - 4, ny, n)

m.arrow(b, LX + PW + 40, PY + PH // 2, RX - 40)
m.notes_band(b, PY + PH + 24, [
    ("① 未打卡区置顶", "待打卡 App 独占首屏列表；状态点、打开次数与手动标记保留原口径。"),
    ("② 分区同步 chip", "「待同步 n ↑」显示本组未上传记录数，点按只推该组；同步中/失败变为转圈/红色。"),
    ("③ 已打卡抽屉", "完成项收进屏幕底部抽屉：把手 + 个数 + 迷你图标 + 最近同步时间，点按/上滑展开。"),
    ("④ AppBar 同步时间", "标题栏右侧常驻最近同步时刻，替代原先完全不可见的同步状态。"),
    ("⑤ 抽屉展开态", "见第二张画板：半屏抽屉逐卡显示完成方式与逐卡同步标记。"),
], foot="待确认：抽屉默认收起还是记住上次展开态｜「分别同步」是 UI 分组显示还是接口按组拆推（现 postSync 一次整推当日全部记录）｜manual 待确认项在确认前始终留在待打卡区。演示数据均为虚构。")
b.save(os.path.join(HERE, "comparison.svg"))
print("written comparison.svg")

# ============================================================
# 画板 2：改后 · 抽屉展开态
# ============================================================
b2 = Board(W, 1000, bg="#eef1f5")
b2.shadow()
m.head(b2, "今日打卡 · 抽屉展开态（改后第二张）",
       "已打卡抽屉上滑/点按展开为半屏面板；背后内容加暗色遮罩。")
b2.text(445, 138, "改后 · 抽屉展开", 16, "#F53F3F", "bold")

with b2.group(f"translate(425,160)"):
    ix, iy, iw, ih = m.phone_frame(b2, 0, 0, PW, PH)
    m.screen_clip(b2, "scr2", ix, iy, iw, ih)
    with b2.group(clip="scr2"):
        appbar(b2, ix, iy, iw, sync_text="09:41 已同步")
        y = progress_card(b2, ix, iy + 86, iw) + 12
        b2.text(ix + 18, y + 8, "待打卡 · 3", 15, INK, "bold")
        y += 26
        y = pending_card(b2, ix, y, iw, "钉", "#1677FF", "钉钉", GREY, "未打卡 · 打开 0 次") + 8
        y = pending_card(b2, ix, y, iw, "支", "#1677FF", "支付宝", GREY, "未打卡 · 打开 0 次") + 8
        # 遮罩：抽屉以上区域压暗
        dtop = iy + ih - 54 - 380
        b2.rect(ix, iy, iw, dtop - iy, fill="#1d2129", opacity=0.35)
        # 抽屉面板
        b2.raw(f'<rect x="{ix+6}" y="{dtop}" width="{iw-12}" height="{iy+ih-54-dtop}" rx="20" fill="#fff" filter="url(#sh)"/>')
        b2.rect(ix + iw / 2 - 18, dtop + 8, 36, 4, rx=2, fill="#DDD")
        b2.text(ix + 26, dtop + 46, "已打卡 · 2", 15, INK, "bold")
        b2.circle(ix + 122, dtop + 41, 8, fill=GREEN_BG)
        icon(b2, ix + 122, dtop + 41, "check", GREEN, 1.4)
        b2.text(ix + 136, dtop + 46, "全部已同步 09:41", 11, SUBTX)
        chevron(b2, ix + iw - 40, dtop + 42, up=False, color=TEAL_D)
        dy = done_card(b2, ix + 6, dtop + 66, iw - 12, "微", "#07C160", "微信",
                       "已完成 · 打开 3 次 · 自动", synced=True) + 10
        dy = done_card(b2, ix + 6, dy, iw - 12, "企", "#0082EF", "企业微信",
                       "已完成 · 10:20 手动确认", synced=True)
        b2.line(ix + 26, dy + 14, ix + iw - 26, dy + 14, LINE, 1)
        b2.text(ix + 26, dy + 42, "本周完成 12/35 次 · 查看历史打卡", 11, SUBTX)
        b2.text(ix + iw - 26, dy + 42, "›", 12, MUTE, "normal", "end")
        b2.text(ix + iw / 2, dy + 76, "下滑或点击空白处收起", 10.5, FAINT, "normal", "middle")
    m.tabbar(b2, ix, iy + ih - 54, iw, TABS, active=0, active_color=TEAL_D)
    m.num_chip(b2, ix - 4, dtop + 40, 5)

b2.save(os.path.join(HERE, "drawer-expanded.svg"))
print("written drawer-expanded.svg")
