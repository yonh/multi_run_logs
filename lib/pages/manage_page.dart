import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/models.dart';
import '../core/native_channel.dart';
import '../state/providers.dart';
import 'widgets.dart';

class ManagePage extends ConsumerWidget {
  const ManagePage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final store = ref.watch(checkinStoreProvider);
    return Scaffold(
      appBar: AppBar(title: const Text('监控管理')),
      floatingActionButton: FloatingActionButton.extended(
        icon: const Icon(Icons.add),
        label: const Text('添加监控'),
        onPressed: () => Navigator.of(context).push(
            MaterialPageRoute(builder: (_) => const AppPickerPage())),
      ),
      body: store.apps.isEmpty
          ? const Center(child: Text('点击右下角添加要监控的 App'))
          : ListView.builder(
              padding: const EdgeInsets.all(12),
              itemCount: store.apps.length,
              itemBuilder: (context, i) =>
                  _TrackedTile(app: store.apps[i]),
            ),
    );
  }
}

class _TrackedTile extends ConsumerWidget {
  final TrackedApp app;
  const _TrackedTile({required this.app});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final store = ref.read(checkinStoreProvider);
    return Card(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
        child: Column(children: [
          Row(children: [
            AppIcon(packageName: app.packageName),
            const SizedBox(width: 10),
            Expanded(
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(app.label,
                        style: const TextStyle(fontWeight: FontWeight.w600),
                        overflow: TextOverflow.ellipsis),
                    Text(app.packageName,
                        style: Theme.of(context).textTheme.bodySmall,
                        overflow: TextOverflow.ellipsis),
                  ]),
            ),
            Switch(
              value: app.enabled,
              onChanged: (v) => store.setEnabled(app.packageName, v),
            ),
            IconButton(
              icon: const Icon(Icons.delete_outline),
              tooltip: '删除',
              onPressed: () async {
                final ok = await showDialog<bool>(
                  context: context,
                  builder: (ctx) => AlertDialog(
                    title: const Text('删除监控'),
                    content: Text('确定不再监控「${app.label}」吗？'),
                    actions: [
                      TextButton(
                          onPressed: () => Navigator.pop(ctx, false),
                          child: const Text('取消')),
                      FilledButton(
                          onPressed: () => Navigator.pop(ctx, true),
                          child: const Text('删除')),
                    ],
                  ),
                );
                if (ok == true) store.removeApp(app.packageName);
              },
            ),
          ]),
          Row(children: [
            const SizedBox(width: 50),
            const Text('打卡模式'),
            const SizedBox(width: 12),
            SegmentedButton<CheckMode>(
              segments: const [
                ButtonSegment(
                    value: CheckMode.auto, label: Text('自动'), icon: Icon(Icons.bolt)),
                ButtonSegment(
                    value: CheckMode.manual,
                    label: Text('手动'),
                    icon: Icon(Icons.touch_app)),
              ],
              selected: {app.mode},
              onSelectionChanged: (s) =>
                  store.setMode(app.packageName, s.first),
            ),
          ]),
        ]),
      ),
    );
  }
}

/// 从已安装应用中选择监控目标（可搜索）。
class AppPickerPage extends ConsumerStatefulWidget {
  const AppPickerPage({super.key});

  @override
  ConsumerState<AppPickerPage> createState() => _AppPickerPageState();
}

class _AppPickerPageState extends ConsumerState<AppPickerPage> {
  String _query = '';

  @override
  Widget build(BuildContext context) {
    final installed = ref.watch(installedAppsProvider);
    final tracked = ref.watch(checkinStoreProvider).apps
        .map((a) => a.packageName).toSet();
    return Scaffold(
      appBar: AppBar(
        title: TextField(
          autofocus: true,
          decoration: const InputDecoration(
            hintText: '搜索应用名或包名',
            border: InputBorder.none,
            prefixIcon: Icon(Icons.search),
          ),
          onChanged: (v) => setState(() => _query = v.trim().toLowerCase()),
        ),
      ),
      body: installed.when(
        loading: () => const Center(child: CircularProgressIndicator()),
        error: (e, _) => Center(child: Text('读取已安装应用失败：$e')),
        data: (all) {
          final list = all.where((a) {
            if (_query.isEmpty) return true;
            return a.label.toLowerCase().contains(_query) ||
                a.packageName.toLowerCase().contains(_query);
          }).toList();
          if (list.isEmpty) return const Center(child: Text('没有匹配的应用'));
          return ListView.builder(
            itemCount: list.length,
            itemBuilder: (context, i) {
              final a = list[i];
              final added = tracked.contains(a.packageName);
              return ListTile(
                leading: AppIcon(packageName: a.packageName),
                title: Text(a.label, overflow: TextOverflow.ellipsis),
                subtitle: Text(a.packageName,
                    overflow: TextOverflow.ellipsis,
                    style: Theme.of(context).textTheme.bodySmall),
                trailing: added
                    ? const Icon(Icons.check, color: Colors.green)
                    : const Icon(Icons.add_circle_outline),
                onTap: added
                    ? null
                    : () {
                        ref.read(checkinStoreProvider).addApp(
                            InstalledApp(a.packageName, a.label));
                        ScaffoldMessenger.of(context).showSnackBar(SnackBar(
                            content: Text('已添加「${a.label}」'),
                            duration: const Duration(seconds: 1)));
                      },
              );
            },
          );
        },
      ),
    );
  }
}
