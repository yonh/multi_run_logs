import 'package:flutter_test/flutter_test.dart';
import 'package:multi_run_logs/core/commands.dart';

void main() {
  group('实时远控指令请求体 (SPEC §6.6)', () {
    test('tap/swipe/key 的 args 嵌套进 args 字段', () {
      final body = commandRequestBody('tap', args: {'x': 540.0, 'y': 1200.0});
      expect(body['type'], 'tap');
      expect(body['args'], {'x': 540.0, 'y': 1200.0});
    });

    test('swipe 携带 x1/y1/x2/y2/duration_ms', () {
      final body = commandRequestBody('swipe', args: {
        'x1': 0.0,
        'y1': 100.0,
        'x2': 0.0,
        'y2': 500.0,
        'duration_ms': 300,
      });
      expect((body['args'] as Map)['duration_ms'], 300);
    });

    test('无 args 的旧指令不受影响', () {
      expect(commandRequestBody('home'), {'type': 'home'});
      expect(
        commandRequestBody('launch', packageName: 'com.x'),
        {'type': 'launch', 'package_name': 'com.x'},
      );
    });
  });

  group('坐标换算 scaleToDevicePoint', () {
    test('显示坐标按比例换算到设备屏幕空间', () {
      // 画面显示 360×800，设备屏幕 1080×2400 → ×3。
      final p = scaleToDevicePoint(
        localX: 180,
        localY: 400,
        viewW: 360,
        viewH: 800,
        screenW: 1080,
        screenH: 2400,
      );
      expect(p.x, closeTo(540, 1e-6));
      expect(p.y, closeTo(1200, 1e-6));
    });

    test('非等比拉伸时 x/y 分别按各自轴缩放', () {
      final p = scaleToDevicePoint(
        localX: 100,
        localY: 50,
        viewW: 200,
        viewH: 100,
        screenW: 1000,
        screenH: 400,
      );
      expect(p.x, closeTo(500, 1e-6));
      expect(p.y, closeTo(200, 1e-6));
    });

    test('非法尺寸返回原点不崩溃', () {
      final p = scaleToDevicePoint(
          localX: 1, localY: 1, viewW: 0, viewH: 0, screenW: 1080, screenH: 2400);
      expect(p.x, 0);
      expect(p.y, 0);
    });
  });

  group('滑动阈值 isSwipeDisplacement', () {
    test('位移超阈值判 swipe，不足判 tap', () {
      expect(isSwipeDisplacement(0, 0), isFalse);
      expect(isSwipeDisplacement(10, 10), isFalse); // ~14px < 24
      expect(isSwipeDisplacement(24, 0), isTrue);
      expect(isSwipeDisplacement(20, 20), isTrue); // ~28px
      expect(isSwipeDisplacement(-30, 0), isTrue); // 负方向也算
    });

    test('可自定义阈值', () {
      expect(isSwipeDisplacement(5, 0, minDistance: 4), isTrue);
      expect(isSwipeDisplacement(5, 0, minDistance: 6), isFalse);
    });
  });

  group('DeviceMeta 解析', () {
    test('fromJson 解析屏幕与能力字段', () {
      final m = DeviceMeta.fromJson({
        'screen_w': 1080,
        'screen_h': 2400,
        'accessibility': true,
        'capture': false,
      });
      expect(m.screenW, 1080);
      expect(m.screenH, 2400);
      expect(m.accessibility, isTrue);
      expect(m.capture, isFalse);
    });

    test('缺省字段宽容解析', () {
      final m = DeviceMeta.fromJson(const {});
      expect(m.screenW, 0);
      expect(m.accessibility, isFalse);
      expect(m.capture, isFalse);
    });
  });
}
