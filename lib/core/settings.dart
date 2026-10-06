import 'dart:io' show Platform;

import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'package:uuid/uuid.dart';

/// 设备身份与服务端设置（SharedPreferences 持久化）。
class SettingsStore extends ChangeNotifier {
  /// 默认服务端地址：Android 模拟器经 10.0.2.2 回环到宿主；
  /// 桌面等平台直接 localhost（10.0.2.2 仅对模拟器有效）。
  static String get defaultServerUrl =>
      Platform.isAndroid ? 'http://10.0.2.2:8080' : 'http://localhost:8080';
  static const _kDeviceId = 'device_id';
  static const _kDeviceName = 'device_name';
  static const _kServerUrl = 'server_url';
  static const _kRemoteEnabled = 'remote_enabled';

  final SharedPreferences _prefs;
  SettingsStore(this._prefs) {
    var id = _prefs.getString(_kDeviceId);
    if (id == null || id.isEmpty) {
      id = const Uuid().v4();
      _prefs.setString(_kDeviceId, id);
    }
    deviceId = id;
    _deviceName = _prefs.getString(_kDeviceName) ?? '我的手机';
    _serverUrl = _prefs.getString(_kServerUrl) ?? defaultServerUrl;
    _remoteEnabled = _prefs.getBool(_kRemoteEnabled) ?? true;
  }

  late final String deviceId;
  late String _deviceName;
  late String _serverUrl;
  late bool _remoteEnabled;

  String get deviceName => _deviceName;
  String get serverUrl => _serverUrl;

  /// 被控端远程指令服务开关（SPEC §6.5，默认开）。
  bool get remoteEnabled => _remoteEnabled;

  /// "使用情况访问"权限状态（由原生侧刷新，不持久化）。
  bool hasUsageAccess = false;

  Future<void> setDeviceName(String v) async {
    _deviceName = v.trim().isEmpty ? '我的手机' : v.trim();
    await _prefs.setString(_kDeviceName, _deviceName);
    notifyListeners();
  }

  Future<void> setServerUrl(String v) async {
    var url = v.trim();
    if (url.endsWith('/')) url = url.substring(0, url.length - 1);
    _serverUrl = url.isEmpty ? defaultServerUrl : url;
    await _prefs.setString(_kServerUrl, _serverUrl);
    notifyListeners();
  }

  Future<void> setRemoteEnabled(bool v) async {
    _remoteEnabled = v;
    await _prefs.setBool(_kRemoteEnabled, v);
    notifyListeners();
  }

  void setUsageAccess(bool granted) {
    if (hasUsageAccess != granted) {
      hasUsageAccess = granted;
      notifyListeners();
    }
  }
}
