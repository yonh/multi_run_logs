import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/services.dart';

import 'models.dart';

/// 与 MainActivity.kt 对应的 MethodChannel 封装。
/// 所有调用在非 Android 平台（macOS 桌面等）安全降级：
/// 不触碰通道直接返回默认值（桌面端没有对应原生实现）。
class InstalledApp {
  final String packageName;
  final String label;
  const InstalledApp(this.packageName, this.label);
}

class NativeBridge {
  static const _ch = MethodChannel('com.example.multi_run_logs/native');

  /// 原生侧实现只在 Android 存在。
  static bool get _supported => !kIsWeb && Platform.isAndroid;

  Future<List<InstalledApp>> getInstalledApps() async {
    if (!_supported) return const [];
    try {
      final list = await _ch.invokeListMethod<Map>('getInstalledApps');
      return (list ?? [])
          .map((m) => InstalledApp(
              m['packageName'] as String? ?? '', m['label'] as String? ?? ''))
          .where((a) => a.packageName.isNotEmpty)
          .toList();
    } catch (_) {
      return const [];
    }
  }

  Future<Uint8List?> getAppIcon(String packageName) async {
    if (!_supported) return null;
    try {
      return await _ch.invokeMethod<Uint8List>(
          'getAppIcon', {'packageName': packageName});
    } catch (_) {
      return null;
    }
  }

  Future<bool> launchApp(String packageName) async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>(
              'launchApp', {'packageName': packageName}) ??
          false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> hasUsageAccess() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('hasUsageAccess') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<void> openUsageAccessSettings() async {
    if (!_supported) return;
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
    if (!_supported || packages.isEmpty) return const [];
    try {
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
    } catch (_) {
      return const [];
    }
  }

  // ---------- 远程指令（SPEC §6.5） ----------

  Future<bool> canDrawOverlays() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('canDrawOverlays') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<void> openOverlaySettings() async {
    if (!_supported) return;
    try {
      await _ch.invokeMethod('openOverlaySettings');
    } catch (_) {}
  }

  Future<bool> hasNotificationPermission() async {
    if (!_supported) return true;
    try {
      return await _ch.invokeMethod<bool>('hasNotificationPermission') ?? true;
    } catch (_) {
      return true;
    }
  }

  /// Android 13+ 运行时申请通知权限；低版本/已授予返回 true。
  Future<bool> requestNotificationPermission() async {
    if (!_supported) return true;
    try {
      return await _ch.invokeMethod<bool>('requestNotificationPermission') ??
          true;
    } catch (_) {
      return false;
    }
  }

  Future<bool> startRemoteService() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('startRemoteService') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> stopRemoteService() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('stopRemoteService') ?? false;
    } catch (_) {
      return false;
    }
  }

  Future<bool> isRemoteServiceRunning() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('isRemoteServiceRunning') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// 取走并清空 Kotlin 侧写入的远程触发标记 ["YYYY-MM-DD|pkg", ...]。
  Future<List<({String date, String packageName})>>
      consumeRemoteMarks() async {
    if (!_supported) return const [];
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

  // ---------- 实时远控（SPEC §6.6） ----------

  /// 无障碍服务是否已被用户启用（Settings.Secure 检测）。
  Future<bool> isAccessibilityEnabled() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('isAccessibilityEnabled') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// 跳系统无障碍设置页。
  Future<void> openAccessibilitySettings() async {
    if (!_supported) return;
    try {
      await _ch.invokeMethod('openAccessibilitySettings');
    } catch (_) {}
  }

  /// 发起 MediaProjection 系统授权框；返回用户是否同意。
  /// 同意后 token 存原生侧 companion 并直接开始投屏。
  Future<bool> requestScreenCapture() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('requestScreenCapture') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// 是否已持有有效的投屏授权 token（本进程内）。
  Future<bool> isScreenCaptureGranted() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('isScreenCaptureGranted') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// 投屏推流是否运行中。
  Future<bool> isCapturing() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('isCapturing') ?? false;
    } catch (_) {
      return false;
    }
  }

  /// 停止投屏推流（token 保留，可再次 view_start）。
  Future<bool> stopScreenCapture() async {
    if (!_supported) return false;
    try {
      return await _ch.invokeMethod<bool>('stopScreenCapture') ?? false;
    } catch (_) {
      return false;
    }
  }
}
