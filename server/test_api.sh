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

echo "== 短 TTL / 重投 / token 校验（临时实例 COMMAND_TTL_SECS=6 RETRY=3） =="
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
    CONSOLE_TOKEN="$AUX_TOKEN" "$AUX_BIN" > "$TMP_DIR/aux.log" 2>&1 &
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
  check "TTL 过期不再投递" false
  check "重投 attempt+1" false
fi

echo
echo "======================================"
echo "PASS=$PASS FAIL=$FAIL"
[ "$FAIL" = "0" ]
