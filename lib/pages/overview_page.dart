import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/models.dart';
import '../state/providers.dart';

/// 总览（master）页：GET /api/v1/summary，按设备分组展示。
/// SPEC 未规定确切响应结构，这里做宽容解析：
/// 顶层接受 {devices:[...]} 或直接 [...]；
/// 设备条目接受 apps/records/items 任一字段作为状态数组。
class OverviewPage extends ConsumerWidget {
  const OverviewPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final summary = ref.watch(summaryProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('总览')),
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

  SummaryApp({
    required this.packageName,
    required this.label,
    required this.mode,
    required this.status,
    required this.openCount,
    required this.done,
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
                Text('×${a.openCount}'),
              ]),
            ),
        ]),
      ),
    );
  }
}
