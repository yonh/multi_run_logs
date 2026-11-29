import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/models.dart';
import '../core/native_channel.dart';
import '../state/providers.dart';
import 'widgets.dart';

class ManagePage extends ConsumerStatefulWidget {
  const ManagePage({super.key});

  @override
  ConsumerState<ManagePage> createState() => _ManagePageState();
}

class _ManagePageState extends ConsumerState<ManagePage> {
  /// icon 宫格模式（类手机桌面）：一个平面看尽监控 App。
  bool _grid = true;
  bool _searching = false;
  String _query = '';

  List<TrackedApp> _filtered(List<TrackedApp> apps) {
    if (_query.isEmpty) return apps;
    return apps
        .where((a) =>
            a.label.toLowerCase().contains(_query) ||
            a.packageName.toLowerCase().contains(_query))
        .toList();
  }

  @override
  Widget build(BuildContext context) {
    final store = ref.watch(checkinStoreProvider);
    final apps = _filtered(store.apps);
    return Scaffold(
      appBar: AppBar(
        title: _searching
            ? TextField(
                autofocus: true,
                decoration: const InputDecoration(
                  hintText: '搜索应用名或包名',
                  border: InputBorder.none,
                  prefixIcon: Icon(Icons.search),
                ),
                onChanged: (v) =>
                    setState(() => _query = v.trim().toLowerCase()),
              )
            : const Text('监控管理'),
        actions: [
          IconButton(
            tooltip: _searching ? '关闭搜索' : '搜索',
            icon: Icon(_searching ? Icons.close : Icons.search),
            onPressed: () => setState(() {
              _searching = !_searching;
              if (!_searching) _query = '';
            }),
          ),
          IconButton(
            tooltip: _grid ? '切换列表模式' : '切换图标模式',
            icon: Icon(_grid ? Icons.list : Icons.grid_view),
            onPressed: () => setState(() => _grid = !_grid),
          ),
        ],
      ),
      floatingActionButton: FloatingActionButton.extended(
        icon: const Icon(Icons.add),
        label: const Text('添加监控'),
        onPressed: () => Navigator.of(context).push(
            MaterialPageRoute(builder: (_) => const AppPickerPage())),
      ),
      body: store.apps.isEmpty
          ? const Center(child: Text('点击右下角添加要监控的 App'))
          : apps.isEmpty
              ? const Center(child: Text('没有匹配的应用'))
              : _grid
                  ? _buildGrid(apps)
                  : _buildList(apps),
    );
  }

  Widget _buildGrid(List<TrackedApp> apps) {
    return GridView.builder(
      padding: const EdgeInsets.all(12),
      gridDelegate: const SliverGridDelegateWithMaxCrossAxisExtent(
        maxCrossAxisExtent: 104,
        mainAxisSpacing: 12,
        crossAxisSpacing: 12,
        childAspectRatio: 0.82,
      ),
      itemCount: apps.length,
      itemBuilder: (context, i) => _AppGridTile(
        app: apps[i],
        onTap: () => _showAppSheet(context, apps[i]),
      ),
    );
  }

  Widget _buildList(List<TrackedApp> apps) {
    return ListView.builder(
      padding: const EdgeInsets.all(12),
      itemCount: apps.length,
      itemBuilder: (context, i) => _TrackedTile(app: apps[i]),
    );
  }

  /// 宫格单元格点击：底部弹层承载启用开关 / 打卡模式 / 删除。
  void _showAppSheet(BuildContext context, TrackedApp app) {
    showModalBottomSheet(
      context: context,
      showDragHandle: true,
      builder: (_) => _AppActionSheet(app: app),
    );
  }
}

class _AppGridTile extends StatelessWidget {
  final TrackedApp app;
  final VoidCallback onTap;
  const _AppGridTile({required this.app, required this.onTap});

  @override
  Widget build(BuildContext context) {
    return InkWell(
      borderRadius: BorderRadius.circular(14),
      onTap: onTap,
      child: Opacity(
        opacity: app.enabled ? 1 : 0.45,
        child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
          Stack(clipBehavior: Clip.none, children: [
            AppIcon(packageName: app.packageName, size: 52),
            if (!app.enabled)
              const Positioned(
                right: -4,
                top: -4,
                child: Icon(Icons.pause_circle_filled,
                    size: 18, color: Colors.orange),
              ),
          ]),
          const SizedBox(height: 6),
          Text(app.label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 12)),
          const SizedBox(height: 2),
          Row(mainAxisAlignment: MainAxisAlignment.center, children: [
            Icon(
              app.mode == CheckMode.auto ? Icons.bolt : Icons.touch_app,
              size: 12,
              color: Colors.grey,
            ),
            const SizedBox(width: 3),
            Text(app.mode == CheckMode.auto ? '自动' : '手动',
                style: const TextStyle(fontSize: 10, color: Colors.grey)),
          ]),
        ]),
      ),
    );
  }
}

/// 宫格模式的操作弹层：与列表卡片同一套能力（启停/模式/删除）。
class _AppActionSheet extends ConsumerWidget {
  final TrackedApp app;
  const _AppActionSheet({required this.app});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final store = ref.watch(checkinStoreProvider);
    return SafeArea(
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 0, 20, 20),
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Row(children: [
            AppIcon(packageName: app.packageName, size: 44),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(app.label,
                        style: const TextStyle(
                            fontWeight: FontWeight.w600, fontSize: 16),
                        overflow: TextOverflow.ellipsis),
                    Text(app.packageName,
                        style: Theme.of(context).textTheme.bodySmall,
                        overflow: TextOverflow.ellipsis),
                  ]),
            ),
          ]),
          const SizedBox(height: 16),
          Row(children: [
            const Expanded(child: Text('启用监控')),
            Switch(
              value: app.enabled,
              onChanged: (v) =>
                  store.setEnabled(app.packageName, v),
            ),
          ]),
          const SizedBox(height: 8),
          Row(children: [
            const Text('打卡模式'),
            const SizedBox(width: 16),
            Expanded(
              child: SegmentedButton<CheckMode>(
                segments: const [
                  ButtonSegment(
                      value: CheckMode.auto,
                      label: Text('自动'),
                      icon: Icon(Icons.bolt)),
                  ButtonSegment(
                      value: CheckMode.manual,
                      label: Text('手动'),
                      icon: Icon(Icons.touch_app)),
                ],
                selected: {app.mode},
                onSelectionChanged: (s) =>
                    store.setMode(app.packageName, s.first),
              ),
            ),
          ]),
          const SizedBox(height: 16),
          SizedBox(
            width: double.infinity,
            child: FilledButton.icon(
              style: FilledButton.styleFrom(
                  backgroundColor: Colors.red.shade400),
              icon: const Icon(Icons.delete_outline),
              label: const Text('删除监控'),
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
                if (ok == true) {
                  store.removeApp(app.packageName);
                  if (context.mounted) Navigator.pop(context);
                }
              },
            ),
          ),
        ]),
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
