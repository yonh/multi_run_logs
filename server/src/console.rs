//! `/console` 内嵌控制台：单文件 HTML，无任何外部资源（无 CDN/字体/图片）。
//! __CONSOLE_TOKEN__ 占位符在返回前替换为 JS 字面量（`""` 或 `"token"`）。

pub const CONSOLE_HTML: &str = r##"<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>multi_run_logs 远程控制台</title>
<style>
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{margin:0;padding:16px;font:14px/1.5 system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;background:#0f1115;color:#e6e6e6}
h1{font-size:18px;margin:0 0 4px}
.bar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px}
button{font:inherit;padding:5px 11px;border:1px solid #3a4152;border-radius:6px;background:#1b2030;color:#e6e6e6;cursor:pointer}
button:hover{background:#252c40}
button.primary{background:#1f5fbf;border-color:#2f74d8}
button:disabled{opacity:.5;cursor:default}
.card{border:1px solid #2a3040;border-radius:10px;padding:12px 14px;margin-bottom:12px;background:#151a24}
.dhead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px}
.dname{font-weight:600;font-size:15px}
.meta{color:#8e9ab3;font-size:12px}
.pill{border:1px solid #39415a;border-radius:99px;padding:1px 9px;font-size:12px;color:#b9c3da}
table{width:100%;border-collapse:collapse}
th,td{text-align:left;padding:5px 6px;border-top:1px solid #232a38;font-size:13px}
th{color:#8e9ab3;font-weight:500;font-size:12px}
td.pkg{color:#8e9ab3;font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;word-break:break-all}
.done{color:#3fb950}.pending{color:#d29922}.failed{color:#f85149}.skipped{color:#8e9ab3}.expired{color:#6e7681}
.cmds{margin-top:10px;border-top:1px dashed #2a3040;padding-top:8px}
.cmd{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;font-size:12px;color:#a9b3c9}
.cmd .id{color:#6e7681;font-family:ui-monospace,Menlo,monospace}
.err{color:#f85149}
#log{margin-top:6px;font-size:12px;color:#8e9ab3;white-space:pre-wrap}
</style>
</head>
<body>
<h1>multi_run_logs 远程控制台</h1>
<div class="bar">
  <span class="meta" id="clock">加载中…</span>
  <button id="refresh">刷新</button>
  <span class="meta" id="mode"></span>
</div>
<div id="list"></div>
<div id="log"></div>
<script>
const ADMIN_TOKEN = __CONSOLE_TOKEN__;
const POLL_MS = 2500;

function jsonHeaders() {
  const h = {'Content-Type': 'application/json'};
  if (ADMIN_TOKEN) h['X-Admin-Token'] = ADMIN_TOKEN;
  return h;
}

async function api(path, options) {
  const r = await fetch(path, options);
  const text = await r.text();
  let body = null;
  try { body = JSON.parse(text); } catch (e) { body = null; }
  if (!r.ok) throw new Error((body && body.error) || ('HTTP ' + r.status));
  return body;
}

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

function stamp(iso) {
  if (!iso) return '-';
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleTimeString();
}

function age(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const s = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
  return s < 60 ? s + 's' : Math.round(s / 60) + 'm';
}

const list = document.getElementById('list');
const logBox = document.getElementById('log');

function say(line) {
  logBox.textContent = (stamp(new Date().toISOString()) + '  ' + line + '\n' + logBox.textContent).slice(0, 800);
}

async function sendCommand(deviceId, type, packageName) {
  const payload = packageName ? {type: type, package_name: packageName} : {type: type};
  try {
    const cmd = await api('/api/v1/devices/' + encodeURIComponent(deviceId) + '/commands', {
      method: 'POST',
      headers: jsonHeaders(),
      body: JSON.stringify(payload),
    });
    say('已下发 ' + type + (packageName ? ' ' + packageName : '') + ' → ' + deviceId + ' (id=' + cmd.id + ')');
  } catch (e) {
    say('下发失败：' + (e.message || e));
  }
}

function commandRow(c) {
  const row = el('div', 'cmd');
  row.appendChild(el('span', 'id', '#' + c.id));
  row.appendChild(el('span', null, c.type + (c.package_name ? ' ' + c.package_name : '') + argHint(c.args)));
  row.appendChild(el('span', c.status, c.status + (c.attempt > 1 ? ' x' + c.attempt : '')));
  if (c.detail) row.appendChild(el('span', 'meta', c.detail));
  row.appendChild(el('span', 'meta', age(c.updated_at) + ' 前'));
  return row;
}

// 实时控制指令的参数摘要（tap/swipe/key 的 args 由服务端原样透传）。
function argHint(args) {
  if (!args) return '';
  const a = args;
  if (a.x !== undefined && a.y !== undefined) return ' (' + a.x + ',' + a.y + ')';
  if (a.x1 !== undefined) return ' (' + a.x1 + ',' + a.y1 + '→' + a.x2 + ',' + a.y2 + ' ' + a.duration_ms + 'ms)';
  if (a.key !== undefined) return ' (' + a.key + ')';
  return '';
}

function appRow(deviceId, app) {
  const tr = el('tr');
  tr.appendChild(el('td', null, app.label));
  tr.appendChild(el('td', 'pkg', app.package_name));
  tr.appendChild(el('td', null, app.mode));
  const st = el('td', null, app.done ? '已完成' : (app.status || 'none'));
  if (app.done) st.className = 'done';
  else if (app.remote_triggered) st.className = 'pending';
  tr.appendChild(st);
  const td = el('td');
  const b = el('button', 'primary', '远程打开');
  b.onclick = () => sendCommand(deviceId, 'launch', app.package_name);
  td.appendChild(b);
  tr.appendChild(td);
  return tr;
}

async function renderDevice(dev) {
  const card = el('div', 'card');
  const head = el('div', 'dhead');
  head.appendChild(el('span', 'dname', dev.name || dev.device_id));
  head.appendChild(el('span', 'meta', dev.device_id));
  head.appendChild(el('span', 'pill', '完成 ' + dev.done + '/' + dev.total));
  head.appendChild(el('span', 'pill', '待处理指令 ' + (dev.pending_commands || 0)));
  head.appendChild(el('span', 'meta', '在线 ' + stamp(dev.last_seen_at) + ' ' + age(dev.last_seen_at) + ' 前'));
  const home = el('button', null, '回到打卡页');
  home.onclick = () => sendCommand(dev.device_id, 'home', null);
  head.appendChild(home);
  const live = el('button', 'primary', '实时控制');
  live.onclick = () => {
    const qs = ADMIN_TOKEN ? '?id=' + encodeURIComponent(dev.device_id) + '&token=' + encodeURIComponent(ADMIN_TOKEN)
                           : '?id=' + encodeURIComponent(dev.device_id);
    window.open('/view' + qs, '_blank');
  };
  head.appendChild(live);
  card.appendChild(head);

  const table = el('table');
  const thead = el('tr');
  ['监控 App', '包名', '模式', '当日状态', '操作'].forEach(t => thead.appendChild(el('th', null, t)));
  table.appendChild(thead);
  const apps = dev.apps || [];
  if (apps.length === 0) {
    const tr = el('tr');
    const td = el('td', 'meta', '该设备没有启用的监控 App');
    td.colSpan = 5;
    tr.appendChild(td);
    table.appendChild(tr);
  }
  apps.forEach(a => table.appendChild(appRow(dev.device_id, a)));
  card.appendChild(table);

  const cmds = el('div', 'cmds');
  try {
    const j = await api('/api/v1/devices/' + encodeURIComponent(dev.device_id) + '/commands?limit=6');
    const listOf = j.commands || [];
    if (listOf.length === 0) cmds.appendChild(el('div', 'meta', '暂无指令'));
    listOf.forEach(c => cmds.appendChild(commandRow(c)));
  } catch (e) {
    cmds.appendChild(el('div', 'err', '指令状态读取失败：' + (e.message || e)));
  }
  card.appendChild(cmds);
  return card;
}

let busy = false;

async function refresh() {
  if (busy) return;
  busy = true;
  try {
    const j = await api('/api/v1/summary');
    const devices = j.devices || [];
    list.textContent = '';
    if (devices.length === 0) list.appendChild(el('div', 'meta', '尚无设备，先在 App 里注册。'));
    for (const dev of devices) list.appendChild(await renderDevice(dev));
    document.getElementById('clock').textContent =
      '更新于 ' + new Date().toLocaleTimeString() + ' · ' + devices.length + ' 台设备 · 日期 ' + (j.date || '-');
  } catch (e) {
    list.textContent = '';
    list.appendChild(el('div', 'err', '读取失败：' + (e.message || e)));
    document.getElementById('clock').textContent = '服务不可达';
  } finally {
    busy = false;
  }
}

document.getElementById('mode').textContent = ADMIN_TOKEN ? '已启用 CONSOLE_TOKEN 校验' : '内网开放模式（CONSOLE_TOKEN 未设置）';
document.getElementById('refresh').onclick = refresh;
refresh();
setInterval(refresh, POLL_MS);
</script>
</body>
</html>
"##;