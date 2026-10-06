import 'dart:async';
import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/api.dart';
import '../core/commands.dart';
import '../core/models.dart';
import '../state/providers.dart';
import 'remote_viewer_page.dart';
import 'settings_page.dart';

/// 总览（master）页：GET /api/v1/summary，按设备分组展示。
/// SPEC 未规定确切响应结构，这里做宽容解析：
/// 顶层接受 {devices:[...]} 或直接 [...]；
/// 设备条目接受 apps/records/items 任一字段作为状态数组。
class OverviewPage extends ConsumerWidget {
  const OverviewPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final summary = ref.watch(summaryProvider);
    final desktop = !kIsWeb && Platform.isMacOS;
    return Scaffold(
      appBar: AppBar(
        title: const Text('总览'),
        actions: [
          if (desktop) ...[
            // macOS 主控端：总览页提供"远控"入口（SPEC §6.6）。
            IconButton(
              tooltip: '实时远控',
              icon: const Icon(Icons.cast_connected),
              onPressed: () => Navigator.of(context).push(
                MaterialPageRoute(
                    builder: (_) => const RemoteViewerPage()),
              ),
            ),
            // 桌面 shell 无设置 tab，这里保留入口以便配置服务端地址。
            IconButton(
              tooltip: '设置',
              icon: const Icon(Icons.settings_outlined),
              onPressed: () => Navigator.of(context).push(
                MaterialPageRoute(builder: (_) => const SettingsPage()),
              ),
            ),
          ],
        ],
      ),
      body: RefreshIndicator(
        onRefresh: () async => ref.invalidate(summaryProvider),
        child: summary.when(
          loading: () => const Center(child: CircularProgressIndicator()),
          error: (e, _) => ListView(
            physics: const AlwaysScrollableScrollPhysics(),
            children: [
              const SizedBox(height: 120),
              Center(child: Text('加载失败：$e\n下拉重试',
                  textAlign: TextAlign.center)),
            ],
          ),
          data: (json) {
            final devices = SummaryDevice.parseList(json);
            if (devices.isEmpty) {
              return ListView(
                physics: const AlwaysScrollableScrollPhysics(),
                children: const [
                  SizedBox(height: 120),
                  Center(child: Text('暂无设备数据')),
                ],
              );
            }
            return ListView(
              padding: const EdgeInsets.all(12),
              children: [for (final d in devices) _DeviceCard(d)],
            );
          },
        ),
      ),
    );
  }
}

class SummaryApp {
  final String packageName;
  final String label;
  final CheckMode mode;
  final CheckStatus status;
  final int openCount;
  final bool done;
  final bool remoteTriggered;

  SummaryApp({
    required this.packageName,
    required this.label,
    required this.mode,
    required this.status,
    required this.openCount,
    required this.done,
    this.remoteTriggered = false,
  });

  factory SummaryApp.fromJson(Map<String, dynamic> j) {
    final mode = checkModeFromString(j['mode'] as String?);
    final status = checkStatusFromString(j['status'] as String?);
    return SummaryApp(
      packageName: j['package_name'] as String? ?? '',
      label: j['label'] as String? ?? j['package_name'] as String? ?? '',
      mode: mode,
      status: status,
      openCount: (j['open_count'] as num?)?.toInt() ?? 0,
      done: j['done'] as bool? ?? isDone(mode, status),
      remoteTriggered: j['remote_triggered'] as bool? ?? false,
    );
  }
}

class SummaryDevice {
  final String deviceId;
  final String name;
  final List<SummaryApp> apps;

  SummaryDevice(
      {required this.deviceId, required this.name, required this.apps});

  int get doneCount => apps.where((a) => a.done).length;

  factory SummaryDevice.fromJson(Map<String, dynamic> j) {
    final rawApps =
        (j['apps'] ?? j['records'] ?? j['items']) as List? ?? const [];
    return SummaryDevice(
      deviceId: j['device_id'] as String? ?? j['id'] as String? ?? '',
      name: j['name'] as String? ?? '未命名设备',
      apps: rawApps
          .whereType<Map>()
          .map((e) => SummaryApp.fromJson(Map<String, dynamic>.from(e)))
          .toList(),
    );
  }

  static List<SummaryDevice> parseList(dynamic json) {
    final raw = json is Map
        ? (json['devices'] ?? json['data'])
        : json;
    if (raw is! List) return const [];
    return raw
        .whereType<Map>()
        .map((e) => SummaryDevice.fromJson(Map<String, dynamic>.from(e)))
        .toList();
  }
}

