#!/usr/bin/env bash
# curl 驱动的端到端 API 测试：覆盖 SPEC §4 全部接口、§5/§4 冲突合并规则，
# 以及 §6.5 远程指令（下发/长轮询/ack 状态机/幂等/重投/TTL/token/console）。
# 用法: BASE=http://localhost:8080 ./test_api.sh
set -u
BASE="${BASE:-http://localhost:8080}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# 临时文件/测试库统一放 server/.tmp/（不要写 /tmp）
TMP_DIR="$SCRIPT_DIR/.tmp"
# 每次运行使用唯一设备 ID，保证对非空数据库也可重复执行。
RUN_ID="${RUN_ID:-$(date +%s)-$$}"
DEV1="dev-aaaa-$RUN_ID"
DEV2="dev-bbbb-$RUN_ID"
PASS=0; FAIL=0
TODAY="$(date +%F)"

req() { # method path [body] [device_id]
  local m="$1" p="$2" b="${3:-}" d="${4:-$DEV1}"
  if [ -n "$b" ]; then
    curl -s -X "$m" "$BASE/api/v1$p" -H "X-Device-Id: $d" -H 'Content-Type: application/json' -d "$b"
  else
    curl -s -X "$m" "$BASE/api/v1$p" -H "X-Device-Id: $d"
  fi
}

check() { # desc expr_result
  if [ "$2" = "true" ]; then PASS=$((PASS+1)); echo "PASS  $1";
  else FAIL=$((FAIL+1)); echo "FAIL  $1"; fi
}

jget() { # json path (python one-liner)
  python3 -c "import sys,json;d=json.load(sys.stdin);print(eval(sys.argv[1]))" "$2" <<<"$1" 2>/dev/null
}

has_bytes() { # file ascii-token —— 二进制安全的子串判断（JPEG 帧含非 UTF-8 字节）
  python3 -c "import sys;print('true' if sys.argv[2].encode() in open(sys.argv[1],'rb').read() else 'false')" \
    "$1" "$2" 2>/dev/null
}

# 定位服务端二进制（共享 CARGO_TARGET_DIR 时 target/ 不在 server/ 下）。
resolve_bin() {
  local name="multi_run_logs_server" cand td
  for cand in "${SERVER_BIN:-}" "$SCRIPT_DIR/target/debug/$name" "$SCRIPT_DIR/target/release/$name"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then echo "$cand"; return 0; fi
  done
  td=$(cd "$SCRIPT_DIR" && cargo metadata --format-version 1 --no-deps 2>/dev/null \
    | python3 -c "import sys,json;print(json.load(sys.stdin)['target_directory'])" 2>/dev/null)
  for cand in "$td/debug/$name" "$td/release/$name"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then echo "$cand"; return 0; fi
  done
  (cd "$SCRIPT_DIR" && cargo build >"$TMP_DIR/build.log" 2>&1)
  for cand in "$td/debug/$name" "$td/release/$name"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then echo "$cand"; return 0; fi
  done
  return 1
}

mkdir -p "$TMP_DIR"

echo "== health =="
R=""
for _ in 1 2 3 4 5; do
  R=$(req GET /health)
  [ -n "$R" ] && break
  sleep 0.4
done
[ "$(jget "$R" "d.get('ok')")" = "True" ] && check "health ok" true || check "health ok ($R)" false

echo "== device upsert =="
R=$(req PUT "/devices/$DEV1" '{"name":"小明的手机"}')
check "put device1 returns name" "$([ "$(jget "$R" "d.get('name')")" = "小明的手机" ] && echo true || echo false)"
R=$(req PUT "/devices/$DEV2" '{"name":"小红的手机"}' "$DEV2")
check "put device2" "$([ "$(jget "$R" "d.get('device_id')")" = "$DEV2" ] && echo true || echo false)"
# upsert 同设备改名：name 更新、device_id 不变
R=$(req PUT "/devices/$DEV1" '{"name":"小明的新手机"}')
check "put device1 upsert rename" "$([ "$(jget "$R" "d.get('name')")" = "小明的新手机" ] && echo true || echo false)"

echo "== apps replace =="
R=$(req PUT "/devices/$DEV1/apps" '{"apps":[
  {"package_name":"com.a","label":"应用A","mode":"auto","enabled":true,"sort_order":1},
  {"package_name":"com.b","label":"应用B","mode":"manual","enabled":true,"sort_order":2},
  {"package_name":"com.c","label":"应用C","mode":"auto","enabled":false,"sort_order":3}]}')
check "put apps count=3" "$([ "$(jget "$R" "len(d.get('apps',[]))")" = "3" ] && echo true || echo false)"
R=$(req GET "/devices/$DEV1/apps")
check "get apps count=3" "$([ "$(jget "$R" "len(d.get('apps',[]))")" = "3" ] && echo true || echo false)"
check "app c disabled" "$([ "$(jget "$R" "[a['enabled'] for a in d['apps'] if a['package_name']=='com.c'][0]")" = "False" ] && echo true || echo false)"

