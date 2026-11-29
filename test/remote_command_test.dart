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

    test('uiDumpCommandBody 与 macroCommandBody 构造 (SPEC §6.7)', () {
      expect(uiDumpCommandBody(), {'type': 'ui_dump'});

      final body = macroCommandBody(
        [
          {'type': 'tap', 'x': 100, 'y': 200, 'delay_ms': 150},
          {'type': 'wait', 'ms': 300},
          {'type': 'key', 'key': 'back'},
        ],
        expectPackage: 'com.example.target',
        abortOnWindowChange: true,
      );
      expect(body['type'], 'macro');
      expect(body['expect_package'], 'com.example.target');
      expect(body['abort_on_window_change'], isTrue);
      expect((body['steps'] as List).length, 3);
      expect((body['args'] as Map<String, dynamic>)['expect_package'],
          'com.example.target');

      final minimal = macroCommandBody([
        {'type': 'wait', 'ms': 50},
      ]);
      expect(minimal.containsKey('expect_package'), isFalse);
      expect(minimal.containsKey('abort_on_window_change'), isFalse);
    });

    test('DeviceMeta 解析可选字段 active_package / window_seq / capabilities', () {
      final legacy = DeviceMeta.fromJson({
        'screen_w': 1080,
        'screen_h': 2400,
        'accessibility': true,
        'capture': false,
      });
      expect(legacy.screenW, 1080);
      expect(legacy.screenH, 2400);
      expect(legacy.accessibility, isTrue);
      expect(legacy.capture, isFalse);
      expect(legacy.activePackage, isNull);
      expect(legacy.windowSeq, isNull);
      expect(legacy.capabilities, isEmpty);
      expect(legacy.hasCapability('macro'), isFalse);

      final modern = DeviceMeta.fromJson({
        'screen_w': 1080,
        'screen_h': 2400,
        'accessibility': true,
        'capture': true,
        'active_package': 'com.example.shop',
        'window_seq': 42,
        'capabilities': ['macro', 'ui_dump'],
      });
      expect(modern.activePackage, 'com.example.shop');
      expect(modern.windowSeq, 42);
      expect(modern.capabilities, ['macro', 'ui_dump']);
      expect(modern.hasCapability('macro'), isTrue);
      expect(modern.hasCapability('ui_dump'), isTrue);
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
