/// The few things only the system itself can do: notifications while the app is not on the screen, and telling the phone
/// that a Live call is going on, so that cars and headsets can show and end it.
library;

import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

/// What another app shared with this one, copied to a folder of our own.
class Shared {
  Shared(this.agent, this.text, this.files, {this.lost = 0});
  factory Shared.from(Map<Object?, Object?> m) => Shared(m['agent'] as String?, m['text'] as String? ?? '', [
    for (final f in m['files'] as List<Object?>? ?? const [])
      if (f is Map && f['path'] is String) (path: f['path'] as String, name: f['name'] as String? ?? 'shared'),
  ], lost: m['lost'] as int? ?? 0);

  /// The agent that was picked in the share sheet, if one was.
  final String? agent;
  final String text;
  final List<({String path, String name})> files;

  /// Files that could not be read.
  final int lost;

  void forget() {
    for (final f in files) {
      File(f.path).parent.delete(recursive: true).ignore();
    }
  }
}

class Native {
  static const _channel = MethodChannel('hermes_agent_manager/native');

  /// Tests run on a computer.
  @visibleForTesting
  static bool likePhone = false;
  static bool get phone => likePhone || Platform.isAndroid || Platform.isIOS;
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

  /// What the system tells the app: `open` (a page), `hangUp`, `mute` (yes or no), `callFailed`, `shared` (see [shared]),
  /// `pushToken` (apple_push.dart).
  static void listen(void Function(String what, Object? value) f) {
    _tell = f;
    if (!_has) return;
    _channel.setMethodCallHandler(
      (c) async => c.method == 'route' ? route.value = '${c.arguments}' : f(c.method, c.arguments),
    );
  }

  /// A newer notification with the same [tag] replaces the older one. False when it could not be shown.
  static Future<bool> notify(String title, String text, String page, {String tag = '', Uint8List? picture}) async {
    if (Platform.isLinux && !likePhone) return _notifySend(title, text, page, picture);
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

  /// iPhone: ask for the address Apple's push service has for this app, or give it up. It arrives as `pushToken`.
  static Future<void> push(bool on) async {
    if (likePhone || Platform.isIOS) await _do<void>('push', {'on': on});
  }

  /// Android: keep the app connected when it is not on the screen or was swiped away.
  static Future<void> stay(bool on) async {
    if (Platform.isAndroid) await _do<bool>(on ? 'stay' : 'stayEnd');
  }

  /// Stay connected until the agent is done.
  static Future<void> wait(String text) => _do('wait', {'text': text});
  static Future<void> waitEnd() => _do('waitEnd');

  // ---- where the sound goes, on phones

  /// `speaker`, `earpiece`, `headphones`, `bluetooth`, `car` or `other`; empty before the first call.
  static final route = ValueNotifier<String>('');

  /// Before the sound is used, and again once the microphone runs: `call`, `record` (a voice note), `play`; `end` afterwards.
  /// A call starts on the loudspeaker unless headphones, a headset or a car is connected.
  /// [phone]: the phone's own call system will decide (the setting for cars).
  static Future<void> audio(String use, {bool phone = false}) async {
    if (Native.phone) await _do<void>('audio', {'use': use, 'phone': phone});
  }

  /// The button in the call. Off: headphones or a car if there are any, else the earpiece.
  static Future<void> speaker(bool on) => _do('speaker', {'on': on});

  // ---- sharing from other apps

  /// The oldest thing that was shared and not picked up yet.
  static Future<Shared?> shared() async {
    if (!phone) return null;
    final m = await _do<Map<Object?, Object?>>('shared');
    return m == null ? null : Shared.from(m);
  }

  /// The agents for the share sheet: id, label, page, color, picture.
  static Future<void> agents(List<Map<String, Object?>> list) async {
    if (phone) await _do<void>('agents', {'list': list});
  }

  /// Something was sent to this agent: the share sheet offers it earlier.
  static Future<void> used(String id) async {
    if (phone) await _do<void>('used', {'id': id});
  }

  static Future<bool> call(String name) async => await _do<bool>('call', {'text': name}) ?? false;
  static Future<void> callEnd() => _do('callEnd');
}
