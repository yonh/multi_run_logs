import 'dart:io' show Platform;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';

import 'pages/manage_page.dart';
import 'pages/overview_page.dart';
import 'pages/remote_viewer_page.dart';
import 'pages/settings_page.dart';
import 'pages/today_page.dart';

/// 桌面端（macOS 主控）只保留"总览+远控"：
/// 今日打卡/监控管理是 Android 被控端语义。
bool get isDesktopController => !kIsWeb && Platform.isMacOS;

class CheckinApp extends StatelessWidget {
  const CheckinApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: '打卡追踪',
      debugShowCheckedModeBanner: false,
      theme: ThemeData(
        colorScheme: ColorScheme.fromSeed(seedColor: Colors.teal),
        useMaterial3: true,
      ),
      home: const HomeShell(),
    );
  }
}

class HomeShell extends StatefulWidget {
  const HomeShell({super.key});

  @override
  State<HomeShell> createState() => _HomeShellState();
}

class _HomeShellState extends State<HomeShell> {
  int _index = 0;

  static const _androidPages = [
    TodayPage(),
    ManagePage(),
    OverviewPage(),
    SettingsPage(),
  ];

  static const _desktopPages = [
    OverviewPage(),
    RemoteViewerPage(),
  ];

  @override
  Widget build(BuildContext context) {
    final desktop = isDesktopController;
    final pages = desktop ? _desktopPages : _androidPages;
    if (_index >= pages.length) _index = 0;
    return Scaffold(
      body: IndexedStack(index: _index, children: pages),
      bottomNavigationBar: NavigationBar(
        selectedIndex: _index,
        onDestinationSelected: (i) => setState(() => _index = i),
        destinations: desktop
            ? const [
                NavigationDestination(
                    icon: Icon(Icons.dashboard_outlined), label: '总览'),
                NavigationDestination(
                    icon: Icon(Icons.cast_connected), label: '远控'),
              ]
            : const [
                NavigationDestination(icon: Icon(Icons.today), label: '今日打卡'),
                NavigationDestination(
                    icon: Icon(Icons.app_settings_alt), label: '监控管理'),
                NavigationDestination(
                    icon: Icon(Icons.dashboard_outlined), label: '总览'),
                NavigationDestination(
                    icon: Icon(Icons.settings_outlined), label: '设置'),
              ],
      ),
    );
  }
}
