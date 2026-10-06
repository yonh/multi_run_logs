// 远程指令模型与状态文案（SPEC §6.5，纯 Dart 便于单测）。

import 'models.dart';

/// 指令状态机：pending → accepted → done | failed | skipped | expired。
bool isTerminalCommandStatus(String? status) =>
    status == 'done' ||
    status == 'failed' ||
    status == 'skipped' ||
    status == 'expired';

/// 主控端 UI 状态回显文案。
String commandStatusText(String? status) => switch (status) {
      'pending' => '待下发',
      'accepted' => '执行中',
      'done' => '已完成',
      'failed' => '失败',
      'skipped' => '已跳过',
      'expired' => '已过期',
      _ => status ?? '未知',
    };

/// POST /devices/{id}/commands 的请求体。
Map<String, dynamic> commandRequestBody(String type, {String? packageName}) => {
      'type': type,
      'package_name': ?packageName,
    };

/// 服务端返回的一条远程指令。
class RemoteCommand {
  final int id;
  final String type;
  final String? packageName;
  final String status;
  final int attempt;
  final DateTime? createdAt;
  final DateTime? expiresAt;
  final String? detail;

  RemoteCommand({
    required this.id,
    required this.type,
    this.packageName,
    this.status = 'pending',
    this.attempt = 1,
    this.createdAt,
    this.expiresAt,
    this.detail,
  });

  bool get isTerminal => isTerminalCommandStatus(status);
  String get statusText => commandStatusText(status);

  factory RemoteCommand.fromJson(Map<String, dynamic> j) => RemoteCommand(
        id: (j['id'] as num?)?.toInt() ?? -1,
        type: j['type'] as String? ?? '',
        packageName: j['package_name'] as String?,
        status: j['status'] as String? ?? 'pending',
        attempt: (j['attempt'] as num?)?.toInt() ?? 1,
        createdAt: parseIso(j['created_at'] as String?),
        expiresAt: parseIso(j['expires_at'] as String?),
        detail: j['detail'] as String?,
      );

  Map<String, dynamic> toJson() => {
        'id': id,
        'type': type,
        if (packageName != null) 'package_name': packageName,
        'status': status,
        'attempt': attempt,
        'created_at': createdAt == null ? null : isoOf(createdAt!),
        'expires_at': expiresAt == null ? null : isoOf(expiresAt!),
        if (detail != null) 'detail': detail,
      };
}