echo "== sync merge =="
# 第一次上传：a=opened×2, b=opened×1
R=$(req POST "/devices/$DEV1/sync" "{\"date\":\"$TODAY\",\"records\":[
  {\"date\":\"$TODAY\",\"package_name\":\"com.a\",\"open_count\":2,\"first_open_at\":\"2026-01-01T09:00:00Z\",\"last_open_at\":\"2026-01-01T10:00:00Z\",\"status\":\"opened\",\"confirmed_at\":null},
  {\"date\":\"$TODAY\",\"package_name\":\"com.b\",\"open_count\":1,\"first_open_at\":\"2026-01-01T09:00:00Z\",\"last_open_at\":\"2026-01-01T09:00:00Z\",\"status\":\"opened\",\"confirmed_at\":null}]}")
check "sync ok" "$([ "$(jget "$R" "d.get('ok')")" = "True" ] && echo true || echo false)"

# manual 应用 b 被确认
R=$(req POST "/devices/$DEV1/sync" "{\"date\":\"$TODAY\",\"records\":[
  {\"date\":\"$TODAY\",\"package_name\":\"com.b\",\"open_count\":1,\"status\":\"confirmed\",\"confirmed_at\":\"2026-01-01T11:00:00Z\"}]}")
check "confirm sync ok" "$([ "$(jget "$R" "d.get('ok')")" = "True" ] && echo true || echo false)"

# 冲突：再次以 opened 上传 b，不得降级 confirmed；open_count 取大
R=$(req POST "/devices/$DEV1/sync" "{\"date\":\"$TODAY\",\"records\":[
  {\"date\":\"$TODAY\",\"package_name\":\"com.b\",\"open_count\":5,\"status\":\"opened\",\"last_open_at\":\"2026-01-01T12:00:00Z\"}]}")
check "re-sync opened ok" "$([ "$(jget "$R" "d.get('ok')")" = "True" ] && echo true || echo false)"

R=$(req GET "/devices/$DEV1/status?date=$TODAY")
B_STATUS=$(jget "$R" "[a['status'] for a in d['apps'] if a['package_name']=='com.b'][0]")
B_COUNT=$(jget "$R" "[a['open_count'] for a in d['apps'] if a['package_name']=='com.b'][0]")
check "b 仍为 confirmed（不被 opened 降级）" "$([ "$B_STATUS" = "confirmed" ] && echo true || echo false)"
check "b open_count 取较大=5" "$([ "$B_COUNT" = "5" ] && echo true || echo false)"
B_CONF=$(jget "$R" "[a['confirmed_at'] for a in d['apps'] if a['package_name']=='com.b'][0]")
check "b confirmed_at 保留" "$([ "$B_CONF" = "2026-01-01T11:00:00Z" ] && echo true || echo false)"

echo "== status 完成判定 =="
A_DONE=$(jget "$R" "[a['done'] for a in d['apps'] if a['package_name']=='com.a'][0]")
B_DONE=$(jget "$R" "[a['done'] for a in d['apps'] if a['package_name']=='com.b'][0]")
C_DONE=$(jget "$R" "[a['done'] for a in d['apps'] if a['package_name']=='com.c'][0]")
check "a auto+opened = done" "$([ "$A_DONE" = "True" ] && echo true || echo false)"
check "b manual+confirmed = done" "$([ "$B_DONE" = "True" ] && echo true || echo false)"
check "c auto+none = not done" "$([ "$C_DONE" = "False" ] && echo true || echo false)"
DONE=$(jget "$R" "d['done']"); TOTAL=$(jget "$R" "d['total']")
check "done/total = 2/2（disabled 不计）" "$([ "$DONE" = "2" ] && [ "$TOTAL" = "2" ] && echo true || echo false)"

echo "== manual opened 未完成用例 =="
req POST "/devices/$DEV2/sync" "{\"date\":\"$TODAY\",\"records\":[
  {\"date\":\"$TODAY\",\"package_name\":\"com.m\",\"open_count\":3,\"status\":\"opened\"}]}" "$DEV2" >/dev/null
req PUT "/devices/$DEV2/apps" '{"apps":[{"package_name":"com.m","label":"M","mode":"manual","enabled":true,"sort_order":1}]}' "$DEV2" >/dev/null
R=$(req GET "/devices/$DEV2/status?date=$TODAY" "" "$DEV2")
M_DONE=$(jget "$R" "[a['done'] for a in d['apps'] if a['package_name']=='com.m'][0]")
check "manual+opened = not done（需确认）" "$([ "$M_DONE" = "False" ] && echo true || echo false)"

echo "== devices list =="
R=$(req GET /devices)
check "devices 包含两台设备" "$(jget "$R" "('$DEV1' in [x['device_id'] for x in d['devices']]) and ('$DEV2' in [x['device_id'] for x in d['devices']])" | grep -q True && echo true || echo false)"
D1_TOTAL=$(jget "$R" "[x['total'] for x in d['devices'] if x['device_id']=='$DEV1'][0]")
check "device1 total=2(enabled)" "$([ "$D1_TOTAL" = "2" ] && echo true || echo false)"

echo "== summary =="
R=$(req GET "/summary?date=$TODAY")
check "summary 包含两台设备" "$(jget "$R" "('$DEV1' in [x['device_id'] for x in d['devices']]) and ('$DEV2' in [x['device_id'] for x in d['devices']])" | grep -q True && echo true || echo false)"
S1_APPS=$(jget "$R" "len([x for x in d['devices'] if x['device_id']=='$DEV1'][0]['apps'])")
check "summary dev1 apps=2(disabled 排除)" "$([ "$S1_APPS" = "2" ] && echo true || echo false)"

echo "== last_seen 更新 =="
R=$(req GET /devices)
SEEN=$(jget "$R" "[x['last_seen_at'] for x in d['devices'] if x['device_id']=='$DEV1'][0]")
check "last_seen_at 非空" "$([ -n "$SEEN" ] && [ "$SEEN" != "None" ] && echo true || echo false)"

echo "== 错误路径 =="
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X PUT "$BASE/api/v1/devices/nonexistent/apps" -H "X-Device-Id: x" -H 'Content-Type: application/json' -d '{"apps":[]}')
check "未注册设备 put apps = 404" "$([ "$CODE" = "404" ] && echo true || echo false)"
R=$(curl -s -X PUT "$BASE/api/v1/devices/nonexistent/apps" -H "X-Device-Id: x" -H 'Content-Type: application/json' -d '{"apps":[]}')
check "错误响应含 error 字段" "$([ "$(jget "$R" "'error' in d")" = "True" ] && echo true || echo false)"

# ===================== §6.5 远程指令 =====================

echo "== 远程指令：下发 =="
CODE=$(curl -s -o "$TMP_DIR/post.json" -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEV1/commands" \
  -H "X-Device-Id: $DEV1" -H 'Content-Type: application/json' -d '{"type":"launch","package_name":"com.b"}')
check "POST /commands = 201" "$([ "$CODE" = "201" ] && echo true || echo false)"
R=$(cat "$TMP_DIR/post.json")
CMD1=$(jget "$R" "d['id']")
check "指令字段 type/package_name" "$([ "$(jget "$R" "(d['type'],d['package_name'])")" = "('launch', 'com.b')" ] && echo true || echo false)"
check "初始 status=pending attempt=1" "$([ "$(jget "$R" "(d['status'],d['attempt'])")" = "('pending', 1)" ] && echo true || echo false)"
TTL=$(python3 -c "import sys,json,datetime as dt;d=json.load(sys.stdin);p=lambda s: dt.datetime.fromisoformat(s.replace('Z','+00:00'));print(int((p(d['expires_at'])-p(d['created_at'])).total_seconds()))" <<<"$R" 2>/dev/null)
check "expires_at = created_at + 300s" "$([ "$TTL" = "300" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEV1/commands" \
  -H "X-Device-Id: $DEV1" -H 'Content-Type: application/json' -d '{"type":"reboot"}')
check "非法 type = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEV1/commands" \
  -H "X-Device-Id: $DEV1" -H 'Content-Type: application/json' -d '{"type":"launch"}')
check "launch 缺 package_name = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/ghost-$RUN_ID/commands" \
  -H "X-Device-Id: ghost" -H 'Content-Type: application/json' -d '{"type":"home"}')
check "未注册设备下发 = 404" "$([ "$CODE" = "404" ] && echo true || echo false)"

echo "== 远程指令：pending_commands 透出 =="
R=$(req GET /devices)
check "GET /devices 含 pending_commands=1" "$([ "$(jget "$R" "[x['pending_commands'] for x in d['devices'] if x['device_id']=='$DEV1'][0]")" = "1" ] && echo true || echo false)"
R=$(req GET "/summary?date=$TODAY")
check "GET /summary 含 pending_commands=1" "$([ "$(jget "$R" "[x['pending_commands'] for x in d['devices'] if x['device_id']=='$DEV1'][0]")" = "1" ] && echo true || echo false)"

echo "== 远程指令：长轮询 =="
R=$(curl -s "$BASE/api/v1/devices/$DEV1/commands?after_id=0&wait=5&limit=20" -H "X-Device-Id: $DEV1")
check "长轮询立刻返回待投递指令 id=$CMD1" "$([ "$(jget "$R" "[c['id'] for c in d['commands']]")" = "[$CMD1]" ] && echo true || echo false)"
check "响应含 server_time" "$([ "$(jget "$R" "'server_time' in d")" = "True" ] && echo true || echo false)"
check "首投 attempt 仍为 1" "$([ "$(jget "$R" "d['commands'][0]['attempt']")" = "1" ] && echo true || echo false)"
R=$(curl -s "$BASE/api/v1/devices/$DEV1/commands?after_id=$CMD1&wait=1" -H "X-Device-Id: $DEV1")
check "after_id 过滤已投递指令" "$([ "$(jget "$R" "len(d['commands'])")" = "0" ] && echo true || echo false)"

echo "== 远程指令：长轮询被新指令唤醒 =="
curl -s -o "$TMP_DIR/poll.json" -w '%{time_total}' \
  "$BASE/api/v1/devices/$DEV1/commands?after_id=$CMD1&wait=25&limit=20" -H "X-Device-Id: $DEV1" \
  > "$TMP_DIR/poll.time" 2>/dev/null &
POLL_PID=$!
sleep 1.5
CMD2=$(jget "$(req POST "/devices/$DEV1/commands" '{"type":"home"}')" "d['id']")
wait $POLL_PID
WAITED=$(cat "$TMP_DIR/poll.time" 2>/dev/null)
R=$(cat "$TMP_DIR/poll.json")
check "长轮询在 ${WAITED}s 内被唤醒（wait=25 未耗尽）" "$(python3 -c "print('true' if float('$WAITED') < 10 else 'false')" 2>/dev/null)"
check "唤醒后返回新指令 id=$CMD2" "$([ "$(jget "$R" "[c['id'] for c in d['commands']]")" = "[$CMD2]" ] && echo true || echo false)"

echo "== 远程指令：ack 状态机 =="
R=$(req POST "/devices/$DEV1/commands/$CMD1/ack" '{"status":"accepted"}')
check "pending → accepted" "$([ "$(jget "$R" "(d['changed'],d['command']['status'])")" = "(True, 'accepted')" ] && echo true || echo false)"
R=$(req POST "/devices/$DEV1/commands/$CMD1/ack" '{"status":"done","detail":"launched","evidence":"ev-1"}')
check "accepted → done（带 detail/evidence）" "$([ "$(jget "$R" "(d['command']['status'],d['command']['detail'],d['command']['evidence'])")" = "('done', 'launched', 'ev-1')" ] && echo true || echo false)"
R=$(req POST "/devices/$DEV1/commands/$CMD1/ack" '{"status":"failed"}')
check "重复 ack 幂等：终态不变 done" "$([ "$(jget "$R" "(d['duplicate'],d['command']['status'])")" = "(True, 'done')" ] && echo true || echo false)"
check "重复 ack：attempt+1" "$([ "$(jget "$R" "d['command']['attempt']")" = "2" ] && echo true || echo false)"
R=$(req POST "/devices/$DEV1/commands/$CMD1/ack" '{"status":"accepted"}')
check "终态不会被回退到 accepted" "$([ "$(jget "$R" "d['command']['status']")" = "done" ] && echo true || echo false)"
R=$(req POST "/devices/$DEV1/commands/$CMD2/ack" '{"status":"skipped","detail":"device_locked"}')
check "锁屏门禁 ack skipped" "$([ "$(jget "$R" "(d['command']['status'],d['command']['detail'])")" = "('skipped', 'device_locked')" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEV1/commands/999999/ack" \
  -H "X-Device-Id: $DEV1" -H 'Content-Type: application/json' -d '{"status":"done"}')
check "ack 不存在的指令 = 404" "$([ "$CODE" = "404" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEV1/commands/$CMD1/ack" \
  -H "X-Device-Id: $DEV1" -H 'Content-Type: application/json' -d '{"status":"whatever"}')
