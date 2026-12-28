/// The few things only the system itself can do: notifications while the app is not on the screen, and telling the phone
/// that a Live call is going on, so that cars and headsets can show and end it.
library;

import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';

class Native {
  static const _channel = MethodChannel('hermes_agent_manager/native');

  static bool get phone => Platform.isAndroid || Platform.isIOS;
  static bool get _has => phone || Platform.isMacOS;

  static Future<T?> _do<T>(String method, [Map<String, Object?>? args]) async {
    if (!_has) return null;
    try {
      return await _channel.invokeMethod<T>(method, args);
    } on MissingPluginException {
      return null;
    } on PlatformException {
      return null;
    }
  }

  static void Function(String what, Object? value)? _tell;

  /// What the system tells the app: `open` (a page), `hangUp`, `mute` (yes or no), `callFailed`.
  static void listen(void Function(String what, Object? value) f) {
    _tell = f;
    if (_has) _channel.setMethodCallHandler((c) async => f(c.method, c.arguments));
  }

  /// A newer notification with the same [tag] replaces the older one. False when it could not be shown.
  static Future<bool> notify(String title, String text, String page, {String tag = '', Uint8List? picture}) async {
    if (Platform.isLinux) return _notifySend(title, text, page, picture);
    return await _do<bool>('notify', {
          'title': title,
          'text': text,
          'page': page,
          'tag': tag.isEmpty ? title : tag,
          'picture': picture,
        }) ??
        false;
  }

  static Future<bool> _notifySend(String title, String text, String page, Uint8List? picture) async {
    const app = '--app-name=Hermes Agent Manager';
    Directory? dir;
    void tidy() => dir?.delete(recursive: true).ignore();
    try {
      if (picture != null) {
        dir = await Directory.systemTemp.createTemp('ham-');
        await File('${dir.path}/agent.png').writeAsBytes(picture);
      }
      // Runs until the notification is tapped or gone. An older notify-send does not know --action and fails at once.
      final p = await Process.start('notify-send', [
        app,
        if (dir != null) '--icon=${dir.path}/agent.png',
        '--action=default=Open',
        '--',
        title,
        text,
      ]);
      final said = p.stdout.transform(const SystemEncoding().decoder).join();
      unawaited(p.stderr.drain<void>());
      final done = p.exitCode.then((code) async {
        tidy();
        if (code == 0 && (await said).trim() == 'default') _tell?.call('open', page);
        return code;
      });
      if (await done.timeout(const Duration(milliseconds: 700), onTimeout: () => 0) == 0) return true;
      return (await Process.run('notify-send', [app, '--', title, text])).exitCode == 0;
    } on IOException {
      tidy();
      return false;
    }
  }

  /// The page of the notification that started the app.
  static Future<String?> opened() => _do('opened');

  /// Asks for permission to show notifications, if that is still open.
  static Future<void> allow() => _do('allow');

  /// Android: keep the app connected when it is not on the screen or was swiped away.
  static Future<void> stay(bool on) async {
    if (Platform.isAndroid) await _do<bool>(on ? 'stay' : 'stayEnd');
  }

  /// Stay connected until the agent is done.
  static Future<void> wait(String text) => _do('wait', {'text': text});
  static Future<void> waitEnd() => _do('waitEnd');

  static Future<bool> call(String name) async => await _do<bool>('call', {'text': name}) ?? false;
  static Future<void> callEnd() => _do('callEnd');
}
