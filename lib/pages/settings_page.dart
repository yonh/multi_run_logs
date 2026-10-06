import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../state/providers.dart';

class SettingsPage extends ConsumerStatefulWidget {
  const SettingsPage({super.key});

  @override
  ConsumerState<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends ConsumerState<SettingsPage> {
  late final TextEditingController _nameCtl;
  late final TextEditingController _urlCtl;
  bool _saving = false;

  // 远控能力体检（SPEC §6.5/§6.6）：悬浮窗 / 通知 / 前台服务 / 无障碍。
  bool? _canOverlay;
  bool? _notifGranted;
  bool? _serviceRunning;
  bool? _accessibilityEnabled;
  // 实时投屏（§6.6）：token 持有状态 + 推流状态。
  bool? _captureGranted;
  bool? _capturing;

  @override
  void initState() {
    super.initState();
    final s = ref.read(settingsProvider);
    _nameCtl = TextEditingController(text: s.deviceName);
    _urlCtl = TextEditingController(text: s.serverUrl);
    _loadRemoteCaps();
  }

  Future<void> _loadRemoteCaps() async {
    final n = ref.read(nativeProvider);
    final saw = await n.canDrawOverlays();
    final notif = await n.hasNotificationPermission();
    final running = await n.isRemoteServiceRunning();
    final accessibility = await n.isAccessibilityEnabled();
    final captureGranted = await n.isScreenCaptureGranted();
    final capturing = await n.isCapturing();
    if (mounted) {
      setState(() {
        _canOverlay = saw;
        _notifGranted = notif;
        _serviceRunning = running;
        _accessibilityEnabled = accessibility;
        _captureGranted = captureGranted;
        _capturing = capturing;
      });
    }
  }

  /// "开启实时投屏"：弹 MediaProjection 系统授权框，
  /// 同意后 token 存原生侧并直接开始投屏（SPEC §6.6）。
  Future<void> _requestScreenCapture() async {
    final granted = await ref.read(nativeProvider).requestScreenCapture();
    await _loadRemoteCaps();
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(
          content: Text(granted ? '已授权，投屏已开始' : '未授权（用户取消或拒绝）')));
    }
  }

  @override
  void dispose() {
    _nameCtl.dispose();
    _urlCtl.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    setState(() => _saving = true);
    final s = ref.read(settingsProvider);
    await s.setDeviceName(_nameCtl.text);
    await s.setServerUrl(_urlCtl.text);
    await ref.read(checkinStoreProvider).syncNow();
    if (mounted) setState(() => _saving = false);
    if (mounted) {
      ScaffoldMessenger.of(context)
          .showSnackBar(const SnackBar(content: Text('已保存并同步')));
    }
  }

  @override
  Widget build(BuildContext context) {
    final settings = ref.watch(settingsProvider);
    final store = ref.watch(checkinStoreProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('设置')),
      body: ListView(padding: const EdgeInsets.all(12), children: [
        Card(
          child: Padding(
            padding: const EdgeInsets.all(16),
            child:
                Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('设备', style: Theme.of(context).textTheme.titleMedium),
              const SizedBox(height: 8),
              TextField(
                controller: _nameCtl,
                decoration: const InputDecoration(
                    labelText: '设备名', border: OutlineInputBorder()),
              ),
              const SizedBox(height: 8),
              Text('设备 ID：${settings.deviceId}',
                  style: Theme.of(context).textTheme.bodySmall),
              const SizedBox(height: 12),
              TextField(
                controller: _urlCtl,
                decoration: const InputDecoration(
                    labelText: '服务端地址',
                    hintText: 'http://10.0.2.2:8080',
                    border: OutlineInputBorder()),
                keyboardType: TextInputType.url,
              ),
              const SizedBox(height: 12),
              Align(
                alignment: Alignment.centerRight,
                child: FilledButton(
                  onPressed: _saving ? null : _save,
                  child: const Text('保存'),
                ),
              ),
            ]),
          ),
        ),
        Card(
          child: ListTile(
            leading: Icon(settings.hasUsageAccess
                ? Icons.check_circle
                : Icons.error_outline),
            title: const Text('使用情况访问权限'),
            subtitle:
                Text(settings.hasUsageAccess ? '已授予' : '未授予（无法检测 App 打开）'),
            trailing: TextButton(
              onPressed: () =>
                  ref.read(nativeProvider).openUsageAccessSettings(),
              child: const Text('去授权'),
            ),
            onTap: store.refreshUsageAccess,
          ),
        ),
        Card(
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: Column(children: [
              SwitchListTile(
                title: const Text('被控端服务'),
                subtitle: const Text('前台服务长轮询远程指令（默认开）'),
                value: settings.remoteEnabled,
                onChanged: (v) async {
                  await settings.setRemoteEnabled(v);
                  await store.ensureRemoteService();
                  await _loadRemoteCaps();
                },
              ),
              const Divider(height: 1),
              _CapTile(
                title: '悬浮窗权限',
                subtitle: _canOverlay == null
                    ? '检测中…'
                    : _canOverlay!
                        ? '已授予（后台可靠拉起）'
                        : '未授予（后台拉起不可靠）',
                ok: _canOverlay,
                actionLabel: '去开启',
                onAction: () async {
                  await ref.read(nativeProvider).openOverlaySettings();
                },
              ),
              _CapTile(
                title: '通知权限',
                subtitle: _notifGranted == null
                    ? '检测中…'
                    : _notifGranted!
                        ? '已授予'
                        : '未授予（前台服务通知不显示）',
                ok: _notifGranted,
                actionLabel: '去开启',
                onAction: () async {
                  await ref
                      .read(nativeProvider)
                      .requestNotificationPermission();
                  await _loadRemoteCaps();
                },
              ),
              _CapTile(
                title: '前台服务',
                subtitle: _serviceRunning == null
                    ? '检测中…'
                    : _serviceRunning!
                        ? '运行中'
                        : '未运行',
                ok: _serviceRunning,
                actionLabel: '刷新',
                onAction: _loadRemoteCaps,
              ),
              _CapTile(
                title: '无障碍服务',
                subtitle: _accessibilityEnabled == null
                    ? '检测中…'
                    : _accessibilityEnabled!
                        ? '已启用（可执行 tap/swipe/key）'
                        : '未启用（手势/按键指令将失败）',
                ok: _accessibilityEnabled,
                actionLabel: '去开启',
                onAction: () async {
                  await ref
                      .read(nativeProvider)
                      .openAccessibilitySettings();
                  // 用户从系统设置返回后状态才会变化，延迟刷新。
                  await Future<void>.delayed(const Duration(seconds: 1));
                  await _loadRemoteCaps();
                },
              ),
            ]),
          ),
        ),
        Card(
          child: Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: Column(children: [
              _CapTile(
                title: '实时投屏授权',
                subtitle: _captureGranted == null
                    ? '检测中…'
                    : _captureGranted!
                        ? '已授权（本进程内有效，重启后需重新授权）'
                        : '未授权（投屏需先点右侧按钮同意系统授权框）',
                ok: _captureGranted,
                actionLabel: '开启实时投屏',
                onAction: _requestScreenCapture,
              ),
              _CapTile(
                title: '投屏推流',
                subtitle: _capturing == null
                    ? '检测中…'
                    : _capturing!
                        ? '推流中（~3fps）'
                        : '未推流',
                ok: _capturing,
                actionLabel: _capturing == true ? '停止投屏' : '刷新',
                onAction: () async {
                  if (_capturing == true) {
                    await ref.read(nativeProvider).stopScreenCapture();
                  }
                  await _loadRemoteCaps();
                },
              ),
            ]),
          ),
        ),
        Card(
          child: ListTile(
            leading: store.syncing
                ? const SizedBox(
                    width: 24,
                    height: 24,
                    child: CircularProgressIndicator(strokeWidth: 2))
                : const Icon(Icons.sync),
            title: const Text('手动同步'),
            subtitle: Text(store.lastSyncError != null
                ? '上次失败：${store.lastSyncError}'
                : store.lastSyncAt == null
                    ? '尚未同步'
                    : '上次同步：${store.lastSyncAt!.toLocal()}'),
            onTap: store.syncing ? null : () => store.syncNow(),
          ),
        ),
      ]),
    );
  }
}

/// 远控能力单项状态行：绿勾/灰叹号 + 操作按钮。
class _CapTile extends StatelessWidget {
  final String title;
  final String subtitle;
  final bool? ok;
  final String actionLabel;
  final VoidCallback onAction;

  const _CapTile({
    required this.title,
    required this.subtitle,
    required this.ok,
    required this.actionLabel,
    required this.onAction,
  });

  @override
  Widget build(BuildContext context) {
    return ListTile(
      dense: true,
      leading: Icon(switch (ok) {
        true => Icons.check_circle,
        false => Icons.error_outline,
        null => Icons.hourglass_empty,
      }, color: switch (ok) {
        true => Colors.green,
        false => Colors.orange,
        null => Colors.grey,
      }),
      title: Text(title),
      subtitle: Text(subtitle),
      trailing: TextButton(onPressed: onAction, child: Text(actionLabel)),
    );
  }
}