class _DeviceCard extends StatelessWidget {
  final SummaryDevice device;
  const _DeviceCard(this.device);

  @override
  Widget build(BuildContext context) {
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Row(children: [
            const Icon(Icons.smartphone),
            const SizedBox(width: 8),
            Expanded(
              child: Text(device.name,
                  style: Theme.of(context).textTheme.titleMedium,
                  overflow: TextOverflow.ellipsis),
            ),
            Text('${device.doneCount}/${device.apps.length} 完成'),
          ]),
          const Divider(),
          for (final a in device.apps)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 4),
              child: Row(children: [
                Container(
                  width: 10,
                  height: 10,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: a.done
                        ? Colors.green
                        : a.status == CheckStatus.none
                            ? Colors.grey
                            : Colors.amber.shade700,
                  ),
                ),
                const SizedBox(width: 8),
                Expanded(
                    child: Text(a.label, overflow: TextOverflow.ellipsis)),
                if (a.remoteTriggered)
                  const Padding(
                    padding: EdgeInsets.only(right: 6),
                    child: Text('远程',
                        style: TextStyle(fontSize: 11, color: Colors.teal)),
                  ),
                Text('×${a.openCount}'),
                const SizedBox(width: 4),
                _RemoteLaunchButton(
                    deviceId: device.deviceId, packageName: a.packageName),
              ]),
            ),
        ]),
      ),
    );
  }
}

/// 主控端"远程打开"按钮：下发 launch 指令后轮询状态直至终态（SPEC §6.5）。
class _RemoteLaunchButton extends ConsumerStatefulWidget {
  final String deviceId;
  final String packageName;
  const _RemoteLaunchButton(
      {required this.deviceId, required this.packageName});

  @override
  ConsumerState<_RemoteLaunchButton> createState() =>
      _RemoteLaunchButtonState();
}

class _RemoteLaunchButtonState extends ConsumerState<_RemoteLaunchButton> {
  RemoteCommand? _command;
  bool _sending = false;
  Timer? _pollTimer;

  @override
  void dispose() {
    _pollTimer?.cancel();
    super.dispose();
  }

  ApiClient get _api {
    final s = ref.read(settingsProvider);
    return ApiClient(baseUrl: s.serverUrl, deviceId: s.deviceId);
  }

  Future<void> _send() async {
    if (_sending) return;
    setState(() {
      _sending = true;
      _command = null;
    });
    try {
      final cmd = await _api.postCommand(widget.deviceId,
          type: 'launch', packageName: widget.packageName);
      if (!mounted) return;
      setState(() => _command = cmd);
      if (!cmd.isTerminal) _startPolling();
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text('下发失败：$e')));
      }
    } finally {
      if (mounted) setState(() => _sending = false);
    }
  }

  void _startPolling() {
    _pollTimer?.cancel();
    var elapsed = 0;
    _pollTimer = Timer.periodic(const Duration(seconds: 3), (t) async {
      elapsed += 3;
      try {
        final list = await _api.getCommands(widget.deviceId, limit: 50);
        final cmd =
            list.where((c) => c.id == _command?.id).firstOrNull;
        if (!mounted) return;
        if (cmd != null) setState(() => _command = cmd);
        if (cmd == null || cmd.isTerminal || elapsed >= 90) t.cancel();
      } catch (_) {
        if (elapsed >= 90) t.cancel();
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    final cmd = _command;
    return Row(mainAxisSize: MainAxisSize.min, children: [
      if (cmd != null)
        Padding(
          padding: const EdgeInsets.only(right: 4),
          child: Text(
            cmd.statusText,
            style: TextStyle(
              fontSize: 11,
              color: switch (cmd.status) {
                'done' => Colors.green,
                'failed' || 'expired' => Colors.red,
                'skipped' => Colors.orange,
                _ => Colors.grey,
              },
            ),
          ),
        ),
      if (_sending)
        const SizedBox(
            width: 14,
            height: 14,
            child: CircularProgressIndicator(strokeWidth: 2))
      else
        InkWell(
          onTap: _send,
          borderRadius: BorderRadius.circular(4),
          child: const Padding(
            padding: EdgeInsets.symmetric(horizontal: 4, vertical: 2),
            child: Text('远程打开',
                style: TextStyle(fontSize: 12, color: Colors.teal)),
          ),
        ),
    ]);
  }
}