check "ack 非法 status = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEV2/commands/$CMD1/ack" \
  -H "X-Device-Id: $DEV2" -H 'Content-Type: application/json' -d '{"status":"done"}')
check "跨设备 ack = 404" "$([ "$CODE" = "404" ] && echo true || echo false)"

echo "== 远程指令：历史查询 =="
R=$(req GET "/devices/$DEV1/commands?state=done&limit=10")
check "?state=done 命中 1 条" "$([ "$(jget "$R" "[c['id'] for c in d['commands']]")" = "[$CMD1]" ] && echo true || echo false)"
R=$(req GET "/devices/$DEV1/commands?state=skipped&limit=10")
check "?state=skipped 命中 1 条" "$([ "$(jget "$R" "[c['id'] for c in d['commands']]")" = "[$CMD2]" ] && echo true || echo false)"
R=$(req GET "/devices/$DEV1/commands?state=expired&limit=10")
check "?state=expired 无记录" "$([ "$(jget "$R" "len(d['commands'])")" = "0" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/v1/devices/$DEV1/commands?state=bogus" -H "X-Device-Id: $DEV1")
check "?state=bogus = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
R=$(req GET "/devices/$DEV1/commands?limit=10")
check "不带参数查全部（倒序）" "$([ "$(jget "$R" "sorted(c['id'] for c in d['commands'])")" = "[$CMD1, $CMD2]" ] && echo true || echo false)"
R=$(req GET /devices)
check "指令清空后 pending_commands=0" "$([ "$(jget "$R" "[x['pending_commands'] for x in d['devices'] if x['device_id']=='$DEV1'][0]")" = "0" ] && echo true || echo false)"

