import 'dart:typed_data';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_riverpod/legacy.dart';

import '../core/api.dart';
import '../core/checkin_store.dart';
import '../core/db.dart';
import '../core/models.dart';
import '../core/native_channel.dart';
import '../core/settings.dart';

/// 以下三个在 main() 中以实际实例 override。
final settingsProvider = Provider<SettingsStore>(
    (ref) => throw UnimplementedError('bootstrap in main'));
final dbProvider =
    Provider<LocalDb>((ref) => throw UnimplementedError('bootstrap in main'));
final nativeProvider =
    Provider<NativeBridge>((ref) => throw UnimplementedError('bootstrap in main'));

final checkinStoreProvider = ChangeNotifierProvider<CheckinStore>((ref) {
  final store = CheckinStore(
    db: ref.watch(dbProvider),
    native: ref.watch(nativeProvider),
    settings: ref.watch(settingsProvider),
  );
  store.init();
  return store;
});

ApiClient apiOf(Ref ref) {
  final s = ref.watch(settingsProvider);
  return ApiClient(baseUrl: s.serverUrl, deviceId: s.deviceId);
}

/// 已安装应用列表（监控管理 → 添加页用）。
final installedAppsProvider = FutureProvider<List<InstalledApp>>(
    (ref) => ref.watch(nativeProvider).getInstalledApps());

/// 应用图标（懒加载并缓存）。
final appIconProvider =
    FutureProvider.family<Uint8List?, String>((ref, packageName) {
  return ref.watch(nativeProvider).getAppIcon(packageName);
});

/// 总览页数据（下拉刷新时 invalidate）。
final summaryProvider =
    FutureProvider.autoDispose<dynamic>((ref) async {
  return apiOf(ref).getSummary(todayStr());
});
