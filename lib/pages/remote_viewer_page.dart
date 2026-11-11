import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/api.dart';
import '../core/commands.dart';
import '../state/providers.dart';

/// 实时远控主控端（SPEC §6.6，主要跑在 macOS 桌面端）：
/// 设备下拉 → 顶部 meta 状态行 → ~4fps 轮帧 Image.memory 显示
/// → 点击/拖拽按 meta 分辨率换算下发 tap/swipe，滚轮/触控板滚动
/// 累计到阈值换算成 swipe → 右侧工具条发
/// key/view_start/view_stop → 底部显示最近指令的 ack 状态。
class RemoteViewerPage extends ConsumerStatefulWidget {
  const RemoteViewerPage({super.key});

  @override
  ConsumerState<RemoteViewerPage> createState() => _RemoteViewerPageState();
}

class _RemoteViewerPageState extends ConsumerState<RemoteViewerPage> {
  List<RemoteDevice>? _devices; // null = 加载中
  String? _devicesError;
  String? _selectedId;
  DeviceMeta? _meta;
  Uint8List? _frame;
  bool _hasFrame = false;

  Timer? _frameTimer;
  Timer? _metaTimer;
  Timer? _ackTimer;

  RemoteCommand? _lastCommand;
  bool _sending = false;

  /// 拖拽起点（画面内本地坐标）。
  Offset? _panStart;

  static const _frameInterval = Duration(milliseconds: 250); // ~4fps
  static const _metaInterval = Duration(seconds: 5);

  ApiClient get _api {
    final s = ref.read(settingsProvider);
    return ApiClient(baseUrl: s.serverUrl, deviceId: s.deviceId);
  }

  @override
  void initState() {
    super.initState();
    _loadDevices();
  }

  @override
  void dispose() {
    _frameTimer?.cancel();
    _metaTimer?.cancel();
    _ackTimer?.cancel();
    super.dispose();
  }

  Future<void> _loadDevices() async {
    try {
      final devices = await _api.getDevices();
      if (!mounted) return;
      setState(() {
        _devices = devices;
        _devicesError = null;
        if (_selectedId == null ||
            !devices.any((d) => d.deviceId == _selectedId)) {
          _select(devices.isEmpty ? null : devices.first.deviceId);
        }
      });
    } catch (e) {
      if (mounted) {
        setState(() {
          _devices = const [];
          _devicesError = '$e';
        });
      }
    }
  }

  void _select(String? deviceId) {
    _selectedId = deviceId;
    _meta = null;
    _frame = null;
    _hasFrame = false;
    _frameTimer?.cancel();
    _metaTimer?.cancel();
    if (deviceId == null) return;
    unawaited(_refreshMeta());
    _frameTimer = Timer.periodic(_frameInterval, (_) => _pollFrame());
    _metaTimer = Timer.periodic(_metaInterval, (_) => _refreshMeta());
  }

  Future<void> _refreshMeta() async {
    final id = _selectedId;
    if (id == null) return;
    final meta = await _api.getMeta(id);
    if (mounted && _selectedId == id) setState(() => _meta = meta);
  }

  Future<void> _pollFrame() async {
    final id = _selectedId;
    if (id == null) return;
    final bytes = await _api.getFrame(id);
    if (!mounted || _selectedId != id) return;
    setState(() {
      if (bytes != null) {
        _frame = bytes;
        _hasFrame = true;
      } else {
        _hasFrame = false;
      }
    });
  }

  // ---------- 指令下发与 ack 回显 ----------

