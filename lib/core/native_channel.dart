import 'package:flutter/services.dart';

import 'models.dart';

/// 与 MainActivity.kt 对应的 MethodChannel 封装。
class InstalledApp {
  final String packageName;
  final String label;
  const InstalledApp(this.packageName, this.label);
}

class NativeBridge {
  static const _ch = MethodChannel('com.example.multi_run_logs/native');

  Future<List<InstalledApp>> getInstalledApps() async {
    final list = await _ch.invokeListMethod<Map>('getInstalledApps');
    return (list ?? [])
        .map((m) => InstalledApp(
            m['packageName'] as String? ?? '', m['label'] as String? ?? ''))
        .where((a) => a.packageName.isNotEmpty)
        .toList();
  }

  Future<Uint8List?> getAppIcon(String packageName) async {
    try {
      return await _ch.invokeMethod<Uint8List>(
          'getAppIcon', {'packageName': packageName});
    } catch (_) {
      return null;
    }
  }

  Future<bool> launchApp(String packageName) async {
    try {
      return await _ch.invokeMethod<bool>(
              'launchApp', {'packageName': packageName}) ??
          false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> hasUsageAccess() async {
    try {
      return await _ch.invokeMethod<bool>('hasUsageAccess') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<void> openUsageAccessSettings() async {
    try {
      await _ch.invokeMethod('openUsageAccessSettings');
    } catch (_) {}
  }

  /// 查询 [startMs, endMs) 内监控包名的前台事件。
  Future<List<OpenEvent>> queryForegroundEvents(
    int startMs,
    int endMs,
    List<String> packages,
  ) async {
    if (packages.isEmpty) return const [];
    final list = await _ch.invokeListMethod<Map>('queryForegroundEvents', {
      'startMs': startMs,
      'endMs': endMs,
      'packages': packages,
    });
    return (list ?? [])
        .map((m) => OpenEvent(m['packageName'] as String? ?? '',
            (m['timeMs'] as num?)?.toInt() ?? 0))
        .where((e) => e.packageName.isNotEmpty && e.timeMs > 0)
        .toList();
  }
}
