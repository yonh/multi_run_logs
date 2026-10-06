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

  // ---------- 远程指令（SPEC §6.5） ----------

  Future<bool> canDrawOverlays() async {
    try {
      return await _ch.invokeMethod<bool>('canDrawOverlays') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<void> openOverlaySettings() async {
    try {
      await _ch.invokeMethod('openOverlaySettings');
    } catch (_) {}
  }

  Future<bool> hasNotificationPermission() async {
    try {
      return await _ch.invokeMethod<bool>('hasNotificationPermission') ?? true;
    } catch (_) {
      return true;
    }
  }

  /// Android 13+ 运行时申请通知权限；低版本/已授予返回 true。
  Future<bool> requestNotificationPermission() async {
    try {
      return await _ch.invokeMethod<bool>('requestNotificationPermission') ??
          true;
    } catch (_) {
      return false;
    }
  }

  Future<bool> startRemoteService() async {
    try {
      return await _ch.invokeMethod<bool>('startRemoteService') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> stopRemoteService() async {
    try {
      return await _ch.invokeMethod<bool>('stopRemoteService') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> isRemoteServiceRunning() async {
    try {
      return await _ch.invokeMethod<bool>('isRemoteServiceRunning') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// 取走并清空 Kotlin 侧写入的远程触发标记 ["YYYY-MM-DD|pkg", ...]。
  Future<List<({String date, String packageName})>>
      consumeRemoteMarks() async {
    try {
      final list = await _ch.invokeListMethod<String>('consumeRemoteMarks');
      return (list ?? [])
          .map((s) => s.split('|'))
          .where((p) => p.length == 2 && p[0].isNotEmpty && p[1].isNotEmpty)
          .map((p) => (date: p[0], packageName: p[1]))
          .toList();
    } catch (_) {
      return const [];
    }
  }
}
