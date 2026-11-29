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
/// [args] 为 §6.6 扩展参数（tap 的 x/y、swipe 的 x1..duration_ms、key 的 key）。
/// 约定嵌套在 `args` 字段下；同时平铺到顶层，兼容只做"未知字段透传"
/// 的服务端实现（SPEC §6.6：args 进 JSONObject 原样存取）。
Map<String, dynamic> commandRequestBody(
  String type, {
  String? packageName,
  Map<String, dynamic>? args,
}) =>
    {
      'type': type,
      'package_name': ?packageName,
      'args': ?args,
      ...?args,
    };

/// 构造 `ui_dump` 指令请求体（SPEC §6.7）。
Map<String, dynamic> uiDumpCommandBody() => commandRequestBody('ui_dump');

/// 构造 `macro` 批量动作指令请求体（SPEC §6.7）。
Map<String, dynamic> macroCommandBody(
  List<Map<String, dynamic>> steps, {
  String? expectPackage,
  bool? abortOnWindowChange,
}) =>
    commandRequestBody(
      'macro',
      args: {
        'steps': steps,
        'expect_package': ?expectPackage,
        'abort_on_window_change': ?abortOnWindowChange,
      },
    );

/// 被控端能力快照（SPEC §6.6/§6.7 POST/GET /devices/{id}/meta）。
/// screen_w/screen_h 为坐标空间：主控端把画面内坐标按此换算后被控端直接使用。
class DeviceMeta {
  final int screenW;
  final int screenH;
  final bool accessibility;
  final bool capture;
  final String? activePackage;
  final int? windowSeq;
  final List<String> capabilities;

  const DeviceMeta({
    required this.screenW,
    required this.screenH,
    this.accessibility = false,
    this.capture = false,
    this.activePackage,
    this.windowSeq,
    this.capabilities = const [],
  });

  bool hasCapability(String capability) => capabilities.contains(capability);

  factory DeviceMeta.fromJson(Map<String, dynamic> j) => DeviceMeta(
        screenW: (j['screen_w'] as num?)?.toInt() ?? 0,
        screenH: (j['screen_h'] as num?)?.toInt() ?? 0,
        accessibility: j['accessibility'] as bool? ?? false,
        capture: j['capture'] as bool? ?? false,
        activePackage: j['active_package'] as String?,
        windowSeq: (j['window_seq'] as num?)?.toInt(),
        capabilities: (j['capabilities'] as List?)
                ?.whereType<String>()
                .toList() ??
            const [],
      );
}

/// 把主控端画面内的本地坐标换算成被控端坐标（meta.screen_w/h 空间）。
/// [viewW/viewH] 为画面显示区域的像素尺寸（要求与帧图像同宽高比，
/// 页面侧用 AspectRatio/FittedBox 保证）。
({double x, double y}) scaleToDevicePoint({
  required double localX,
  required double localY,
  required double viewW,
  required double viewH,
  required int screenW,
  required int screenH,
}) {
  if (viewW <= 0 || viewH <= 0 || screenW <= 0 || screenH <= 0) {
    return (x: 0.0, y: 0.0);
  }
  return (
    x: localX * screenW / viewW,
    y: localY * screenH / viewH,
  );
}

/// 拖拽位移是否大到算 swipe（而不是 tap）。阈值按主控端显示像素计。
bool isSwipeDisplacement(double dx, double dy, {double minDistance = 24}) =>
    dx * dx + dy * dy >= minDistance * minDistance;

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