echo "== 远程标记 remote_triggered =="
R=$(req POST "/devices/$DEV1/sync" "{\"date\":\"$TODAY\",\"records\":[
  {\"package_name\":\"com.a\",\"open_count\":3,\"status\":\"opened\",\"remote_triggered\":true}]}")
check "sync 接受 remote_triggered" "$([ "$(jget "$R" "d.get('ok')")" = "True" ] && echo true || echo false)"
R=$(req GET "/devices/$DEV1/status?date=$TODAY")
check "status 透出 remote_triggered=true" "$([ "$(jget "$R" "[a['remote_triggered'] for a in d['apps'] if a['package_name']=='com.a'][0]")" = "True" ] && echo true || echo false)"
# 再传一次不带 remote_triggered 的记录：远程标记不应被清掉
req POST "/devices/$DEV1/sync" "{\"date\":\"$TODAY\",\"records\":[
  {\"package_name\":\"com.a\",\"open_count\":4,\"status\":\"opened\"}]}" >/dev/null
R=$(req GET "/devices/$DEV1/status?date=$TODAY")
check "remote_triggered 不被普通 sync 覆盖" "$([ "$(jget "$R" "[a['remote_triggered'] for a in d['apps'] if a['package_name']=='com.a'][0]")" = "True" ] && echo true || echo false)"
R=$(req GET "/summary?date=$TODAY")
check "summary 透出 remote_triggered" "$([ "$(jget "$R" "[a['remote_triggered'] for x in d['devices'] if x['device_id']=='$DEV1' for a in x['apps'] if a['package_name']=='com.a']")" = "[True]" ] && echo true || echo false)"

echo "== last_seen 节流（长轮询 ≤1 次/60s） =="
seen_of() { local dev="$1"; jget "$(curl -s "$BASE/api/v1/devices")" "[x['last_seen_at'] for x in d['devices'] if x['device_id']=='$dev'][0]"; }
curl -s -o /dev/null "$BASE/api/v1/devices/$DEV1/commands?after_id=$CMD2&wait=1" -H "X-Device-Id: $DEV1"
SEEN1=$(seen_of "$DEV1")
curl -s -o /dev/null "$BASE/api/v1/devices/$DEV1/commands?after_id=$CMD2&wait=1" -H "X-Device-Id: $DEV1"
SEEN2=$(seen_of "$DEV1")
check "第二次长轮询不写 last_seen_at" "$([ "$SEEN1" = "$SEEN2" ] && echo true || echo false)"
req PUT "/devices/$DEV1" '{"name":"小明的新手机"}' >/dev/null
SEEN3=$(seen_of "$DEV1")
check "非长轮询请求照常写 last_seen_at" "$([ "$SEEN3" != "$SEEN2" ] && echo true || echo false)"

echo "== 控制台 /console =="
CODE=$(curl -s -o "$TMP_DIR/console.html" -w '%{http_code}' "$BASE/console")
check "GET /console = 200" "$([ "$CODE" = "200" ] && echo true || echo false)"
check "console 含远程打开按钮" "$(grep -q '远程打开' "$TMP_DIR/console.html" && echo true || echo false)"
check "console 轮询指令状态" "$(grep -q 'commands?limit=' "$TMP_DIR/console.html" && echo true || echo false)"
check "console 无外部资源引用" "$(grep -qE 'src="https?:|href="https?:|cdn\.' "$TMP_DIR/console.html" && echo false || echo true)"
check "console 已注入 token 变量" "$(grep -qE 'const ADMIN_TOKEN = (""|"[^"]+");' "$TMP_DIR/console.html" && echo true || echo false)"
check "console 占位符已全部替换" "$(grep -q '__CONSOLE_TOKEN__' "$TMP_DIR/console.html" && echo false || echo true)"

# ===================== §6.6 实时远控 =====================

DEV3="dev-cccc-$RUN_ID"   # 指令类型/参数校验用
DEVF="dev-ffff-$RUN_ID"   # 帧中继用
DEVS="dev-ssss-$RUN_ID"   # stream 订阅后推帧用
DEVM="dev-mmmm-$RUN_ID"   # meta 往返用
req PUT "/devices/$DEV3" '{"name":"实时机"}' >/dev/null
req PUT "/devices/$DEVF" '{"name":"推流机"}' >/dev/null
req PUT "/devices/$DEVM" '{"name":"meta机"}' >/dev/null

post_cmd() { # device body
  curl -s -X POST "$BASE/api/v1/devices/$1/commands" -H "X-Device-Id: $1" \
    -H 'Content-Type: application/json' -d "$2"
}
cmd_code() { # device body
  curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$1/commands" \
    -H "X-Device-Id: $1" -H 'Content-Type: application/json' -d "$2"
}

echo "== §6.6 指令：类型白名单 + 参数透传 =="
R=$(post_cmd "$DEV3" '{"type":"tap","x":120,"y":640}')
check "tap = 201" "$([ "$(jget "$R" "(d['type'],d['status'])")" = "('tap', 'pending')" ] && echo true || echo false)"
check "tap 参数 x/y 原样透传" "$([ "$(jget "$R" "(d['args']['x'],d['args']['y'])")" = "(120, 640)" ] && echo true || echo false)"
TAP_ID=$(jget "$R" "d['id']")
R=$(post_cmd "$DEV3" '{"type":"swipe","x1":10,"y1":20,"x2":110,"y2":220,"duration_ms":350}')
check "swipe = 201 且四点+duration 透传" "$([ "$(jget "$R" "(d['args']['x1'],d['args']['y1'],d['args']['x2'],d['args']['y2'],d['args']['duration_ms'])")" = "(10, 20, 110, 220, 350)" ] && echo true || echo false)"
for k in back home recents; do
  R=$(post_cmd "$DEV3" "{\"type\":\"key\",\"key\":\"$k\"}")
  check "key=$k = 201 且 key 透传" "$([ "$(jget "$R" "d['args']['key']")" = "$k" ] && echo true || echo false)"
done
R=$(post_cmd "$DEV3" '{"type":"view_start"}')
check "view_start = 201 且无参数" "$([ "$(jget "$R" "(d['type'],d['args'])")" = "('view_start', {})" ] && echo true || echo false)"
R=$(post_cmd "$DEV3" '{"type":"view_stop"}')
check "view_stop = 201 且无参数" "$([ "$(jget "$R" "(d['type'],d['args'])")" = "('view_stop', {})" ] && echo true || echo false)"
R=$(post_cmd "$DEV3" '{"type":"tap","x":5,"y":6,"note":"透传未知字段"}')
check "未知参数一并原样透传" "$([ "$(jget "$R" "(d['args']['x'],d['args']['note'])")" = "(5, '透传未知字段')" ] && echo true || echo false)"
# Flutter 主控端 commandRequestBody：args 嵌套 + 平铺，两种形状都要归一到 args
R=$(post_cmd "$DEV3" '{"type":"tap","args":{"x":88,"y":99},"x":88,"y":99}')
check "args 嵌套+平铺（Flutter 客户端形状）归一透传" "$([ "$(jget "$R" "(d['args']['x'],d['args']['y'])")" = "(88, 99)" ] && echo true || echo false)"
R=$(post_cmd "$DEV3" '{"type":"swipe","args":{"x1":1,"y1":2,"x2":3,"y2":4,"duration_ms":250}}')
check "args 嵌套 swipe 也通过校验并透传" "$([ "$(jget "$R" "d['args']['duration_ms']")" = "250" ] && echo true || echo false)"
CODE=$(cmd_code "$DEV3" '{"type":"tap","args":{"x":"bad","y":1}}')
check "args 嵌套里的非法参数同样 = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
R=$(post_cmd "$DEV3" '{"type":"home"}')
check "home 仍受支持（§6.5 兼容）" "$([ "$(jget "$R" "d['type']")" = "home" ] && echo true || echo false)"

echo "== §6.6 指令：非法 type/参数 = 400 =="
check "未知 type = 400" "$([ "$(cmd_code "$DEV3" '{"type":"screen_capture"}')" = "400" ] && echo true || echo false)"
check "type 大小写不匹配 = 400" "$([ "$(cmd_code "$DEV3" '{"type":"TAP","x":1,"y":2}')" = "400" ] && echo true || echo false)"
check "缺 type = 400" "$([ "$(cmd_code "$DEV3" '{"x":1,"y":2}')" = "400" ] && echo true || echo false)"
check "tap 缺 y = 400" "$([ "$(cmd_code "$DEV3" '{"type":"tap","x":1}')" = "400" ] && echo true || echo false)"
check "tap 缺 x = 400" "$([ "$(cmd_code "$DEV3" '{"type":"tap","y":1}')" = "400" ] && echo true || echo false)"
check "tap x 非数值 = 400" "$([ "$(cmd_code "$DEV3" '{"type":"tap","x":"12","y":2}')" = "400" ] && echo true || echo false)"
check "tap y 为 null = 400" "$([ "$(cmd_code "$DEV3" '{"type":"tap","x":1,"y":null}')" = "400" ] && echo true || echo false)"
check "swipe 缺 duration_ms = 400" "$([ "$(cmd_code "$DEV3" '{"type":"swipe","x1":1,"y1":2,"x2":3,"y2":4}')" = "400" ] && echo true || echo false)"
check "swipe 缺坐标 = 400" "$([ "$(cmd_code "$DEV3" '{"type":"swipe","x1":1,"duration_ms":100}')" = "400" ] && echo true || echo false)"
check "swipe duration 非数值 = 400" "$([ "$(cmd_code "$DEV3" '{"type":"swipe","x1":1,"y1":2,"x2":3,"y2":4,"duration_ms":"快"}')" = "400" ] && echo true || echo false)"
check "key 缺 key = 400" "$([ "$(cmd_code "$DEV3" '{"type":"key"}')" = "400" ] && echo true || echo false)"
check "key 非法枚举 = 400" "$([ "$(cmd_code "$DEV3" '{"type":"key","key":"power"}')" = "400" ] && echo true || echo false)"
check "key 非字符串 = 400" "$([ "$(cmd_code "$DEV3" '{"type":"key","key":7}')" = "400" ] && echo true || echo false)"
check "launch 缺 package_name = 400（仍必填）" "$([ "$(cmd_code "$DEV3" '{"type":"launch"}')" = "400" ] && echo true || echo false)"
check "非法参数不产生指令（仍为 0 条 pending tap 之外）" "$( [ "$(jget "$(req GET "/devices/$DEV3/commands?state=pending&limit=50")" "len([c for c in d['commands'] if c['type'] in ('TAP','screen_capture')])")" = "0" ] && echo true || echo false)"

echo "== §6.6 指令：长轮询透传给被控端 =="
R=$(curl -s "$BASE/api/v1/devices/$DEV3/commands?after_id=0&limit=20" -H "X-Device-Id: $DEV3")
check "长轮询拉到 tap 指令" "$([ "$(jget "$R" "[c['type'] for c in d['commands'] if c['id']==$TAP_ID]")" = "['tap']" ] && echo true || echo false)"
check "长轮询带回 tap 参数" "$([ "$(jget "$R" "[(c['args']['x'],c['args']['y']) for c in d['commands'] if c['id']==$TAP_ID]")" = "[(120, 640)]" ] && echo true || echo false)"
R=$(post_cmd "$DEV3" '{"type":"key","key":"back"}')
KID=$(jget "$R" "d['id']")
curl -s -o /dev/null -X POST "$BASE/api/v1/devices/$DEV3/commands/$KID/ack" -H 'Content-Type: application/json' -d '{"status":"done"}'
R=$(req GET "/devices/$DEV3/commands?limit=3")
check "key 指令 ack 后状态为 done" "$([ "$(jget "$R" "[c['status'] for c in d['commands'] if c['id']==$KID]")" = "['done']" ] && echo true || echo false)"

echo "== §6.6 帧中继 =="
# 造两份带可识别内容的 JPEG（SOI/EOI 标记 + 载荷），用于字节级比对。
printf '\xff\xd8\xff\xe0MRLFRAME-%s-AAA\xff\xd9' "$RUN_ID" > "$TMP_DIR/frame_a.jpg"
printf '\xff\xd8\xff\xe0MRLFRAME-%s-BBB\xff\xd9' "$RUN_ID" > "$TMP_DIR/frame_b.jpg"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/v1/devices/$DEVF/frame" -H "X-Device-Id: $DEVF")
check "无帧时 GET /frame = 204" "$([ "$CODE" = "204" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVF/frames" \
  -H "X-Device-Id: $DEVF" -H 'Content-Type: image/jpeg' --data-binary '')
check "POST /frames 空 body = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVF/frames?w=720&h=1600" -H "X-Device-Id: $DEVF" \
  -H 'Content-Type: image/jpeg' --data-binary @"$TMP_DIR/frame_a.jpg")
check "POST /frames = 200 并回显字节数/分辨率" "$([ "$(jget "$R" "(d['ok'],d['w'],d['h'])")" = "(True, 720, 1600)" ] \
  && [ "$(jget "$R" "d['bytes']")" = "$(wc -c < "$TMP_DIR/frame_a.jpg" | tr -d ' ')" ] && echo true || echo false)"
