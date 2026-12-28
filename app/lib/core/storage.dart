/// What the app keeps on the device: the sign-in token in the platform's secure storage, preferences next to it.
library;

import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

abstract interface class TokenStore {
  Future<String?> read();

  /// False when this device has no working secure storage; the sign-in then lasts until the app closes.
  Future<bool> write(String token);
  Future<void> clear();
}

class SecureTokenStore implements TokenStore {
  static const _key = 'server_token';
  // Without this macOS needs a provisioning profile just to use its key chain.
  final _store = const FlutterSecureStorage(mOptions: MacOsOptions(usesDataProtectionKeychain: false));

  @override
  Future<String?> read() async {
    try {
      return await _store.read(key: _key);
    } on PlatformException {
      return null;
    }
  }

  @override
  Future<bool> write(String token) async {
    try {
      await _store.write(key: _key, value: token);
      return true;
    } on PlatformException {
      return false;
    }
  }

  @override
  Future<void> clear() async {
    try {
      await _store.delete(key: _key);
    } on PlatformException {
      // Nothing was stored.
    }
  }
}

/// Simple values. Loaded once at start, then read without waiting.
class Prefs {
  Prefs(this._p);
  static Future<Prefs> load() async => Prefs(await SharedPreferences.getInstance());
  final SharedPreferences _p;

  String get address => _p.getString('address') ?? '';
  set address(String v) => _p.setString('address', v);

  String get theme => _p.getString('theme') ?? 'dark';
  set theme(String v) => _p.setString('theme', v);

  bool get showRuns => _p.getBool('chats.runs') ?? false;
  set showRuns(bool v) => _p.setBool('chats.runs', v);

  bool get autoplay => _p.getBool('voice.autoplay') ?? true;
  set autoplay(bool v) => _p.setBool('voice.autoplay', v);

  String get pause => _p.getString('live.pause') ?? 'normal';
  set pause(String v) => _p.setString('live.pause', v);

  /// Interrupting by voice needs echo cancellation, which the microphone plug-in has on phones and Macs only.
  bool get talkOver => _p.getBool('live.talkOver') ?? !(Platform.isLinux || Platform.isWindows);
  set talkOver(bool v) => _p.setBool('live.talkOver', v);
}
