import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../state/providers.dart';

/// 懒加载应用图标；未拿到时显示占位。
class AppIcon extends ConsumerWidget {
  final String packageName;
  final double size;
  const AppIcon({super.key, required this.packageName, this.size = 40});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final icon = ref.watch(appIconProvider(packageName));
    return SizedBox(
      width: size,
      height: size,
      child: icon.when(
        data: (bytes) => bytes == null
            ? Icon(Icons.android, size: size * 0.8)
            : ClipRRect(
                borderRadius: BorderRadius.circular(8),
                child: Image.memory(bytes,
                    width: size, height: size, gaplessPlayback: true),
              ),
        loading: () => const SizedBox.shrink(),
        error: (_, _) => Icon(Icons.android, size: size * 0.8),
      ),
    );
  }
}