CODE=$(curl -s -o "$TMP_DIR/frame_get.jpg" -w '%{http_code}' -D "$TMP_DIR/frame_get.h" "$BASE/api/v1/devices/$DEVF/frame" -H "X-Device-Id: $DEVF")
check "GET /frame = 200 且 Content-Type image/jpeg" "$([ "$CODE" = "200" ] && grep -qi '^content-type: image/jpeg' "$TMP_DIR/frame_get.h" && echo true || echo false)"
check "GET /frame 字节与推入的帧完全一致" "$(cmp -s "$TMP_DIR/frame_a.jpg" "$TMP_DIR/frame_get.jpg" && echo true || echo false)"
check "GET /frame 响应头带逻辑分辨率" "$(grep -qi '^x-frame-w: 720' "$TMP_DIR/frame_get.h" && grep -qi '^x-frame-h: 1600' "$TMP_DIR/frame_get.h" && echo true || echo false)"
# 只留最新一帧
curl -s -o /dev/null -X POST "$BASE/api/v1/devices/$DEVF/frames?w=720&h=1600" -H "X-Device-Id: $DEVF" \
  -H 'Content-Type: image/jpeg' --data-binary @"$TMP_DIR/frame_b.jpg"
curl -s -o "$TMP_DIR/frame_latest.jpg" "$BASE/api/v1/devices/$DEVF/frame" -H "X-Device-Id: $DEVF"
check "再推一帧后 GET /frame 返回最新帧" "$(cmp -s "$TMP_DIR/frame_b.jpg" "$TMP_DIR/frame_latest.jpg" && echo true || echo false)"

echo "== §6.6 MJPEG 流 =="
curl -s -D "$TMP_DIR/stream.h" -o "$TMP_DIR/stream.bin" --max-time 10 \
  "$BASE/api/v1/devices/$DEVF/frames/stream?timeout=2" -H "X-Device-Id: $DEVF"
check "stream 响应 = multipart/x-mixed-replace" "$(grep -qi '^content-type: multipart/x-mixed-replace' "$TMP_DIR/stream.h" && echo true || echo false)"
check "stream 首帧即最新帧" "$(has_bytes "$TMP_DIR/stream.bin" "MRLFRAME-$RUN_ID-BBB")"
check "stream 分片含 boundary 与 Content-Type: image/jpeg" "$(grep -aq -- '--mrlframeboundary' "$TMP_DIR/stream.bin" \
  && grep -aq 'Content-Type: image/jpeg' "$TMP_DIR/stream.bin" && echo true || echo false)"
check "stream 以结束边界收尾" "$(tail -c 32 "$TMP_DIR/stream.bin" | grep -aq -- '--mrlframeboundary--' && echo true || echo false)"
check "stream 首帧字节与 GET /frame 一致" "$(has_bytes "$TMP_DIR/frame_latest.jpg" "MRLFRAME-$RUN_ID-BBB")"
# 订阅后才推帧：验证订阅者被唤醒（该设备订阅前无任何帧）
curl -s -o "$TMP_DIR/stream2.bin" --max-time 10 "$BASE/api/v1/devices/$DEVS/frames/stream?timeout=4" -H "X-Device-Id: $DEVS" &
SPID=$!
sleep 1.2
curl -s -o /dev/null -X POST "$BASE/api/v1/devices/$DEVS/frames?w=720&h=1600" -H "X-Device-Id: $DEVS" \
  -H 'Content-Type: image/jpeg' --data-binary @"$TMP_DIR/frame_b.jpg"
wait $SPID
check "订阅者被新帧唤醒并收到该帧" "$(has_bytes "$TMP_DIR/stream2.bin" "MRLFRAME-$RUN_ID-BBB")"
# 无帧设备的流只发结束边界，不会编造帧
curl -s -o "$TMP_DIR/stream3.bin" --max-time 6 "$BASE/api/v1/devices/dev-none-$RUN_ID/frames/stream?timeout=1" &
SPID=$!
wait $SPID
check "无帧设备流为空（只有结束边界）" "$([ "$(wc -c < "$TMP_DIR/stream3.bin" | tr -d ' ')" = "22" ] && echo true || echo false)"
# 订阅者中途断开，中继不应被卡住
curl -s -o /dev/null --max-time 30 "$BASE/api/v1/devices/$DEVF/frames/stream" -H "X-Device-Id: $DEVF" &
SPID=$!
sleep 0.4
kill $SPID 2>/dev/null
wait $SPID 2>/dev/null
sleep 0.3
CODE=$(curl -s -o "$TMP_DIR/frame_after_abort.jpg" -w '%{http_code}' "$BASE/api/v1/devices/$DEVF/frame" -H "X-Device-Id: $DEVF")
check "订阅者断开后仍能取最新帧" "$([ "$CODE" = "200" ] && cmp -s "$TMP_DIR/frame_b.jpg" "$TMP_DIR/frame_after_abort.jpg" && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVF/frames" -H "X-Device-Id: $DEVF" \
  -H 'Content-Type: image/jpeg' --data-binary @"$TMP_DIR/frame_a.jpg")
check "订阅者断开后仍能继续推帧" "$([ "$CODE" = "200" ] && echo true || echo false)"

echo "== §6.6 帧中继不入库（不写 SQLite） =="
req PUT "/devices/$DEVF" '{"name":"推流机"}' >/dev/null
SEEN_A=$(seen_of "$DEVF")
curl -s -o /dev/null -X POST "$BASE/api/v1/devices/$DEVF/frames" -H "X-Device-Id: $DEVF" \
  -H 'Content-Type: image/jpeg' --data-binary @"$TMP_DIR/frame_b.jpg"
SEEN_B=$(seen_of "$DEVF")
check "推帧不写 devices.last_seen_at（节流/不落库）" "$([ "$SEEN_A" = "$SEEN_B" ] && echo true || echo false)"

echo "== §6.6 meta =="
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM")
check "未上报 meta = 404" "$([ "$CODE" = "404" ] && echo true || echo false)"
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM" -H 'Content-Type: application/json' \
  -d '{"screen_w":1080,"screen_h":2400,"accessibility":true,"capture":false}')
check "POST meta 回显分辨率与能力位" "$([ "$(jget "$R" "(d['meta']['screen_w'],d['meta']['screen_h'],d['meta']['accessibility'],d['meta']['capture'])")" = "(1080, 2400, True, False)" ] && echo true || echo false)"
R=$(curl -s "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM")
check "GET meta 往返一致" "$([ "$(jget "$R" "(d['screen_w'],d['screen_h'],d['accessibility'],d['capture'])")" = "(1080, 2400, True, False)" ] && echo true || echo false)"
check "GET meta 带 device_id 与 updated_at" "$([ "$(jget "$R" "(d['device_id'],d['updated_at'] is not None)")" = "('$DEVM', True)" ] && echo true || echo false)"
curl -s -o /dev/null -X POST "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM" -H 'Content-Type: application/json' \
  -d '{"screen_w":720,"screen_h":1600,"accessibility":false,"capture":true}'
R=$(curl -s "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM")
check "meta 可被后续上报覆盖" "$([ "$(jget "$R" "(d['screen_w'],d['screen_h'],d['accessibility'],d['capture'])")" = "(720, 1600, False, True)" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVM/meta" -H 'Content-Type: application/json' -d '{"screen_w":"wide"}')
check "meta 分辨率非数值 = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVM/meta" -H 'Content-Type: application/json' -d '{"screen_h":-1}')
check "meta 分辨率非正数 = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVM/meta" -H 'Content-Type: application/json' -d '{"accessibility":"yes"}')
check "meta 能力位非布尔 = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"

echo "== §6.6 /view 实时控制页 =="
CODE=$(curl -s -o "$TMP_DIR/view.html" -w '%{http_code}' "$BASE/view?id=$DEVF")
check "GET /view?id= = 200" "$([ "$CODE" = "200" ] && echo true || echo false)"
check "/view 注入设备 id" "$(grep -qE "const DEVICE_ID = \"$DEVF\";" "$TMP_DIR/view.html" && echo true || echo false)"
check "/view 注入 token 变量" "$(grep -qE 'const ADMIN_TOKEN = (""|"[^"]+");' "$TMP_DIR/view.html" && echo true || echo false)"
check "/view 占位符已全部替换" "$(grep -q '__VIEW_DEVICE_ID__\|__CONSOLE_TOKEN__' "$TMP_DIR/view.html" && echo false || echo true)"
check "/view 内嵌 MJPEG 流地址（无外部资源）" "$(grep -q 'frames/stream' "$TMP_DIR/view.html" \
  && grep -qE 'src="https?:|href="https?:|cdn\.' "$TMP_DIR/view.html" && echo false || echo true)"
