import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'app.dart';
import 'core/db.dart';
import 'core/native_channel.dart';
import 'core/settings.dart';
import 'state/providers.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final prefs = await SharedPreferences.getInstance();
  runApp(ProviderScope(
    overrides: [
      settingsProvider.overrideWithValue(SettingsStore(prefs)),
      dbProvider.overrideWithValue(LocalDb()),
      nativeProvider.overrideWithValue(NativeBridge()),
    ],
    child: const CheckinApp(),
  ));
}
