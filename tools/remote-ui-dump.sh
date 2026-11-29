#!/usr/bin/env bash
# remote-ui-dump.sh — 远程读被控手机 UI 层级（uiautomator dump）。
#
# 用法：
#   tools/remote-ui-dump.sh dump [SERIAL] [OUT.xml]
#
# 原理：uiautomator dump 要求 UI 进入 idle，被控端视频/动画不停时会
# "could not get idle state"。本脚本临时把 window/transition/animator
# 三个动画缩放置 0 以便 dump，结束后通过 trap 恢复**原值**
# （不是固定 1，尊重用户原有设置），异常退出也会回滚。
# 注意：个别页面（如正在播放的视频流）即使关动画也不 idle，
# 会重试 3 次仍失败——先退回静态页面再 dump。
set -euo pipefail

ADB="${ADB:-$HOME/Library/Android/sdk/platform-tools/adb}"

usage() {
  sed -n '2,10p' "$0" >&2
  exit 2
}

cmd="${1:-}"; shift || true
[ "$cmd" = "dump" ] || usage

SERIAL="${1:-}"
OUT="${2:-/tmp/ui_dump_$(date +%s).xml}"
if [ -n "$SERIAL" ]; then
  ADB_SHELL=("$ADB" -s "$SERIAL" shell)
else
  ADB_SHELL=("$ADB" shell)
fi

# ---------- 读原值 ----------
read_scale() {
  "${ADB_SHELL[@]}" settings get global "$1" 2>/dev/null | tr -d '[:space:]'
}

ORIG_WINDOW="$(read_scale window_animation_scale)"
ORIG_TRANSITION="$(read_scale transition_animation_scale)"
ORIG_ANIMATOR="$(read_scale animator_duration_scale)"
# 读不到（设备离线等）就放弃，别把 trap 装上去写脏值。
[ -n "$ORIG_WINDOW" ] && [ -n "$ORIG_TRANSITION" ] && [ -n "$ORIG_ANIMATOR" ] || {
  echo "error: 读取不到动画缩放原值（设备在线？），未做任何修改" >&2
  exit 1
}

restore() {
  "${ADB_SHELL[@]}" settings put global window_animation_scale "$ORIG_WINDOW" 2>/dev/null || true
  "${ADB_SHELL[@]}" settings put global transition_animation_scale "$ORIG_TRANSITION" 2>/dev/null || true
  "${ADB_SHELL[@]}" settings put global animator_duration_scale "$ORIG_ANIMATOR" 2>/dev/null || true
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ---------- 临时关闭动画 → dump（重试）→ 拉回 ----------
"${ADB_SHELL[@]}" settings put global window_animation_scale 0
"${ADB_SHELL[@]}" settings put global transition_animation_scale 0
"${ADB_SHELL[@]}" settings put global animator_duration_scale 0

ok=""
for i in 1 2 3; do
  if "${ADB_SHELL[@]}" uiautomator dump /sdcard/ui_dump.xml >/dev/null 2>&1 \
     && "${ADB_SHELL[@]}" cat /sdcard/ui_dump.xml > "$OUT" 2>/dev/null \
     && [ -s "$OUT" ]; then
    ok=1
    break
  fi
  sleep 1
done
[ -n "$ok" ] || {
  echo "error: uiautomator dump 连续失败（页面可能仍在动画/视频中），动画缩放已恢复" >&2
  exit 1
}

bytes=$(wc -c < "$OUT" | tr -d ' ')
echo "dumped ${bytes}B -> $OUT (动画缩放已恢复: window=$ORIG_WINDOW transition=$ORIG_TRANSITION animator=$ORIG_ANIMATOR)"
