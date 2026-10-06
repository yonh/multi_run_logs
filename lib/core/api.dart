import 'dart:convert';

import 'package:http/http.dart' as http;

import 'commands.dart';
import 'models.dart';

/// SPEC §4 REST 客户端。header 带 X-Device-Id。
class ApiClient {
  final String baseUrl;
  final String deviceId;
  final http.Client _client;

  ApiClient({required this.baseUrl, required this.deviceId, http.Client? client})
      : _client = client ?? http.Client();

  Map<String, String> get _headers => {
        'X-Device-Id': deviceId,
        'Content-Type': 'application/json',
      };

  Uri _u(String path, [Map<String, String>? query]) =>
      Uri.parse('$baseUrl/api/v1$path').replace(queryParameters: query);

  Map<String, dynamic> _decode(http.Response r) {
    if (r.statusCode >= 400) {
      String msg = 'HTTP ${r.statusCode}';
      try {
        final j = jsonDecode(r.body);
        if (j is Map && j['error'] != null) msg = '$msg: ${j['error']}';
      } catch (_) {}
      throw ApiException(msg);
    }
    final j = jsonDecode(r.body);
    return j is Map<String, dynamic> ? j : {'data': j};
  }

  /// PUT /devices/{id}  upsert 设备。
  Future<Map<String, dynamic>> putDevice(String name) async {
    final r = await _client
        .put(_u('/devices/$deviceId'),
            headers: _headers, body: jsonEncode({'name': name}))
        .timeout(const Duration(seconds: 8));
    return _decode(r);
  }

  /// PUT /devices/{id}/apps  整体替换监控清单。
  Future<List<dynamic>> putApps(List<TrackedApp> apps) async {
    final r = await _client
        .put(_u('/devices/$deviceId/apps'),
            headers: _headers,
            body: jsonEncode({'apps': apps.map((a) => a.toJson()).toList()}))
        .timeout(const Duration(seconds: 8));
    final j = _decode(r);
    return j['apps'] as List? ?? const [];
  }

  /// GET /devices/{id}/apps  读回监控清单。
  Future<List<TrackedApp>> getApps() async {
    final r = await _client
        .get(_u('/devices/$deviceId/apps'), headers: _headers)
        .timeout(const Duration(seconds: 8));
    final j = _decode(r);
    final list = (j['apps'] ?? j['data']) as List? ?? const [];
    return list
        .whereType<Map>()
        .map((e) => TrackedApp.fromJson(Map<String, dynamic>.from(e)))
        .toList();
  }

  /// POST /devices/{id}/sync  上传当日记录。
  Future<void> postSync(String date, List<DailyRecord> records) async {
    final r = await _client
        .post(_u('/devices/$deviceId/sync'),
            headers: _headers,
            body: jsonEncode({
              'date': date,
              'records': records.map((e) => e.toJson()).toList(),
            }))
        .timeout(const Duration(seconds: 8));
    _decode(r);
  }

  /// GET /devices/{id}/status?date=  本设备当日各 App 状态。
  Future<Map<String, dynamic>> getStatus(String date) async {
    final r = await _client
        .get(_u('/devices/$deviceId/status', {'date': date}),
            headers: _headers)
        .timeout(const Duration(seconds: 8));
    return _decode(r);
  }

  /// GET /summary?date=  所有设备总览（宽容解析，见 overview 页）。
  Future<dynamic> getSummary(String date) async {
    final r = await _client
        .get(_u('/summary', {'date': date}), headers: _headers)
        .timeout(const Duration(seconds: 8));
    if (r.statusCode >= 400) {
      _decode(r); // throws
    }
    return jsonDecode(r.body);
  }

  // ---------- 远程指令（SPEC §6.5） ----------

  Map<String, String> _headersWithToken(String? adminToken) => {
        ..._headers,
        if (adminToken != null && adminToken.isNotEmpty)
          'X-Admin-Token': adminToken,
      };

  /// POST /devices/{targetDeviceId}/commands  下发指令（201 → RemoteCommand）。
  Future<RemoteCommand> postCommand(
    String targetDeviceId, {
    required String type,
    String? packageName,
    String? adminToken,
  }) async {
    final r = await _client
        .post(_u('/devices/$targetDeviceId/commands'),
            headers: _headersWithToken(adminToken),
            body: jsonEncode(commandRequestBody(type, packageName: packageName)))
        .timeout(const Duration(seconds: 8));
    return RemoteCommand.fromJson(_decode(r));
  }

  /// GET /devices/{targetDeviceId}/commands?state=&limit=  主控端查历史/进度。
  Future<List<RemoteCommand>> getCommands(
    String targetDeviceId, {
    String? state,
    int limit = 50,
    String? adminToken,
  }) async {
    final r = await _client
        .get(_u('/devices/$targetDeviceId/commands', {
          if (state != null && state.isNotEmpty) 'state': state,
          'limit': '$limit',
        }), headers: _headersWithToken(adminToken))
        .timeout(const Duration(seconds: 8));
    final j = _decode(r);
    final list = (j['commands'] ?? j['data']) as List? ?? const [];
    return list
        .whereType<Map>()
        .map((e) => RemoteCommand.fromJson(Map<String, dynamic>.from(e)))
        .toList();
  }

  Future<bool> health() async {
    try {
      final r = await _client
          .get(_u('/health'), headers: _headers)
          .timeout(const Duration(seconds: 5));
      return r.statusCode == 200;
    } catch (_) {
      return false;
    }
  }
}

class ApiException implements Exception {
  final String message;
  ApiException(this.message);
  @override
  String toString() => message;
}
