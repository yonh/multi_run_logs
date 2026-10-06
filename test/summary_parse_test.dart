import 'package:flutter_test/flutter_test.dart';
import 'package:multi_run_logs/core/models.dart';
import 'package:multi_run_logs/pages/overview_page.dart';

void main() {
  group('总览响应宽容解析', () {
    test('{devices:[...]} 结构', () {
      final json = {
        'devices': [
          {
            'device_id': 'd1',
            'name': '小明的手机',
            'apps': [
              {
                'package_name': 'com.a',
                'label': '应用A',
                'mode': 'auto',
                'status': 'opened',
                'open_count': 2,
              },
              {
                'package_name': 'com.b',
                'label': '应用B',
                'mode': 'manual',
                'status': 'opened',
                'open_count': 1,
              },
            ],
          },
        ],
      };
      final devices = SummaryDevice.parseList(json);
      expect(devices, hasLength(1));
      expect(devices.first.name, '小明的手机');
      expect(devices.first.apps, hasLength(2));
      // auto+opened=完成；manual+opened=未完成
      expect(devices.first.doneCount, 1);
    });

    test('顶层数组 + records 字段 + done 显式字段', () {
      final json = [
        {
          'device_id': 'd2',
          'name': '手机2',
          'records': [
            {'package_name': 'com.c', 'label': 'C', 'mode': 'manual', 'status': 'confirmed', 'done': true},
          ],
        },
      ];
      final devices = SummaryDevice.parseList(json);
      expect(devices.first.doneCount, 1);
    });

    test('无 status 字段时默认为 none 且未完成', () {
      final app = SummaryApp.fromJson({'package_name': 'com.d'});
      expect(app.status, CheckStatus.none);
      expect(app.done, isFalse);
    });
  });
}
