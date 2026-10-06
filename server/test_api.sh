#!/usr/bin/env bash
# curl 驱动的端到端 API 测试：覆盖 SPEC §4 全部接口与 §5/§4 冲突合并规则。
# 用法: BASE=http://localhost:8080 ./test_api.sh
set -u
BASE="${BASE:-http://localhost:8080}"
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

echo "== health =="
R=$(req GET /health); [ "$(jget "$R" "d.get('ok')")" = "True" ] && check "health ok" true || check "health ok ($R)" false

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

echo
echo "======================================"
echo "PASS=$PASS FAIL=$FAIL"
[ "$FAIL" = "0" ]
