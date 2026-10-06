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

  @override
  void initState() {
    super.initState();
    final s = ref.read(settingsProvider);
    _nameCtl = TextEditingController(text: s.deviceName);
    _urlCtl = TextEditingController(text: s.serverUrl);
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
