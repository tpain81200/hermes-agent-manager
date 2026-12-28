/// The few things only the system itself can do: notifications while the app is not on the screen, and telling the phone
/// that a Live call is going on, so that cars and headsets can show and end it.
library;

import 'dart:io';

import 'package:flutter/services.dart';

class Native {
  static const _channel = MethodChannel('hermes_agent_manager/native');

  static bool get phone => Platform.isAndroid || Platform.isIOS;

  static Future<T?> _do<T>(String method, [Map<String, Object?>? args]) async {
    if (!phone) return null;
    try {
      return await _channel.invokeMethod<T>(method, args);
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    }
  }

  /// What the system tells the app: `open` (a page), `hangUp`, `mute` (yes or no), `callFailed`.
  static void listen(void Function(String what, Object? value) f) {
    if (phone) _channel.setMethodCallHandler((c) async => f(c.method, c.arguments));
  }

  /// False when it could not be shown.
  static Future<bool> notify(String title, String text, String page) async {
    if (Platform.isLinux) {
      try {
        return (await Process.run('notify-send', ['--app-name=Hermes Agent Manager', '--', title, text])).exitCode == 0;
      } on ProcessException {
        return false;
      }
    }
    return await _do<bool>('notify', {'title': title, 'text': text, 'page': page}) ?? false;
  }

  /// The page of the notification that started the app.
  static Future<String?> opened() => _do('opened');

  /// Stay connected until the agent is done.
  static Future<void> wait(String text) => _do('wait', {'text': text});
  static Future<void> waitEnd() => _do('waitEnd');

  static Future<bool> call(String name) async => await _do<bool>('call', {'text': name}) ?? false;
  static Future<void> callEnd() => _do('callEnd');
}
