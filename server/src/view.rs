//! `/view` 实时控制页：单文件 HTML，无任何外部资源（无 CDN/字体/图片）。
//! __VIEW_DEVICE_ID__ / __CONSOLE_TOKEN__ 占位符在返回前替换为 JS 字面量。
//!
//! 能力（SPEC §6.6）：
//! - `<img>` 播 `multipart/x-mixed-replace` MJPEG 流（token 走 query，因为 <img> 不能带 header）
//! - 点击 → tap、拖拽 → swipe，按 `meta.screen_w/h` 换算成被控端屏幕坐标
//! - 工具条：返回 / 主页 / 最近 / 开始投屏 / 停止投屏
//! - 轮询 `GET /meta` 展示分辨率与无障碍/投屏能力，轮询指令列表展示 ack 结果角标

pub const VIEW_HTML: &str = r##"<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,user-scalable=no">
<link rel="icon" href="data:,">
<title>multi_run_logs 实时控制</title>
<style>
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{margin:0;padding:14px;font:14px/1.5 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#0f1115;color:#e6e6e6}
h1{font-size:17px;margin:0 0 10px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.bar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
button{font:inherit;padding:6px 12px;border:1px solid #3a4152;border-radius:6px;background:#1b2030;color:#e6e6e6;cursor:pointer}
button:hover{background:#252c40}
button:disabled{opacity:.5;cursor:default}
button.primary{background:#1f5fbf;border-color:#2f74d8}
button.stop{background:#6b2226;border-color:#8d3038}
.pill{border:1px solid #39415a;border-radius:99px;padding:1px 9px;font-size:12px;color:#b9c3da}
.pill.on{color:#3fb950;border-color:#2c5f38}
.pill.off{color:#8e9ab3}
.meta{color:#8e9ab3;font-size:12px}
.err{color:#f85149}
.stage{position:relative;border:1px solid #2a3040;border-radius:10px;background:#05070c;overflow:hidden;display:flex;align-items:center;justify-content:center;min-height:240px}
#screen{max-width:100%;max-height:70vh;display:block;touch-action:none;cursor:crosshair;-webkit-user-drag:none}
#screen.hidden{display:none}
#placeholder{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;text-align:center;padding:20px;color:#6e7681}
#marker{position:absolute;width:26px;height:26px;margin:-13px 0 0 -13px;border:2px solid #2f74d8;border-radius:50%;background:rgba(47,116,216,.35);pointer-events:none;display:none}
.hint{margin:8px 2px 0;font-size:12px;color:#8e9ab3}
.foot{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:10px;font-size:12px}
#ack{border:1px solid #39415a;border-radius:6px;padding:2px 8px;color:#b9c3da}
#ack.pending{color:#d29922;border-color:#5a4720}
#ack.accepted{color:#58a6ff;border-color:#274b7a}
#ack.done{color:#3fb950;border-color:#2c5f38}
#ack.failed{color:#f85149;border-color:#6b2226}
#ack.skipped,#ack.expired{color:#8e9ab3}
#log{color:#8e9ab3;font-size:12px;white-space:pre-wrap}
</style>
</head>
<body>
<h1>实时控制 <span class="pill" id="devid">-</span><span class="meta" id="devname"></span></h1>

<div class="bar">
  <button id="k_back">返回</button>
  <button id="k_home">主页</button>
  <button id="k_recents">最近任务</button>
  <button id="v_start" class="primary">开始投屏</button>
  <button id="v_stop" class="stop">停止投屏</button>
  <span class="bar"></span>
  <span class="pill" id="m_res">分辨率 -</span>
  <span class="pill" id="m_a11y">无障碍 -</span>
  <span class="pill" id="m_cap">投屏 -</span>
  <span class="pill" id="m_net">帧 -</span>
</div>

<div class="stage" id="stage">
  <img id="screen" alt="被控端屏幕" draggable="false">
  <div id="placeholder">等待被控端推流…<br>点设备端「开始投屏」或先下发 view_start 指令</div>
  <div id="marker"></div>
</div>

<div class="hint" id="hint">点击=点击 · 拖拽=滑动 · 滚轮=滑动 · 坐标按设备 meta 分辨率换算</div>

<div class="foot">
  <span id="ack" class="">最新指令 -</span>
  <span class="meta" id="clock"></span>
</div>
<div id="log"></div>

<script>
const ADMIN_TOKEN = __CONSOLE_TOKEN__;
const DEVICE_ID = __VIEW_DEVICE_ID__;
const META_POLL_MS = 3000;
const CMD_POLL_MS = 2000;
// 位移超过该像素数才算拖拽（否则当点击），纯前端阈值，不影响远端坐标换算。
const DRAG_PX = 6;

// 所有请求都带上 admin token（CONSOLE_TOKEN 非空时 GET /meta、/frame 也受校验）。
function authHeaders(extra) {
  const h = extra || {};
  if (ADMIN_TOKEN) h['X-Admin-Token'] = ADMIN_TOKEN;
  return h;
}

async function api(path, options) {
  const opt = Object.assign({}, options || {});
  opt.headers = authHeaders(opt.headers);
  const r = await fetch(path, opt);
  const text = await r.text();
  let body = null;
  try { body = JSON.parse(text); } catch (e) { body = null; }
  if (!r.ok) throw new Error((body && body.error) || ('HTTP ' + r.status));
  return body;
}

function el(id) { return document.getElementById(id); }
function log(line) {
  const box = el('log');
  box.textContent = (new Date().toLocaleTimeString() + '  ' + line + '\n' + box.textContent).slice(0, 800);
}

const base = '/api/v1/devices/' + encodeURIComponent(DEVICE_ID);
const img = el('screen');
const stage = el('stage');
const marker = el('marker');
const placeholder = el('placeholder');

// meta：主控端据它把显示坐标换算成被控端屏幕坐标。
let meta = null;
// 兜底分辨率：meta 还没上报时，用帧自带的逻辑分辨率（POST /frames?w=&h=）。
let frameW = 0, frameH = 0;
let gesture = null;

function setPill(node, text, on) {
  node.textContent = text;
  node.className = 'pill ' + (on === null ? '' : (on ? 'on' : 'off'));
}

// 换算基准：优先 meta.screen_w/h，其次帧上报的逻辑分辨率。
function logicalSize() {
  if (meta && meta.screen_w && meta.screen_h) return [meta.screen_w, meta.screen_h];
  if (frameW && frameH) return [frameW, frameH];
  return [0, 0];
}

function drawMeta() {
  const [w, h] = logicalSize();
  if (!w || !h) {
    setPill(el('m_res'), '分辨率 未知');
    setPill(el('m_a11y'), meta ? '无障碍 ' + (meta.accessibility ? '已开启' : '未开启') : '无障碍 未知', meta ? !!meta.accessibility : null);
    setPill(el('m_cap'), meta ? '投屏 ' + (meta.capture ? '进行中' : '未开始') : '投屏 未知', meta ? !!meta.capture : null);
    el('hint').textContent = '还不知道屏幕分辨率：点击/拖拽已禁用；工具条指令仍可用。';
    return;
  }
  setPill(el('m_res'), '分辨率 ' + w + '×' + h);
  if (meta) {
    setPill(el('m_a11y'), '无障碍 ' + (meta.accessibility ? '已开启' : '未开启'), !!meta.accessibility);
    setPill(el('m_cap'), '投屏 ' + (meta.capture ? '进行中' : '未开始'), !!meta.capture);
  } else {
    setPill(el('m_a11y'), '无障碍 未知', null);
    setPill(el('m_cap'), '投屏 未知', null);
  }
  el('hint').textContent = '点击=点击 · 拖拽=滑动 · 滚轮=滑动 · 坐标按 ' + w + '×' + h + ' 换算';
}

// 显示坐标 → 被控端逻辑坐标：分辨率 ÷ <img> 显示尺寸。
function toRemote(clientX, clientY) {
  const rect = img.getBoundingClientRect();
  const [sw, sh] = logicalSize();
  if (!rect.width || !rect.height || !sw || !sh) return null;
  const x = Math.round((clientX - rect.left) / rect.width * sw);
  const y = Math.round((clientY - rect.top) / rect.height * sh);
  return {x: Math.min(Math.max(x, 0), sw - 1), y: Math.min(Math.max(y, 0), sh - 1)};
}

function showMarker(clientX, clientY, r) {
  if (!r) return;
  const [sw, sh] = logicalSize();
  const rect = img.getBoundingClientRect();
  const host = stage.getBoundingClientRect();
  marker.style.left = (rect.left - host.left + (r.x / sw) * rect.width) + 'px';
  marker.style.top = (rect.top - host.top + (r.y / sh) * rect.height) + 'px';
  marker.style.display = 'block';
  clearTimeout(showMarker.timer);
  showMarker.timer = setTimeout(() => { marker.style.display = 'none'; }, 450);
}

async function send(type, args) {
  const payload = {type: type};
  if (args) Object.keys(args).forEach(k => { payload[k] = args[k]; });
  try {
    const cmd = await api(base + '/commands', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    log('已下发 ' + type + ' #' + cmd.id + (args ? ' ' + JSON.stringify(args) : ''));
    showAck(cmd);
    return cmd;
  } catch (e) {
    log('下发失败：' + (e.message || e));
    throw e;
  }
}

function showAck(cmd) {
  const badge = el('ack');
  const st = cmd.status || 'pending';
  badge.className = st;
  badge.textContent = '最新指令 #' + cmd.id + ' ' + cmd.type + ' → ' + st +
    (cmd.detail ? ' (' + cmd.detail + ')' : '') +
    (cmd.attempt > 1 ? ' ×' + cmd.attempt : '');
}

// ---------- 手势：点击 → tap，拖拽 → swipe ----------

img.addEventListener('pointerdown', (e) => {
  const r = toRemote(e.clientX, e.clientY);
  if (!r) return;
  gesture = {x: r.x, y: r.y, cx: e.clientX, cy: e.clientY, t: Date.now(), moved: false};
  img.setPointerCapture(e.pointerId);
});

img.addEventListener('pointermove', (e) => {
  if (!gesture) return;
  const dx = e.clientX - gesture.cx, dy = e.clientY - gesture.cy;
  if (Math.hypot(dx, dy) > DRAG_PX) gesture.moved = true;
  if (gesture.moved) showMarker(e.clientX, e.clientY, toRemote(e.clientX, e.clientY));
});

img.addEventListener('pointerup', async (e) => {
  const g = gesture;
  gesture = null;
  if (!g) return;
  const r = toRemote(e.clientX, e.clientY);
  if (!r) return;
  showMarker(e.clientX, e.clientY, r);
  try {
    if (!g.moved) {
      await send('tap', {x: r.x, y: r.y});
    } else {
      const duration_ms = Math.max(30, Date.now() - g.t);
      await send('swipe', {
        x1: g.x, y1: g.y, x2: r.x, y2: r.y, duration_ms: duration_ms,
      });
    }
  } catch (err) { /* 已记日志 */ }
});
img.addEventListener('pointercancel', () => { gesture = null; });
img.addEventListener('contextmenu', (e) => e.preventDefault());

// ---------- 滚轮/触控板滚动 → 滑动 ----------
// 与 Flutter 主控端同规则：scroll delta 累计到阈值换算成一次 swipe，
// deltaY>0（向下滚动）对应手指上滑；deltaX>0（向右滚动）对应手指左滑。
const WHEEL_THRESHOLD_PX = 120;
const WHEEL_MIN_GAP_MS = 200;
let wheelAccum = {x: 0, y: 0};
let wheelLastFire = 0;

img.addEventListener('wheel', (e) => {
  e.preventDefault();
  wheelAccum.x += e.deltaX;
  wheelAccum.y += e.deltaY;
  const ax = Math.abs(wheelAccum.x), ay = Math.abs(wheelAccum.y);
  if (ax < WHEEL_THRESHOLD_PX && ay < WHEEL_THRESHOLD_PX) return;
  const now = Date.now();
  if (now - wheelLastFire < WHEEL_MIN_GAP_MS) return;
  wheelLastFire = now;
  const vertical = ay >= ax;
  const dir = vertical ? Math.sign(wheelAccum.y) : Math.sign(wheelAccum.x);
  const rect = img.getBoundingClientRect();
  const [sw, sh] = logicalSize();
  if (!rect.width || !rect.height || !sw || !sh) {
    wheelAccum = {x: 0, y: 0};
    return;
  }
  const cx = rect.left + rect.width / 2;
  const cy = rect.top + rect.height / 2;
  let x1, y1, x2, y2;
  if (vertical) {
    const half = rect.height * 0.25;
    x1 = x2 = cx;
    y1 = cy + dir * half;
    y2 = cy - dir * half;
  } else {
    const half = rect.width * 0.25;
    y1 = y2 = cy;
    x1 = cx + dir * half;
    x2 = cx - dir * half;
  }
  const r1 = toRemote(x1, y1), r2 = toRemote(x2, y2);
  // 只清零已触发的轴，另一轴继续累计。
  wheelAccum = vertical ? {x: wheelAccum.x, y: 0} : {x: 0, y: wheelAccum.y};
  if (!r1 || !r2) return;
  send('swipe', {x1: r1.x, y1: r1.y, x2: r2.x, y2: r2.y, duration_ms: 300})
    .catch(() => {});
}, {passive: false});

// ---------- 工具条 ----------

el('k_back').onclick = () => send('key', {key: 'back'}).catch(() => {});
el('k_home').onclick = () => send('key', {key: 'home'}).catch(() => {});
el('k_recents').onclick = () => send('key', {key: 'recents'}).catch(() => {});
el('v_start').onclick = () => send('view_start', null).catch(() => {});
el('v_stop').onclick = () => send('view_stop', null).catch(() => {});

// ---------- 轮询：meta 能力 + 指令 ack + 帧存活 ----------

async function refreshMeta() {
  if (!DEVICE_ID) return;
  try {
    meta = await api(base + '/meta');
  } catch (e) {
    meta = null;
  }
  drawMeta();
  el('clock').textContent = '更新于 ' + new Date().toLocaleTimeString();
}

async function refreshCmd() {
  if (!DEVICE_ID) return;
  try {
    const j = await api(base + '/commands?limit=1');
    const list = j.commands || [];
    if (list.length) showAck(list[0]);
  } catch (e) { /* 忽略：下一轮再试 */ }
}

async function refreshFrame() {
  if (!DEVICE_ID) return;
  try {
    // 204 = 最近没有新帧（没在投屏或 >10s 没更新）。
    const r = await fetch(base + '/frame', {method: 'GET', cache: 'no-store', headers: authHeaders()});
    setPill(el('m_net'), r.status === 200 ? '帧 实时' : '帧 ' + (r.status === 204 ? '无' : r.status), r.status === 200);
    if (r.status === 200) {
      // 帧自带逻辑分辨率（POST /frames?w=&h=），作为 meta 缺失时的兜底。
      const w = parseInt(r.headers.get('X-Frame-W') || '0', 10);
      const h = parseInt(r.headers.get('X-Frame-H') || '0', 10);
      if (w && h && (w !== frameW || h !== frameH)) {
        frameW = w; frameH = h;
        drawMeta();
      }
    }
    // 只是探活 + 读 header，不需要整张图，直接丢弃 body。
    if (r.body) r.body.cancel();
  } catch (e) {
    setPill(el('m_net'), '帧 服务不可达', false);
  }
}

function startStream() {
  // <img> 不能带自定义 header，token 只能走 query（服务端 /view 同样校验）。
  img.src = base + '/frames/stream' + (ADMIN_TOKEN ? '?token=' + encodeURIComponent(ADMIN_TOKEN) : '');
}

function main() {
  el('devid').textContent = DEVICE_ID || '(缺少 ?id=)';
  if (!DEVICE_ID) {
    stage.style.display = 'none';
    log('用法：/view?id={device_id}');
    return;
  }
  api('/api/v1/devices')
    .then((j) => {
      const dev = (j.devices || []).filter(d => d.device_id === DEVICE_ID)[0];
      el('devname').textContent = dev ? (dev.name + ' · 在线 ' + (dev.last_seen_at || '-')) : '';
    })
    .catch(() => {});
  startStream();
  // 有帧就显示画面，没帧就显示占位提示。
  img.addEventListener('load', () => {
    img.classList.remove('hidden');
    placeholder.style.display = 'none';
  });
  img.addEventListener('error', () => {
    img.classList.add('hidden');
    placeholder.style.display = 'flex';
    placeholder.innerHTML = '等待被控端推流…<br>点设备端「开始投屏」或先下发 view_start 指令';
  });
  refreshMeta();
  refreshCmd();
  refreshFrame();
  setInterval(refreshMeta, META_POLL_MS);
  setInterval(refreshCmd, CMD_POLL_MS);
  setInterval(refreshFrame, META_POLL_MS);
}

main();
</script>
</body>
</html>
"##;