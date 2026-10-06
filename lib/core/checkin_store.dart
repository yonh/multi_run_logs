import 'dart:async';
import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/widgets.dart';

import 'api.dart';
import 'db.dart';
import 'models.dart';
import 'native_channel.dart';
import 'settings.dart';

/// 打卡核心状态：监控清单 + 当日记录 + 前台轮询 + 服务端同步。
/// 本地为权威状态，服务端只做聚合（SPEC §2）。
class CheckinStore extends ChangeNotifier with WidgetsBindingObserver {
  final LocalDb db;
  final NativeBridge native;
  final SettingsStore settings;

  CheckinStore({required this.db, required this.native, required this.settings});

  /// 监控清单（按 sort_order 排序）。
  List<TrackedApp> apps = [];

  /// 当日记录：packageName → DailyRecord。
  Map<String, DailyRecord> records = {};

  /// 当前记录的本地日期（跨天时重置）。
  String currentDate = todayStr();

  bool syncing = false;
  DateTime? lastSyncAt;
  String? lastSyncError;
  bool _appsDirty = true; // 首次同步必推一次清单
  bool _recordsDirty = false;
  bool _inited = false;
  // sqflite 只支持 Android/iOS；桌面端（macOS 主控）无本地库，
  // 首次 db 访问抛 MissingPluginException 时降级为纯内存（_dbOk=false）。
  bool _dbOk = true;
  bool get _platformSupported => !kIsWeb && Platform.isAndroid;
  Timer? _pollTimer;

  static const pollInterval = Duration(seconds: 30);

  Future<void> init() async {
    if (_inited) return;
    _inited = true;
    WidgetsBinding.instance.addObserver(this);
    try {
      apps = await db.loadTrackedApps();
      await _loadToday();
      await db.pruneRecordsBefore(
          dateStr(DateTime.now().subtract(const Duration(days: 30))));
    } catch (_) {
      // 桌面端无 sqflite 插件：内存态继续（远控/总览不依赖本地库）。
      _dbOk = false;
      apps = [];
      records = {};
    }
    notifyListeners();
    await refreshUsageAccess();
    await ensureRemoteService();
    unawaited(pollUsage());
    unawaited(syncNow());
    _pollTimer = Timer.periodic(pollInterval, (_) {
      unawaited(pollUsage());
      if (_recordsDirty || _appsDirty) unawaited(syncNow());
    });
  }

  Future<void> _loadToday() async {
    currentDate = todayStr();
    records = {
      for (final r in await db.loadRecords(currentDate)) r.packageName: r,
    };
  }

  /// 跨天处理：日期变化后当日记录归零（以设备本地日期为准）。
  Future<void> _ensureDate() async {
    if (todayStr() == currentDate) return;
    records = {};
    _recordsDirty = true;
    await _loadToday();
  }

  // ---------- 查询 ----------

  List<TrackedApp> get enabledApps =>
      apps.where((a) => a.enabled).toList(growable: false);

  DailyRecord recordOf(String packageName) =>
      records[packageName] ?? DailyRecord.empty(currentDate, packageName);

  /// 今日完成判定（依各 App 自身 mode）。
  bool isAppDone(TrackedApp a) => isDone(a.mode, recordOf(a.packageName).status);

  int get doneCount => enabledApps.where(isAppDone).length;
  int get totalCount => enabledApps.length;

  // ---------- 打开检测 ----------

  Future<void> refreshUsageAccess() async {
    settings.setUsageAccess(await native.hasUsageAccess());
  }

  /// 轮询当日前台事件并重算 open_count（幂等全量重算，不重复计数）。
  Future<void> pollUsage() async {
    // 桌面端无 UsageStats/本地库语义，直接跳过。
    if (!_platformSupported || !_dbOk) return;
    await _ensureDate();
    if (!settings.hasUsageAccess) {
      await refreshUsageAccess();
      if (!settings.hasUsageAccess) return;
    }
    final pkgs = enabledApps.map((a) => a.packageName).toList();
    if (pkgs.isEmpty) return;
    final events = await native.queryForegroundEvents(
        dayStartMs(), DateTime.now().millisecondsSinceEpoch, pkgs);
    final summary = summarizeEvents(currentDate, events);
    var changed = false;
    for (final pkg in pkgs) {
      final summed = summary[pkg];
      if (summed == null) continue;
      final existing = records[pkg];
      if (existing == null) {
        records[pkg] = summed;
        await db.upsertRecord(summed);
        changed = true;
      } else {
        final merged = mergeRecords(existing, summed);
        if (merged.openCount != existing.openCount ||
            merged.status != existing.status) {
          records[pkg] = merged;
          await db.upsertRecord(merged);
          changed = true;
        }
      }
    }
    if (await _applyRemoteMarks()) changed = true;
    if (changed) {
      _recordsDirty = true;
      notifyListeners();
      unawaited(syncNow());
    }
  }