  Future<void> _send(Future<RemoteCommand> Function() action) async {
    if (_sending || _selectedId == null) return;
    setState(() {
      _sending = true;
      _lastCommand = null;
    });
    try {
      final cmd = await action();
      if (!mounted) return;
      setState(() => _lastCommand = cmd);
      if (!cmd.isTerminal) _pollCommandStatus(cmd.id);
      unawaited(_refreshMeta());
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('下发失败：$e')));
      }
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  void _pollCommandStatus(int commandId) {
    _ackTimer?.cancel();
    var elapsed = 0;
    _ackTimer = Timer.periodic(const Duration(seconds: 2), (t) async {
      elapsed += 2;
      try {
        final list = await _api.getCommands(_selectedId!, limit: 50);
        final cmd = list.where((c) => c.id == commandId).firstOrNull;
        if (!mounted) {
          t.cancel();
          return;
        }
        if (cmd != null) setState(() => _lastCommand = cmd);
        if (cmd == null || cmd.isTerminal || elapsed >= 60) t.cancel();
      } catch (_) {
        if (elapsed >= 60) t.cancel();
      }
    });
  }

  void _sendKey(String key) =>
      _send(() => _api.postKey(_selectedId!, key));

  void _sendViewStart() =>
      _send(() => _api.postViewControl(_selectedId!, true));

  void _sendViewStop() =>
      _send(() => _api.postViewControl(_selectedId!, false));

  /// 画面内本地坐标 → 被控端坐标（meta.screen_w/h 空间）。
  ({double x, double y})? _toDevice(Offset local, Size viewSize) {
    final meta = _meta;
    if (meta == null || meta.screenW <= 0 || meta.screenH <= 0) return null;
    return scaleToDevicePoint(
      localX: local.dx,
      localY: local.dy,
      viewW: viewSize.width,
      viewH: viewSize.height,
      screenW: meta.screenW,
      screenH: meta.screenH,
    );
  }

  void _onTapUp(TapUpDetails d, Size viewSize) {
    final p = _toDevice(d.localPosition, viewSize);
    if (p == null) return;
    _send(() => _api.postTap(_selectedId!, p.x, p.y));
  }

  // 用 onPanUpdate 累计位移比 onPanEnd 的 velocity 更直观可靠。
  Offset _panAccum = Offset.zero;
  DateTime _panStartTime = DateTime.fromMillisecondsSinceEpoch(0);

  void _onPanStart(DragStartDetails d) {
    _panStart = d.localPosition;
    _panAccum = Offset.zero;
    _panStartTime = DateTime.now();
  }

  void _onPanUpdate(DragUpdateDetails d) {
    _panAccum += d.delta;
  }

  // ---------- 滚轮/触控板滚动 → 滑动 ----------

  /// 滚动累计阈值（逻辑像素）：触控板高频小 delta 攒够才触发一次 swipe。
  static const _wheelThreshold = 120.0;
  static const _wheelMinInterval = Duration(milliseconds: 200);

  Offset _wheelAccum = Offset.zero;
  DateTime _wheelLastFire = DateTime.fromMillisecondsSinceEpoch(0);

  /// PointerScrollEvent.scrollDelta 为正（向下滚动）对应手指上滑，
  /// 即被控端内容向下滚动；横向同理（向右滚 → 手指左滑）。
  void _onWheel(PointerSignalEvent event, Size viewSize) {
    if (event is! PointerScrollEvent || _selectedId == null) return;
    final meta = _meta;
    if (meta == null || meta.screenW <= 0 || meta.screenH <= 0) return;
    _wheelAccum += event.scrollDelta;
    final ax = _wheelAccum.dx.abs();
    final ay = _wheelAccum.dy.abs();
    if (ax < _wheelThreshold && ay < _wheelThreshold) return;
    final now = DateTime.now();
    if (now.difference(_wheelLastFire) < _wheelMinInterval) return;
    _wheelLastFire = now;

    final vertical = ay >= ax;
    final dir = vertical
        ? (_wheelAccum.dy >= 0 ? 1.0 : -1.0)
        : (_wheelAccum.dx >= 0 ? 1.0 : -1.0);
    // 只清零已触发的轴，另一轴继续累计。
    _wheelAccum = vertical
        ? Offset(_wheelAccum.dx, 0)
        : Offset(0, _wheelAccum.dy);

    final c = Offset(viewSize.width / 2, viewSize.height / 2);
    final halfH = viewSize.height * 0.25;
    final halfW = viewSize.width * 0.25;
    final from = vertical
        ? c + Offset(0, dir * halfH)
        : c + Offset(dir * halfW, 0);
    final to = vertical
        ? c - Offset(0, dir * halfH)
        : c - Offset(dir * halfW, 0);
    final a = _toDevice(from, viewSize);
    final b = _toDevice(to, viewSize);
    if (a == null || b == null) return;
    _send(() => _api.postSwipe(
        _selectedId!, a.x, a.y, b.x, b.y,
        durationMs: 300));
  }

  void _finishPan(Size viewSize) {
    final start = _panStart;
    final accum = _panAccum;
    _panStart = null;
    _panAccum = Offset.zero;
    if (start == null) return;
    if (!isSwipeDisplacement(accum.dx, accum.dy)) {
      // 位移不足视为点击。
      final p = _toDevice(start, viewSize);
      if (p != null) _send(() => _api.postTap(_selectedId!, p.x, p.y));
      return;
    }
    final from = _toDevice(start, viewSize);
    final to = _toDevice(start + accum, viewSize);
    if (from == null || to == null) return;
    final elapsed =
        DateTime.now().difference(_panStartTime).inMilliseconds.clamp(80, 2000);
    _send(() => _api.postSwipe(_selectedId!, from.x, from.y, to.x, to.y,
        durationMs: elapsed));
  }

  // ---------- UI ----------

  @override
  Widget build(BuildContext context) {
    final devices = _devices;
    final meta = _meta;
    return Scaffold(
      appBar: AppBar(
        title: const Text('实时远控'),
        actions: [
          IconButton(
            tooltip: '刷新设备列表',
            icon: const Icon(Icons.refresh),
            onPressed: _loadDevices,
          ),
        ],
      ),
      body: Column(children: [
        _buildDeviceBar(devices),
        _buildMetaBar(meta),
        const Divider(height: 1),
        Expanded(child: _buildBody(meta)),
        const Divider(height: 1),
        _buildAckBar(),
      ]),
    );
  }

  Widget _buildDeviceBar(List<RemoteDevice>? devices) {
    if (devices == null) {
      return const Padding(
        padding: EdgeInsets.all(12),
        child: Center(child: CircularProgressIndicator()),
      );
    }
    if (devices.isEmpty) {
      return Padding(
        padding: const EdgeInsets.all(12),
        child: Text(_devicesError == null
            ? '服务端暂无设备'
            : '设备列表加载失败：$_devicesError'),
      );
    }
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      child: Row(children: [
        const Text('设备：'),
        Expanded(
          child: DropdownButton<String>(
            value: _selectedId,
            isExpanded: true,
            items: [
              for (final d in devices)
                DropdownMenuItem(
                    value: d.deviceId,
                    child: Text('${d.name}（${d.deviceId.substring(0, 8)}…）',
                        overflow: TextOverflow.ellipsis)),
            ],
            onChanged: (v) => setState(() => _select(v)),
          ),
        ),
      ]),
    );
  }

  Widget _buildMetaBar(DeviceMeta? meta) {
    Widget chip(IconData icon, String text, Color color) => Padding(
          padding: const EdgeInsets.only(right: 8),
          child: Chip(
            avatar: Icon(icon, size: 16, color: color),
            label: Text(text, style: const TextStyle(fontSize: 12)),
            visualDensity: VisualDensity.compact,
          ),
        );
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
      child: Row(children: [
        if (meta == null)
          chip(Icons.help_outline, 'meta 未上报', Colors.grey)
        else ...[
          chip(Icons.crop_free, '${meta.screenW}×${meta.screenH}', Colors.teal),
          chip(
              meta.accessibility
                  ? Icons.check_circle
                  : Icons.error_outline,
              meta.accessibility ? '无障碍 已启用' : '无障碍 未启用',
              meta.accessibility ? Colors.green : Colors.orange),
          chip(
              meta.capture ? Icons.videocam : Icons.videocam_off,
              meta.capture ? '投屏中' : '未投屏',
              meta.capture ? Colors.green : Colors.grey),
        ],
      ]),
    );
  }

  Widget _buildBody(DeviceMeta? meta) {
    return Row(children: [
      Expanded(child: _buildFrameArea(meta)),
      const VerticalDivider(width: 1),
      _buildToolbar(),
    ]);
  }

  Widget _buildFrameArea(DeviceMeta? meta) {
    final frame = _frame;
    return LayoutBuilder(builder: (context, constraints) {
      // 以 meta 宽高比把画面 contain 进可用区域，手势区域与图像一一对应。
      final aspect = (meta != null && meta.screenW > 0 && meta.screenH > 0)
          ? meta.screenW / meta.screenH
          : 9 / 19.5;
      var w = constraints.maxWidth;
      var h = w / aspect;
      if (h > constraints.maxHeight) {
        h = constraints.maxHeight;
        w = h * aspect;
      }
      final viewSize = Size(w, h);
      return Center(
        child: Container(
          width: w,
          height: h,
          color: Colors.black,
          child: Stack(fit: StackFit.expand, children: [
            if (_hasFrame && frame != null)
              Image.memory(
                frame,
                fit: BoxFit.fill,
                gaplessPlayback: true,
              )
            else
              _buildNoFramePlaceholder(),
            Listener(
              behavior: HitTestBehavior.translucent,
              onPointerSignal: (e) => _onWheel(e, viewSize),
              child: GestureDetector(
                behavior: HitTestBehavior.translucent,
                onTapUp: (d) => _onTapUp(d, viewSize),
                onPanStart: _onPanStart,
                onPanUpdate: _onPanUpdate,
                onPanEnd: (_) => _finishPan(viewSize),
                onPanCancel: () {
                  _panStart = null;
                  _panAccum = Offset.zero;
                },
              ),
            ),
          ]),
        ),
      );
    });
  }

  Widget _buildNoFramePlaceholder() {
    return Center(
      child: Column(mainAxisSize: MainAxisSize.min, children: [
        const Icon(Icons.smartphone, size: 48, color: Colors.white38),
        const SizedBox(height: 12),
        const Text('未投屏', style: TextStyle(color: Colors.white54)),
        const SizedBox(height: 8),
        FilledButton.icon(
          onPressed: _sending ? null : _sendViewStart,
          icon: const Icon(Icons.play_arrow),
          label: const Text('开始投屏'),
        ),
      ]),
    );
  }

  Widget _buildToolbar() {
    Widget btn(IconData icon, String tip, VoidCallback? onTap) => IconButton(
          tooltip: tip,
          icon: Icon(icon),
          onPressed: _sending || _selectedId == null ? null : onTap,
        );
    return SizedBox(
      width: 48,
      child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
        btn(Icons.arrow_back, '返回', () => _sendKey('back')),
        btn(Icons.home_outlined, '主页', () => _sendKey('home')),
        btn(Icons.layers_outlined, '最近任务', () => _sendKey('recents')),
        const SizedBox(height: 16),
        btn(Icons.play_circle_outline, '开始投屏', _sendViewStart),
        btn(Icons.stop_circle_outlined, '停止投屏', _sendViewStop),
      ]),
    );
  }

  Widget _buildAckBar() {
    final cmd = _lastCommand;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      child: Row(children: [
        const Text('指令：', style: TextStyle(fontSize: 12)),
        if (_sending)
          const SizedBox(
              width: 12,
              height: 12,
              child: CircularProgressIndicator(strokeWidth: 2))
        else if (cmd == null)
          const Text('—', style: TextStyle(fontSize: 12))
        else
          Expanded(
            child: Text(
              '#${cmd.id} ${cmd.type} → ${cmd.statusText}'
              '${cmd.detail != null ? '（${cmd.detail}）' : ''}',
              style: TextStyle(
                fontSize: 12,
                color: switch (cmd.status) {
                  'done' => Colors.green,
                  'failed' || 'expired' => Colors.red,
                  'skipped' => Colors.orange,
                  _ => Colors.grey,
                },
              ),
              overflow: TextOverflow.ellipsis,
            ),
          ),
      ]),
    );
  }
}