check "/view token 带进流 URL query" "$(grep -q "'?token=' + encodeURIComponent(ADMIN_TOKEN)" "$TMP_DIR/view.html" && echo true || echo false)"
# 注意：模式里不要出现 "{a, b}"（bash 3.2 会在 check "$(...)" 里把它按逗号分词），故拆成无花括号的子串。
check "/view 点击/拖拽换算坐标后发 tap/swipe" "$(grep -qF "await send('tap'" "$TMP_DIR/view.html" \
  && grep -qF "await send('swipe'" "$TMP_DIR/view.html" \
  && grep -qF 'x2: r.x, y2: r.y, duration_ms' "$TMP_DIR/view.html" \
  && grep -qF 'meta.screen_w' "$TMP_DIR/view.html" && echo true || echo false)"
check "/view 工具条：返回/主页/最近 + 开始/停止投屏" "$(grep -q "'key', {key: 'back'}" "$TMP_DIR/view.html" \
  && grep -q "'key', {key: 'home'}" "$TMP_DIR/view.html" && grep -q "'key', {key: 'recents'}" "$TMP_DIR/view.html" \
  && grep -q "'view_start'" "$TMP_DIR/view.html" && grep -q "'view_stop'" "$TMP_DIR/view.html" && echo true || echo false)"
check "/view 轮询 meta 显示分辨率/无障碍/投屏" "$(grep -q "'/meta'" "$TMP_DIR/view.html" \
  && grep -q 'screen_w' "$TMP_DIR/view.html" && grep -q 'accessibility' "$TMP_DIR/view.html" \
  && grep -q 'capture' "$TMP_DIR/view.html" && echo true || echo false)"
check "/view 所有请求（含 GET /meta、/frame）都带 admin token" "$(grep -qF 'opt.headers = authHeaders(opt.headers)' "$TMP_DIR/view.html" \
  && grep -qF "headers: authHeaders()" "$TMP_DIR/view.html" \
  && grep -qF "'X-Admin-Token'" "$TMP_DIR/view.html" && echo true || echo false)"
check "/view 轮询指令 ack 结果角标" "$(grep -q "commands?limit=1" "$TMP_DIR/view.html" && grep -q 'showAck' "$TMP_DIR/view.html" && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/v1/view?id=$DEVF")
check "GET /api/v1/view 别名路由 = 200" "$([ "$CODE" = "200" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/view")
check "GET /view 无 id 仍返回页面（提示用法）" "$([ "$CODE" = "200" ] && echo true || echo false)"
check "console 每设备含实时控制入口" "$(grep -q '实时控制' "$TMP_DIR/console.html" \
  && grep -q "'/view' + qs" "$TMP_DIR/console.html" && echo true || echo false)"

echo "== §6.7 快速远控原语：macro / ui_dump / /ui / cancel_pending / meta 扩展 =="
DEVU="dev-uuuu-$RUN_ID"
DEVX="dev-xxxx-$RUN_ID"
req PUT "/devices/$DEVU" '{"name":"快速远控机"}' >/dev/null
req PUT "/devices/$DEVX" '{"name":"刹车机"}' >/dev/null

# macro 合法下发与长轮询透传
R=$(post_cmd "$DEVU" '{"type":"macro","expect_package":"com.target.app","abort_on_window_change":true,"steps":[{"type":"tap","x":100,"y":200,"delay_ms":50},{"type":"wait","ms":100},{"type":"swipe","x1":10,"y1":20,"x2":30,"y2":40,"duration_ms":200},{"type":"key","key":"back"}]}')
MACRO_ID=$(jget "$R" "d['id']")
check "macro = 201 且 steps/守护字段透传" "$([ "$(jget "$R" "(d['type'],len(d['args']['steps']),d['args']['expect_package'],d['args']['abort_on_window_change'])")" = "('macro', 4, 'com.target.app', True)" ] && echo true || echo false)"

# ui_dump 下发
R=$(post_cmd "$DEVU" '{"type":"ui_dump"}')
UIDUMP_ID=$(jget "$R" "d['id']")
check "ui_dump = 201" "$([ "$(jget "$R" "(d['type'],d['args'])")" = "('ui_dump', {})" ] && echo true || echo false)"

# 长轮询拉取 macro + ui_dump
R=$(curl -s "$BASE/api/v1/devices/$DEVU/commands?after_id=0&wait=2&limit=20" -H "X-Device-Id: $DEVU")
check "长轮询同时拉到 macro 与 ui_dump" "$([ "$(jget "$R" "[c['id'] for c in d['commands']]")" = "[$MACRO_ID, $UIDUMP_ID]" ] && echo true || echo false)"
check "长轮询保留 macro steps 内容" "$([ "$(jget "$R" "[c['args']['steps'][0]['type'] for c in d['commands'] if c['id']==$MACRO_ID]")" = "['tap']" ] && echo true || echo false)"

# macro 非法参数校验
check "macro 缺 steps = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro"}')" = "400" ] && echo true || echo false)"
check "macro 空 steps = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro","steps":[]}')" = "400" ] && echo true || echo false)"
TOO_MANY=$(python3 -c 'import json; print(json.dumps({"type":"macro","steps":[{"type":"wait","ms":10}]*26}))')
check "macro 超 25 步 = 400" "$([ "$(cmd_code "$DEVU" "$TOO_MANY")" = "400" ] && echo true || echo false)"
check "macro 步类型非法(launch) = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro","steps":[{"type":"launch","package_name":"com.a"}]}')" = "400" ] && echo true || echo false)"
check "macro wait 缺 ms = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro","steps":[{"type":"wait"}]}')" = "400" ] && echo true || echo false)"
check "macro wait 负 ms = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro","steps":[{"type":"wait","ms":-5}]}')" = "400" ] && echo true || echo false)"
check "macro tap 缺 y = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro","steps":[{"type":"tap","x":10}]}')" = "400" ] && echo true || echo false)"
check "macro key 非法枚举 = 400" "$([ "$(cmd_code "$DEVU" '{"type":"macro","steps":[{"type":"key","key":"power"}]}')" = "400" ] && echo true || echo false)"

# /ui 内存树中继
CODE=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/api/v1/devices/$DEVU/ui" -H "X-Device-Id: $DEVU")
check "未上报 ui = 404" "$([ "$CODE" = "404" ] && echo true || echo false)"
CODE=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVU/ui" -H "X-Device-Id: $DEVU" -H 'Content-Type: application/json' -d '[1,2,3]')
check "POST /ui 非对象 = 400" "$([ "$CODE" = "400" ] && echo true || echo false)"
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVU/ui" -H "X-Device-Id: $DEVU" -H 'Content-Type: application/json' \
  -d '{"package_name":"com.target.app","window_seq":7,"nodes":[{"text":"签到","clickable":true,"bounds":[10,20,300,120]}]}')
UI_SEQ1=$(jget "$R" "d['seq']")
check "POST /ui = 200 且返回递增 seq" "$([ "$(jget "$R" "d['ok']")" = "True" ] && [ "$UI_SEQ1" -ge 1 ] && echo true || echo false)"
R=$(curl -s "$BASE/api/v1/devices/$DEVU/ui" -H "X-Device-Id: $DEVU")
check "GET /ui 往返一致且带 device_id/seq/updated_at" "$([ "$(jget "$R" "(d['device_id'],d['seq'],d['package_name'],d['window_seq'],len(d['nodes']),d['updated_at'] is not None)")" = "('$DEVU', $UI_SEQ1, 'com.target.app', 7, 1, True)" ] && echo true || echo false)"
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVU/ui" -H "X-Device-Id: $DEVU" -H 'Content-Type: application/json' -d '{"package_name":"com.target.app","window_seq":8,"nodes":[]}')
UI_SEQ2=$(jget "$R" "d['seq']")
check "再次 POST /ui seq 递增" "$([ "$UI_SEQ2" -gt "$UI_SEQ1" ] && echo true || echo false)"

