import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../core/models.dart';
import '../state/providers.dart';
import 'widgets.dart';

class TodayPage extends ConsumerWidget {
  const TodayPage({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final store = ref.watch(checkinStoreProvider);
    final settings = ref.watch(settingsProvider);
    final apps = store.enabledApps;
    return Scaffold(
      appBar: AppBar(title: const Text('今日打卡')),
      body: RefreshIndicator(
        onRefresh: store.refreshAll,
        child: ListView(
          physics: const AlwaysScrollableScrollPhysics(),
          padding: const EdgeInsets.all(12),
          children: [
            if (!settings.hasUsageAccess) const _PermissionBanner(),
            _ProgressHeader(done: store.doneCount, total: store.totalCount),
            const SizedBox(height: 8),
            if (apps.isEmpty)
              const Padding(
                padding: EdgeInsets.symmetric(vertical: 48),
                child: Center(child: Text('还没有监控的 App\n去"监控管理"页添加吧', textAlign: TextAlign.center)),
              )
            else
              for (final app in apps)
                _CheckinTile(app: app, record: store.recordOf(app.packageName)),
          ],
        ),
      ),
    );
  }
}

class _PermissionBanner extends StatelessWidget {
  const _PermissionBanner();

  @override
  Widget build(BuildContext context) {
    return Card(
      color: Theme.of(context).colorScheme.errorContainer,
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Row(children: [
          const Icon(Icons.warning_amber),
          const SizedBox(width: 8),
          const Expanded(child: Text('未授予"使用情况访问"权限，无法检测 App 打开')),
          Consumer(builder: (context, ref, _) {
            return TextButton(
              onPressed: () =>
                  ref.read(nativeProvider).openUsageAccessSettings(),
              child: const Text('去授权'),
            );
          }),
        ]),
      ),
    );
  }
}

class _ProgressHeader extends StatelessWidget {
  final int done;
  final int total;
  const _ProgressHeader({required this.done, required this.total});

  @override
  Widget build(BuildContext context) {
    final ratio = total == 0 ? 0.0 : done / total;
    return Card(
      child: Padding(
        padding: const EdgeInsets.all(16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('今日完成 $done/$total',
              style: Theme.of(context).textTheme.titleLarge),
          const SizedBox(height: 8),
          LinearProgressIndicator(value: ratio, minHeight: 8),
        ]),
      ),
    );
  }
}

class _CheckinTile extends ConsumerWidget {
  final TrackedApp app;
  final DailyRecord record;
  const _CheckinTile({required this.app, required this.record});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final store = ref.read(checkinStoreProvider);
    final done = isDone(app.mode, record.status);
    final color = done
        ? Colors.green
        : record.status == CheckStatus.none
            ? Colors.grey
            : Colors.amber.shade700;
    final statusText = done
        ? '已完成'
        : switch (record.status) {
            CheckStatus.none => '未打卡',
            CheckStatus.opened => '待确认',
            CheckStatus.confirmed => '已完成',
          };
    return Card(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
        child: Row(children: [
          AppIcon(packageName: app.packageName),
          const SizedBox(width: 10),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(app.label,
                  style: const TextStyle(fontWeight: FontWeight.w600),
                  overflow: TextOverflow.ellipsis),
              const SizedBox(height: 2),
              Row(children: [
                Container(
                  width: 8, height: 8,
                  decoration: BoxDecoration(color: color, shape: BoxShape.circle),
                ),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    '$statusText · 打开 ${record.openCount} 次'
                    '${app.mode == CheckMode.manual ? ' · 手动' : ''}',
                    overflow: TextOverflow.ellipsis,
                    maxLines: 1,
                  ),
                ),
                if (record.remoteTriggered)
                  const Text('远程',
                      style: TextStyle(fontSize: 11, color: Colors.teal)),
              ]),
            ]),
          ),
          if (app.mode == CheckMode.manual &&
              record.status == CheckStatus.opened)
            TextButton(
              onPressed: () => store.confirm(app.packageName),
              child: const Text('确认打卡'),
            ),
          FilledButton.tonal(
            onPressed: () => store.launchApp(app.packageName),
            child: const Text('打开'),
          ),
        ]),
      ),
    );
  }
}
