// 数据模型与打卡判定 / 合并逻辑（纯 Dart，便于单测）。
// 字段命名遵循 docs/SPEC.md §3。

/// 打卡模式：auto=打开即完成；manual=打开后需手工确认。
enum CheckMode { auto, manual }

/// 当日状态：none=未打开；opened=已打开；confirmed=已确认完成。
enum CheckStatus { none, opened, confirmed }

CheckMode checkModeFromString(String? s) =>
    s == 'manual' ? CheckMode.manual : CheckMode.auto;

CheckStatus checkStatusFromString(String? s) => switch (s) {
      'opened' => CheckStatus.opened,
      'confirmed' => CheckStatus.confirmed,
      _ => CheckStatus.none,
    };

/// 状态"完成度"排序：confirmed > opened > none（与 SPEC §4 sync 冲突规则一致）。
int statusRank(CheckStatus s) => switch (s) {
      CheckStatus.none => 0,
      CheckStatus.opened => 1,
      CheckStatus.confirmed => 2,
    };

/// 当日完成判定（SPEC §3）：
/// auto → opened 或 confirmed 即完成；manual → 必须 confirmed。
bool isDone(CheckMode mode, CheckStatus status) => switch (mode) {
      CheckMode.auto =>
        status == CheckStatus.opened || status == CheckStatus.confirmed,
      CheckMode.manual => status == CheckStatus.confirmed,
    };

String isoOf(DateTime t) => t.toIso8601String();

DateTime? parseIso(String? s) =>
    s == null || s.isEmpty ? null : DateTime.tryParse(s);

/// 本地日期字符串 "YYYY-MM-DD"。
String dateStr(DateTime t) =>
    '${t.year.toString().padLeft(4, '0')}-${t.month.toString().padLeft(2, '0')}-${t.day.toString().padLeft(2, '0')}';

String todayStr() => dateStr(DateTime.now());

/// 某个本地日期的零点毫秒时间戳。
int dayStartMs([DateTime? now]) {
  final n = now ?? DateTime.now();
  return DateTime(n.year, n.month, n.day).millisecondsSinceEpoch;
}

/// 被监控的目标 App（每台设备自己的清单，SPEC §3 TrackedApp）。
class TrackedApp {
  final String packageName;
  String label;
  CheckMode mode;
  bool enabled;
  int sortOrder;

  TrackedApp({
    required this.packageName,
    required this.label,
    this.mode = CheckMode.auto,
    this.enabled = true,
    this.sortOrder = 0,
  });

  Map<String, dynamic> toJson() => {
        'package_name': packageName,
        'label': label,
        'mode': mode.name,
        'enabled': enabled,
        'sort_order': sortOrder,
      };

  factory TrackedApp.fromJson(Map<String, dynamic> j) => TrackedApp(
        packageName: j['package_name'] as String? ?? '',
        label: j['label'] as String? ?? '',
        mode: checkModeFromString(j['mode'] as String?),
        enabled: j['enabled'] as bool? ?? true,
        sortOrder: (j['sort_order'] as num?)?.toInt() ?? 0,
      );

  Map<String, dynamic> toRow() => {
        'package_name': packageName,
        'label': label,
        'mode': mode.name,
        'enabled': enabled ? 1 : 0,
        'sort_order': sortOrder,
      };

  factory TrackedApp.fromRow(Map<String, dynamic> r) => TrackedApp(
        packageName: r['package_name'] as String,
        label: r['label'] as String? ?? '',
        mode: checkModeFromString(r['mode'] as String?),
        enabled: (r['enabled'] as int? ?? 1) == 1,
        sortOrder: r['sort_order'] as int? ?? 0,
      );
}

/// 每日记录（SPEC §3 DailyRecord）。
class DailyRecord {
  final String date;
  final String packageName;
  int openCount;
  DateTime? firstOpenAt;
  DateTime? lastOpenAt;
  CheckStatus status;
  DateTime? confirmedAt;

  /// 是否由远程指令拉起触发（SPEC §6.5，随 sync 上行）。
  bool remoteTriggered;

  DailyRecord({
    required this.date,
    required this.packageName,
    this.openCount = 0,
    this.firstOpenAt,
    this.lastOpenAt,
    this.status = CheckStatus.none,
    this.confirmedAt,
    this.remoteTriggered = false,
  });

  factory DailyRecord.empty(String date, String packageName) =>
      DailyRecord(date: date, packageName: packageName);

  Map<String, dynamic> toJson() => {
        'date': date,
        'package_name': packageName,
        'open_count': openCount,
        'first_open_at': firstOpenAt == null ? null : isoOf(firstOpenAt!),
        'last_open_at': lastOpenAt == null ? null : isoOf(lastOpenAt!),
        'status': status.name,
        'confirmed_at': confirmedAt == null ? null : isoOf(confirmedAt!),
        'remote_triggered': remoteTriggered,
      };