# cancel_pending 安全刹车
C_PEND=$(jget "$(post_cmd "$DEVX" '{"type":"tap","x":1,"y":2}')" "d['id']")
C_ACC=$(jget "$(post_cmd "$DEVX" '{"type":"tap","x":3,"y":4}')" "d['id']")
C_DONE=$(jget "$(post_cmd "$DEVX" '{"type":"home"}')" "d['id']")
req POST "/devices/$DEVX/commands/$C_ACC/ack" '{"status":"accepted"}' "$DEVX" >/dev/null
req POST "/devices/$DEVX/commands/$C_DONE/ack" '{"status":"done"}' "$DEVX" >/dev/null
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVX/commands/cancel_pending" -H "X-Device-Id: $DEVX")
check "cancel_pending 取消 pending+accepted=2 条" "$([ "$(jget "$R" "(d['ok'],d['cancelled'])")" = "(True, 2)" ] && echo true || echo false)"
R=$(req GET "/devices/$DEVX/commands?limit=10" "" "$DEVX")
check "cancel_pending 后两条置 skipped+cancelled_by_guardrail 且 done 不变" "$([ "$(jget "$R" "sorted((c['id'],c['status'],c['detail']) for c in d['commands'])")" = "[($C_PEND, 'skipped', 'cancelled_by_guardrail'), ($C_ACC, 'skipped', 'cancelled_by_guardrail'), ($C_DONE, 'done', None)]" ] && echo true || echo false)"
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVX/commands/cancel_pending" -H "X-Device-Id: $DEVX")
check "再次 cancel_pending 返回 cancelled=0" "$([ "$(jget "$R" "d['cancelled']")" = "0" ] && echo true || echo false)"

# meta 扩展可选字段
R=$(curl -s -X POST "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM" -H 'Content-Type: application/json' \
  -d '{"screen_w":1080,"screen_h":2400,"accessibility":true,"capture":true,"active_package":"com.demo","window_seq":12,"capabilities":["macro","ui_dump"]}')
check "POST meta 保留 active_package/window_seq/capabilities" "$([ "$(jget "$R" "(d['meta']['active_package'],d['meta']['window_seq'],d['meta']['capabilities'])")" = "('com.demo', 12, ['macro', 'ui_dump'])" ] && echo true || echo false)"
R=$(curl -s "$BASE/api/v1/devices/$DEVM/meta" -H "X-Device-Id: $DEVM")
check "GET meta 读回扩展字段" "$([ "$(jget "$R" "(d['active_package'],d['window_seq'],d['capabilities'])")" = "('com.demo', 12, ['macro', 'ui_dump'])" ] && echo true || echo false)"
check "meta active_package 非字符串 = 400" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVM/meta" -H 'Content-Type: application/json' -d '{"active_package":123}')" = "400" ] && echo true || echo false)"
check "meta capabilities 非字符串数组 = 400" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$BASE/api/v1/devices/$DEVM/meta" -H 'Content-Type: application/json' -d '{"capabilities":[1,2]}')" = "400" ] && echo true || echo false)"

