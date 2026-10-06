import 'package:path/path.dart' as p;
import 'package:sqflite/sqflite.dart';

import 'models.dart';

/// 本地持久化：监控清单 + 每日记录（客户端持有权威状态）。
class LocalDb {
  static const _name = 'multi_run_logs.db';
  Database? _db;

  Future<Database> get db async => _db ??= await _open();

  Future<Database> _open() async {
    final dir = await getDatabasesPath();
    return openDatabase(
      p.join(dir, _name),
      version: 2,
      onUpgrade: (db, oldV, newV) async {
        if (oldV < 2) {
          await db.execute(
              'ALTER TABLE daily_records ADD COLUMN remote_triggered INTEGER NOT NULL DEFAULT 0');
        }
      },
      onCreate: (db, v) async {
        await db.execute('''
          CREATE TABLE tracked_apps(
            package_name TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'auto',
            enabled INTEGER NOT NULL DEFAULT 1,
            sort_order INTEGER NOT NULL DEFAULT 0
          )''');
        await db.execute('''
          CREATE TABLE daily_records(
            date TEXT NOT NULL,
            package_name TEXT NOT NULL,
            open_count INTEGER NOT NULL DEFAULT 0,
            first_open_at TEXT,
            last_open_at TEXT,
            status TEXT NOT NULL DEFAULT 'none',
            confirmed_at TEXT,
            remote_triggered INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(date, package_name)
          )''');
      },
    );
  }

  // ---------- tracked_apps ----------

  Future<List<TrackedApp>> loadTrackedApps() async {
    final rows = await (await db)
        .query('tracked_apps', orderBy: 'sort_order, package_name');
    return rows.map(TrackedApp.fromRow).toList();
  }

  Future<void> upsertTrackedApp(TrackedApp app) async {
    await (await db).insert('tracked_apps', app.toRow(),
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<void> deleteTrackedApp(String packageName) async {
    await (await db).delete('tracked_apps',
        where: 'package_name = ?', whereArgs: [packageName]);
  }

  // ---------- daily_records ----------

  Future<List<DailyRecord>> loadRecords(String date) async {
    final rows = await (await db).query('daily_records',
        where: 'date = ?', whereArgs: [date]);
    return rows.map(DailyRecord.fromRow).toList();
  }

  Future<void> upsertRecord(DailyRecord r) async {
    await (await db).insert('daily_records', r.toRow(),
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  /// 清理 N 天前的历史记录，防止无限增长。
  Future<void> pruneRecordsBefore(String date) async {
    await (await db)
        .delete('daily_records', where: 'date < ?', whereArgs: [date]);
  }
}
