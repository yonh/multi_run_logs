import 'package:flutter_test/flutter_test.dart';
import 'package:multi_run_logs/core/models.dart';

void main() {
  group('完成判定 isDone (SPEC §3)', () {
    test('auto 模式：opened 或 confirmed 即完成', () {
      expect(isDone(CheckMode.auto, CheckStatus.none), isFalse);
      expect(isDone(CheckMode.auto, CheckStatus.opened), isTrue);
      expect(isDone(CheckMode.auto, CheckStatus.confirmed), isTrue);
    });
    test('manual 模式：仅 confirmed 完成', () {
      expect(isDone(CheckMode.manual, CheckStatus.none), isFalse);
      expect(isDone(CheckMode.manual, CheckStatus.opened), isFalse);
      expect(isDone(CheckMode.manual, CheckStatus.confirmed), isTrue);
    });
  });

  group('applyOpen / applyConfirm', () {
    test('applyOpen 计数并升级 none→opened，记录首末时间', () {
      final r = DailyRecord.empty('2026-10-05', 'com.x');
      final t1 = DateTime(2026, 10, 5, 9);
      final t2 = DateTime(2026, 10, 5, 12);
      applyOpen(r, t1);
      applyOpen(r, t2);
      expect(r.openCount, 2);
      expect(r.status, CheckStatus.opened);
      expect(r.firstOpenAt, t1);
      expect(r.lastOpenAt, t2);
    });

    test('manual 确认后 applyOpen 不降级 confirmed', () {
      final r = DailyRecord.empty('2026-10-05', 'com.x');
      applyOpen(r, DateTime(2026, 10, 5, 9));
      applyConfirm(r, DateTime(2026, 10, 5, 10));
      applyOpen(r, DateTime(2026, 10, 5, 11));
      expect(r.status, CheckStatus.confirmed);
      expect(r.openCount, 2);
    });
  });

  group('冲突合并 mergeRecords (SPEC §4)', () {
    DailyRecord rec(int count, CheckStatus s) => DailyRecord(
        date: '2026-10-05',
        packageName: 'com.x',
        openCount: count,
        status: s);

    test('open_count 取较大值', () {
      final m = mergeRecords(rec(2, CheckStatus.opened), rec(5, CheckStatus.opened));
      expect(m.openCount, 5);
    });

    test('status 取更"完成"的值：confirmed > opened > none', () {
      // 服务端已有 confirmed，本地推 opened —— 不得降级
      expect(
          mergeRecords(rec(1, CheckStatus.opened), rec(1, CheckStatus.confirmed))
              .status,
          CheckStatus.confirmed);
      expect(
          mergeRecords(rec(1, CheckStatus.confirmed), rec(1, CheckStatus.opened))
              .status,
          CheckStatus.confirmed);
      expect(
          mergeRecords(rec(0, CheckStatus.none), rec(1, CheckStatus.opened))
              .status,
          CheckStatus.opened);
    });

    test('first 取较早、last 取较新', () {
      final a = DailyRecord(
          date: 'd',
          packageName: 'p',
          firstOpenAt: DateTime(2026, 10, 5, 9),
          lastOpenAt: DateTime(2026, 10, 5, 10));
      final b = DailyRecord(
          date: 'd',
          packageName: 'p',
          firstOpenAt: DateTime(2026, 10, 5, 8),
          lastOpenAt: DateTime(2026, 10, 5, 9, 30));
      final m = mergeRecords(a, b);
      expect(m.firstOpenAt, DateTime(2026, 10, 5, 8));
      expect(m.lastOpenAt, DateTime(2026, 10, 5, 10));
    });
  });

  group('summarizeEvents 事件聚合', () {
    test('按包名计数，幂等（重复喂同一批事件结果一致）', () {
      final events = [
        const OpenEvent('com.a', 1000),
        const OpenEvent('com.b', 2000),
        const OpenEvent('com.a', 3000),
      ];
      final s1 = summarizeEvents('2026-10-05', events);
      final s2 = summarizeEvents('2026-10-05', events);
      expect(s1['com.a']!.openCount, 2);
      expect(s1['com.b']!.openCount, 1);
      expect(s1['com.a']!.status, CheckStatus.opened);
      expect(s1['com.a']!.firstOpenAt!.millisecondsSinceEpoch, 1000);
      expect(s1['com.a']!.lastOpenAt!.millisecondsSinceEpoch, 3000);
      expect(s2['com.a']!.openCount, s1['com.a']!.openCount);
    });
  });

  group('序列化', () {
    test('DailyRecord toJson/fromJson 往返（含 null 字段）', () {
      final r = DailyRecord(
        date: '2026-10-05',
        packageName: 'com.x',
        openCount: 3,
        firstOpenAt: DateTime.utc(2026, 10, 5, 1),
        lastOpenAt: DateTime.utc(2026, 10, 5, 2),
        status: CheckStatus.confirmed,
        confirmedAt: DateTime.utc(2026, 10, 5, 3),
      );
      final back = DailyRecord.fromJson(r.toJson());
      expect(back.date, r.date);
      expect(back.packageName, r.packageName);
      expect(back.openCount, 3);
      expect(back.status, CheckStatus.confirmed);
      expect(back.confirmedAt, isNotNull);

      final empty = DailyRecord.fromJson(
          DailyRecord.empty('2026-10-05', 'com.y').toJson());
      expect(empty.status, CheckStatus.none);
      expect(empty.firstOpenAt, isNull);
      expect(empty.confirmedAt, isNull);
    });

    test('TrackedApp toJson/fromJson 往返', () {
      final a = TrackedApp(
          packageName: 'com.z',
          label: '应用Z',
          mode: CheckMode.manual,
          enabled: false,
          sortOrder: 7);
      final back = TrackedApp.fromJson(a.toJson());
      expect(back.packageName, 'com.z');
      expect(back.label, '应用Z');
      expect(back.mode, CheckMode.manual);
      expect(back.enabled, isFalse);
      expect(back.sortOrder, 7);
    });
  });

  test('dateStr / todayStr 本地日期格式', () {
    expect(dateStr(DateTime(2026, 2, 3)), '2026-02-03');
    expect(todayStr().length, 10);
    expect(dayStartMs(DateTime(2026, 2, 3, 15)),
        DateTime(2026, 2, 3).millisecondsSinceEpoch);
  });
}