echo "== 短 TTL / 重投 / 帧过期 / token 校验（临时实例 TTL=6 RETRY=3 FRAME_STALE=1） =="
AUX_TOKEN="test-token-$RUN_ID"
AUX_DEV="dev-aux-$RUN_ID"
if AUX_BIN=$(resolve_bin) && [ -n "$AUX_BIN" ]; then
  check "找到服务端二进制用于临时实例" true
  AUX_PORT="${AUX_PORT:-18099}"
  while curl -sf -m 1 "http://127.0.0.1:$AUX_PORT/api/v1/health" >/dev/null 2>&1; do
    AUX_PORT=$((AUX_PORT+1))
  done
  ABASE="http://127.0.0.1:$AUX_PORT"
  rm -f "$TMP_DIR/aux.db"
  DB_PATH="$TMP_DIR/aux.db" PORT="$AUX_PORT" COMMAND_TTL_SECS=6 COMMAND_RETRY_SECS=3 \
    FRAME_STALE_SECS=1 CONSOLE_TOKEN="$AUX_TOKEN" "$AUX_BIN" > "$TMP_DIR/aux.log" 2>&1 &
  AUX_PID=$!
  trap 'kill $AUX_PID 2>/dev/null' EXIT
  AUX_UP=false
  for _ in $(seq 1 50); do
    if curl -sf "$ABASE/api/v1/health" >/dev/null 2>&1; then AUX_UP=true; break; fi
    sleep 0.2
  done
  check "临时实例启动" "$AUX_UP"

  areq() { # method path [body] [extra headers...]
    local m="$1" p="$2" b="${3:-}"; shift 3 2>/dev/null || shift 2
    if [ -n "$b" ]; then
      curl -s -X "$m" "$ABASE/api/v1$p" -H "X-Device-Id: $AUX_DEV" -H 'Content-Type: application/json' "$@" -d "$b"
    else
      curl -s -X "$m" "$ABASE/api/v1$p" -H "X-Device-Id: $AUX_DEV" "$@"
    fi
  }
  code_of() { # method path [body] [extra args...]
    local m="$1" p="$2" b="${3:-}"; shift 3 2>/dev/null || shift 2
    if [ -n "$b" ]; then
      curl -s -o /dev/null -w '%{http_code}' -X "$m" "$ABASE/api/v1$p" -H "X-Device-Id: $AUX_DEV" -H 'Content-Type: application/json' "$@" -d "$b"
    else
      curl -s -o /dev/null -w '%{http_code}' -X "$m" "$ABASE/api/v1$p" -H "X-Device-Id: $AUX_DEV" "$@"
    fi
  }

  if [ "$AUX_UP" = "true" ]; then
    areq PUT "/devices/$AUX_DEV" "{\"name\":\"临时实例机\"}" >/dev/null
    areq PUT "/devices/$AUX_DEV/apps" '{"apps":[{"package_name":"com.z","label":"Z","mode":"auto","enabled":true,"sort_order":1}]}' >/dev/null

    echo "-- token 校验 --"
    check "POST /commands 无 token = 401" "$([ "$(code_of POST "/devices/$AUX_DEV/commands" '{"type":"home"}')" = "401" ] && echo true || echo false)"
    check "POST /commands 错 token = 403" "$([ "$(code_of POST "/devices/$AUX_DEV/commands" '{"type":"home"}' -H 'X-Admin-Token: wrong')" = "403" ] && echo true || echo false)"
    check "POST /commands ?token= 正确 = 201" "$([ "$(code_of POST "/devices/$AUX_DEV/commands?token=$AUX_TOKEN" '{"type":"home"}')" = "201" ] && echo true || echo false)"
    check "POST /commands header 正确 = 201" "$([ "$(code_of POST "/devices/$AUX_DEV/commands" '{"type":"home"}' -H "X-Admin-Token: $AUX_TOKEN")" = "201" ] && echo true || echo false)"
    check "GET /console 无 token = 401" "$([ "$(curl -s -o /dev/null -w '%{http_code}' "$ABASE/console")" = "401" ] && echo true || echo false)"
    check "GET /console 错 token = 403" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -H 'X-Admin-Token: wrong' "$ABASE/console")" = "403" ] && echo true || echo false)"
    check "GET /console ?token= 正确 = 200" "$([ "$(curl -s -o /dev/null -w '%{http_code}' "$ABASE/console?token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    R=$(curl -s -H "X-Admin-Token: $AUX_TOKEN" "$ABASE/console")
    check "console 注入真实 token" "$(printf '%s' "$R" | grep -q "const ADMIN_TOKEN = \"$AUX_TOKEN\";" && echo true || echo false)"

    echo "-- token 校验：§6.6 新端点 --"
    AFRAME='\xff\xd8\xff\xe0AUXFRAME\xff\xd9'
    check "POST /frames 无 token = 401" "$([ "$(code_of POST "/devices/$AUX_DEV/frames" "$AFRAME")" = "401" ] && echo true || echo false)"
    check "POST /frames 错 token = 403" "$([ "$(code_of POST "/devices/$AUX_DEV/frames" "$AFRAME" -H 'X-Admin-Token: wrong')" = "403" ] && echo true || echo false)"
    check "POST /frames ?token= 正确 = 200" "$([ "$(code_of POST "/devices/$AUX_DEV/frames?token=$AUX_TOKEN" "$AFRAME")" = "200" ] && echo true || echo false)"
    check "POST /frames header 正确 = 200" "$([ "$(code_of POST "/devices/$AUX_DEV/frames" "$AFRAME" -H "X-Admin-Token: $AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "GET /frame 无 token = 401" "$([ "$(code_of GET "/devices/$AUX_DEV/frame")" = "401" ] && echo true || echo false)"
    check "GET /frame 错 token = 403" "$([ "$(code_of GET "/devices/$AUX_DEV/frame" "" -H 'X-Admin-Token: wrong')" = "403" ] && echo true || echo false)"
    check "GET /frame ?token= 正确 = 200" "$([ "$(code_of GET "/devices/$AUX_DEV/frame?token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "GET /frames/stream 无 token = 401" "$([ "$(code_of GET "/devices/$AUX_DEV/frames/stream?timeout=1")" = "401" ] && echo true || echo false)"
    check "GET /frames/stream ?token= 正确 = 200" "$([ "$(code_of GET "/devices/$AUX_DEV/frames/stream?timeout=1&token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "POST /meta 无 token = 401" "$([ "$(code_of POST "/devices/$AUX_DEV/meta" '{"screen_w":720,"screen_h":1600,"accessibility":true,"capture":true}')" = "401" ] && echo true || echo false)"
    check "POST /meta header 正确 = 200" "$([ "$(code_of POST "/devices/$AUX_DEV/meta" '{"screen_w":720,"screen_h":1600,"accessibility":true,"capture":true}' -H "X-Admin-Token: $AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "GET /meta 无 token = 401" "$([ "$(code_of GET "/devices/$AUX_DEV/meta")" = "401" ] && echo true || echo false)"
    check "GET /meta ?token= 正确 = 200" "$([ "$(code_of GET "/devices/$AUX_DEV/meta?token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "GET /view 无 token = 401" "$([ "$(curl -s -o /dev/null -w '%{http_code}' "$ABASE/view?id=$AUX_DEV")" = "401" ] && echo true || echo false)"
    check "GET /view 错 token = 403" "$([ "$(curl -s -o /dev/null -w '%{http_code}' -H 'X-Admin-Token: wrong' "$ABASE/view?id=$AUX_DEV")" = "403" ] && echo true || echo false)"
    check "GET /view ?token= 正确 = 200" "$([ "$(curl -s -o /dev/null -w '%{http_code}' "$ABASE/view?id=$AUX_DEV&token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    R=$(curl -s "$ABASE/view?id=$AUX_DEV&token=$AUX_TOKEN")
    check "/view 注入真实 token 与设备 id" "$(printf '%s' "$R" | grep -q "const ADMIN_TOKEN = \"$AUX_TOKEN\";" \
      && printf '%s' "$R" | grep -q "const DEVICE_ID = \"$AUX_DEV\";" && echo true || echo false)"

    echo "-- token 校验：§6.7 新端点 --"
    check "POST /ui 无 token = 401" "$([ "$(code_of POST "/devices/$AUX_DEV/ui" '{"nodes":[]}')" = "401" ] && echo true || echo false)"
    check "POST /ui 错 token = 403" "$([ "$(code_of POST "/devices/$AUX_DEV/ui" '{"nodes":[]}' -H 'X-Admin-Token: wrong')" = "403" ] && echo true || echo false)"
    check "POST /ui header 正确 = 200" "$([ "$(code_of POST "/devices/$AUX_DEV/ui" '{"nodes":[]}' -H "X-Admin-Token: $AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "GET /ui 无 token = 401" "$([ "$(code_of GET "/devices/$AUX_DEV/ui")" = "401" ] && echo true || echo false)"
    check "GET /ui ?token= 正确 = 200" "$([ "$(code_of GET "/devices/$AUX_DEV/ui?token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    check "POST /commands/cancel_pending 无 token = 401" "$([ "$(code_of POST "/devices/$AUX_DEV/commands/cancel_pending" '{}')" = "401" ] && echo true || echo false)"
    check "POST /commands/cancel_pending 错 token = 403" "$([ "$(code_of POST "/devices/$AUX_DEV/commands/cancel_pending" '{}' -H 'X-Admin-Token: wrong')" = "403" ] && echo true || echo false)"
    check "POST /commands/cancel_pending header 正确 = 200" "$([ "$(code_of POST "/devices/$AUX_DEV/commands/cancel_pending" '{}' -H "X-Admin-Token: $AUX_TOKEN")" = "200" ] && echo true || echo false)"

    echo "-- 帧过期 → 204（此处 FRAME_STALE_SECS=1） --"
    code_of POST "/devices/$AUX_DEV/frames?w=720&h=1600&token=$AUX_TOKEN" "$AFRAME" >/dev/null
    check "刚推的帧 GET /frame = 200" "$([ "$(code_of GET "/devices/$AUX_DEV/frame?token=$AUX_TOKEN")" = "200" ] && echo true || echo false)"
    sleep 1.5
    check "帧过期后 GET /frame = 204" "$([ "$(code_of GET "/devices/$AUX_DEV/frame?token=$AUX_TOKEN")" = "204" ] && echo true || echo false)"

    echo "-- TTL 过期不再投递 --"
    EID=$(jget "$(areq POST "/devices/$AUX_DEV/commands?token=$AUX_TOKEN" '{"type":"launch","package_name":"com.z"}')" "d['id']")
    sleep 6.5
    # 未被拉取过就 ack 终态：TTL 已过 → 置 expired，不改 ack 的终态意图
    R=$(areq POST "/devices/$AUX_DEV/commands/$EID/ack" '{"status":"done"}')
    check "过期指令 ack 置 expired" "$([ "$(jget "$R" "(d['changed'],d['command']['status'],d['note'])")" = "(False, 'expired', 'ttl_expired')" ] && echo true || echo false)"
    R=$(areq GET "/devices/$AUX_DEV/commands?after_id=0&wait=1")
    check "过期指令不再投递" "$([ "$(jget "$R" "len([c for c in d['commands'] if c['id']==$EID])")" = "0" ] && echo true || echo false)"
    R=$(areq GET "/devices/$AUX_DEV/commands?state=expired&limit=50")
    check "历史里状态为 expired + detail=ttl_expired" "$([ "$(jget "$R" "[c['id'] for c in d['commands'] if c['status']=='expired' and c['detail']=='ttl_expired' and c['id']==$EID]")" = "[$EID]" ] && echo true || echo false)"

    echo "-- 90s 重投（此处 retry=3s） --"
    RID=$(jget "$(areq POST "/devices/$AUX_DEV/commands?token=$AUX_TOKEN" '{"type":"home"}')" "d['id']")
    R=$(areq GET "/devices/$AUX_DEV/commands?after_id=0&wait=1")
    check "首投 attempt=1" "$([ "$(jget "$R" "[c['attempt'] for c in d['commands'] if c['id']==$RID]")" = "[1]" ] && echo true || echo false)"
    R=$(areq GET "/devices/$AUX_DEV/commands?after_id=$RID&wait=1")
    check "重投窗口内不再下发" "$([ "$(jget "$R" "len([c for c in d['commands'] if c['id']==$RID])")" = "0" ] && echo true || echo false)"
    sleep 2.5
    R=$(areq GET "/devices/$AUX_DEV/commands?after_id=$RID&wait=1")
    check "超重投窗口后 attempt=2（此处 3s）" "$([ "$(jget "$R" "[c['attempt'] for c in d['commands'] if c['id']==$RID]")" = "[2]" ] && echo true || echo false)"
    areq POST "/devices/$AUX_DEV/commands/$RID/ack" '{"status":"done"}' >/dev/null
    sleep 2.5
    R=$(areq GET "/devices/$AUX_DEV/commands?after_id=$RID&wait=1")
    check "终态指令不再投递" "$([ "$(jget "$R" "len([c for c in d['commands'] if c['id']==$RID])")" = "0" ] && echo true || echo false)"
  fi
  kill $AUX_PID 2>/dev/null
else
  check "找到服务端二进制用于临时实例（可设 SERVER_BIN）" false
  check "临时实例启动" false
  check "token 校验（401/403/201）" false
  check "token 校验：§6.6 新端点" false
  check "帧过期 → 204" false
  check "TTL 过期不再投递" false
  check "重投 attempt+1" false
fi

echo
echo "======================================"
echo "PASS=$PASS FAIL=$FAIL"
[ "$FAIL" = "0" ]
