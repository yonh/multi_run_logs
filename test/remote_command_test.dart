import 'package:flutter_test/flutter_test.dart';
import 'package:multi_run_logs/core/commands.dart';

void main() {
  group('RemoteCommand JSON 序列化 (SPEC §6.5)', () {
    test('fromJson 解析服务端返回字段', () {
      final cmd = RemoteCommand.fromJson({
        'id': 7,
        'type': 'launch',
        'package_name': 'com.example.app',
        'status': 'pending',
        'attempt': 2,
        'created_at': '2026-10-06T08:00:00Z',
        'expires_at': '2026-10-06T08:05:00Z',
      });
      expect(cmd.id, 7);
      expect(cmd.type, 'launch');
      expect(cmd.packageName, 'com.example.app');
      expect(cmd.status, 'pending');
      expect(cmd.attempt, 2);
      expect(cmd.createdAt, isNotNull);
      expect(cmd.expiresAt, isNotNull);
      expect(cmd.isTerminal, isFalse);
    });

    test('fromJson 缺省字段宽容解析', () {
      final cmd = RemoteCommand.fromJson({'id': 1, 'type': 'home'});
      expect(cmd.packageName, isNull);
      expect(cmd.status, 'pending');
      expect(cmd.attempt, 1);
      expect(cmd.detail, isNull);
    });

    test('commandRequestBody：home 无 package_name，launch 有', () {
      expect(commandRequestBody('home'), {'type': 'home'});
      expect(
        commandRequestBody('launch', packageName: 'com.x'),
        {'type': 'launch', 'package_name': 'com.x'},
      );
    });
  });

  group('指令状态机文案映射', () {
    test('终态判定：done/failed/skipped/expired', () {
      for (final s in ['done', 'failed', 'skipped', 'expired']) {
        expect(isTerminalCommandStatus(s), isTrue, reason: s);
      }
      for (final s in ['pending', 'accepted', null, 'weird']) {
        expect(isTerminalCommandStatus(s), isFalse, reason: '$s');
      }
    });

    test('statusText 每种状态有中文文案', () {
      expect(commandStatusText('pending'), '待下发');
      expect(commandStatusText('accepted'), '执行中');
      expect(commandStatusText('done'), '已完成');
      expect(commandStatusText('failed'), '失败');
      expect(commandStatusText('skipped'), '已跳过');
      expect(commandStatusText('expired'), '已过期');
      expect(commandStatusText(null), '未知');
    });
  });
}