  /// 消费 Kotlin 侧 RemoteService 写入的远程触发标记（"date|pkg"），
  /// 命中当日记录则置 remoteTriggered 并持久化（SPEC §6.5）。
  Future<bool> _applyRemoteMarks() async {
    final marks = await native.consumeRemoteMarks();
    var changed = false;
    for (final m in marks) {
      if (m.date != currentDate) continue;
      final r = records[m.packageName];
      if (r == null || r.remoteTriggered) continue;
      r.remoteTriggered = true;
      await db.upsertRecord(r);
      changed = true;
    }
    return changed;
  }

  /// 按设置开关启动/停止被控端远程指令前台服务（仅 Android 有意义）。
  Future<void> ensureRemoteService() async {
    if (!_platformSupported) return;
    if (settings.remoteEnabled) {
      await native.startRemoteService();
    } else {
      await native.stopRemoteService();
    }
  }

  // ---------- 用户操作 ----------

  /// 拉起目标 App，并在稍后复查前台事件（SPEC §5 轮询时机）。
  Future<bool> launchApp(String packageName) async {
    final ok = await native.launchApp(packageName);
    if (ok) {
      for (final delay in const [5, 15]) {
        Timer(Duration(seconds: delay), () => unawaited(pollUsage()));
      }
    }
    return ok;
  }

  /// manual 模式确认打卡。
  Future<void> confirm(String packageName) async {
    await _ensureDate();
    final r = recordOf(packageName);
    if (r.status == CheckStatus.confirmed) return;
    applyConfirm(r, DateTime.now());
    records[packageName] = r;
    if (_dbOk) await db.upsertRecord(r);
    _recordsDirty = true;
    notifyListeners();
    unawaited(syncNow());
  }

  // ---------- 监控清单管理 ----------

  Future<void> addApp(InstalledApp app) async {
    if (apps.any((a) => a.packageName == app.packageName)) return;
    final maxOrder =
        apps.isEmpty ? 0 : apps.map((a) => a.sortOrder).reduce((a, b) => a > b ? a : b);
    final t = TrackedApp(
        packageName: app.packageName, label: app.label, sortOrder: maxOrder + 1);
    apps = [...apps, t];
    if (_dbOk) await db.upsertTrackedApp(t);
    _appsDirty = true;
    notifyListeners();
    unawaited(syncNow());
  }

  Future<void> removeApp(String packageName) async {
    apps = apps.where((a) => a.packageName != packageName).toList();
    records.remove(packageName);
    if (_dbOk) await db.deleteTrackedApp(packageName);
    _appsDirty = true;
    notifyListeners();
    unawaited(syncNow());
  }

  Future<void> setMode(String packageName, CheckMode mode) async {
    final a = apps.firstWhere((e) => e.packageName == packageName,
        orElse: () => TrackedApp(packageName: packageName, label: ''));
    if (a.label.isEmpty) return;
    a.mode = mode;
    if (_dbOk) await db.upsertTrackedApp(a);
    _appsDirty = true;
    notifyListeners();
    unawaited(syncNow());
  }

  Future<void> setEnabled(String packageName, bool enabled) async {
    final a = apps.firstWhere((e) => e.packageName == packageName,
        orElse: () => TrackedApp(packageName: packageName, label: ''));
    if (a.label.isEmpty) return;
    a.enabled = enabled;
    if (_dbOk) await db.upsertTrackedApp(a);
    _appsDirty = true;
    notifyListeners();
    unawaited(syncNow());
  }

  // ---------- 同步 ----------

  ApiClient _api() =>
      ApiClient(baseUrl: settings.serverUrl, deviceId: settings.deviceId);

  /// 推送设备信息 / 清单变更 / 当日记录；失败静默留待下次（离线可用）。
  Future<void> syncNow() async {
    if (syncing) return;
    syncing = true;
    lastSyncError = null;
    notifyListeners();
    try {
      final api = _api();
      await api.putDevice(settings.deviceName);
      if (_appsDirty) {
        await api.putApps(apps);
        _appsDirty = false;
      }
      // 记录总是推一次（服务端幂等 upsert，成本极低）。
      await api.postSync(currentDate, records.values.toList());
      _recordsDirty = false;
      lastSyncAt = DateTime.now();
    } catch (e) {
      lastSyncError = e.toString();
    } finally {
      syncing = false;
      notifyListeners();
    }
  }

  /// 下拉刷新：重新检测权限 + 轮询 + 同步。
  Future<void> refreshAll() async {
    await refreshUsageAccess();
    await pollUsage();
    await syncNow();
  }

  // ---------- 生命周期 ----------

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.resumed) {
      unawaited(refreshAll());
    }
  }

  @override
  void dispose() {
    _pollTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }
}