  factory DailyRecord.fromJson(Map<String, dynamic> j) => DailyRecord(
        date: j['date'] as String? ?? '',
        packageName: j['package_name'] as String? ?? '',
        openCount: (j['open_count'] as num?)?.toInt() ?? 0,
        firstOpenAt: parseIso(j['first_open_at'] as String?),
        lastOpenAt: parseIso(j['last_open_at'] as String?),
        status: checkStatusFromString(j['status'] as String?),
        confirmedAt: parseIso(j['confirmed_at'] as String?),
        remoteTriggered: j['remote_triggered'] as bool? ?? false,
      );

  Map<String, dynamic> toRow() => {
        'date': date,
        'package_name': packageName,
        'open_count': openCount,
        'first_open_at':
            firstOpenAt == null ? null : isoOf(firstOpenAt!.toUtc()),
        'last_open_at':
            lastOpenAt == null ? null : isoOf(lastOpenAt!.toUtc()),
        'status': status.name,
        'confirmed_at':
            confirmedAt == null ? null : isoOf(confirmedAt!.toUtc()),
        'remote_triggered': remoteTriggered ? 1 : 0,
      };

  factory DailyRecord.fromRow(Map<String, dynamic> r) => DailyRecord(
        date: r['date'] as String,
        packageName: r['package_name'] as String,
        openCount: r['open_count'] as int? ?? 0,
        firstOpenAt: parseIso(r['first_open_at'] as String?),
        lastOpenAt: parseIso(r['last_open_at'] as String?),
        status: checkStatusFromString(r['status'] as String?),
        confirmedAt: parseIso(r['confirmed_at'] as String?),
        remoteTriggered: (r['remote_triggered'] as int? ?? 0) == 1,
      );
}

/// 检测到一次前台打开：计数 +1、更新首末时间；
/// none → opened，但绝不降级 confirmed（manual 确认后不被覆盖）。
void applyOpen(DailyRecord r, DateTime t) {
  r.openCount += 1;
  if (r.firstOpenAt == null || t.isBefore(r.firstOpenAt!)) r.firstOpenAt = t;
  if (r.lastOpenAt == null || t.isAfter(r.lastOpenAt!)) r.lastOpenAt = t;
  if (statusRank(r.status) < statusRank(CheckStatus.opened)) {
    r.status = CheckStatus.opened;
  }
}

/// 手工确认打卡。
void applyConfirm(DailyRecord r, DateTime t) {
  r.status = CheckStatus.confirmed;
  r.confirmedAt = t;
}

/// 冲突合并（与 SPEC §4 sync 规则一致的本地实现）：
/// open_count 取较大值；status 取更"完成"的值；
/// first_open_at 取较早，last_open_at/confirmed_at 取较新值。
DailyRecord mergeRecords(DailyRecord a, DailyRecord b) {
  assert(a.date == b.date && a.packageName == b.packageName);
  final status = statusRank(a.status) >= statusRank(b.status)
      ? a.status
      : b.status;
  DateTime? earlier(DateTime? x, DateTime? y) =>
      (x == null || (y != null && y.isBefore(x))) ? y : x;
  DateTime? later(DateTime? x, DateTime? y) =>
      (x == null || (y != null && y.isAfter(x))) ? y : x;
  return DailyRecord(
    date: a.date,
    packageName: a.packageName,
    openCount: a.openCount > b.openCount ? a.openCount : b.openCount,
    firstOpenAt: earlier(a.firstOpenAt, b.firstOpenAt),
    lastOpenAt: later(a.lastOpenAt, b.lastOpenAt),
    status: status,
    confirmedAt: later(a.confirmedAt, b.confirmedAt),
    remoteTriggered: a.remoteTriggered || b.remoteTriggered,
  );
}

/// 从原生侧传回的一条前台事件。
class OpenEvent {
  final String packageName;
  final int timeMs;
  const OpenEvent(this.packageName, this.timeMs);

  DateTime get time => DateTime.fromMillisecondsSinceEpoch(timeMs);
}

/// 把当日前台事件聚合为 (packageName → 计数/首末时间)。
/// 幂等：从零点起全量重算，重复轮询不会重复计数。
Map<String, DailyRecord> summarizeEvents(
  String date,
  Iterable<OpenEvent> events,
) {
  final out = <String, DailyRecord>{};
  for (final e in events) {
    final r = out.putIfAbsent(
        e.packageName, () => DailyRecord.empty(date, e.packageName));
    applyOpen(r, e.time);
  }
  return out;
}
