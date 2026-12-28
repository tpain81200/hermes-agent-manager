/// What the app keeps on the device: the sign-in token in the platform's secure storage, preferences next to it.
library;

import 'dart:convert';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

abstract interface class TokenStore {
  Future<String?> read();

  /// False when this device has no working secure storage; the sign-in then lasts until the app closes.
  Future<bool> write(String token);
  Future<void> clear();

  /// Cookies of a login page in front of the server (gate.dart).
  Future<String?> readGate();
  Future<void> writeGate(String? cookies);
}

class SecureTokenStore implements TokenStore {
  static const _key = 'server_token', _gateKey = 'gate_cookies';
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

  @override
  Future<String?> readGate() async {
    try {
      return await _store.read(key: _gateKey);
    } on PlatformException {
      return null;
    }
  }

  @override
  Future<void> writeGate(String? cookies) async {
    try {
      cookies == null ? await _store.delete(key: _gateKey) : await _store.write(key: _gateKey, value: cookies);
    } on PlatformException {
      // Without secure storage the code is asked for again after a restart.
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

  /// Anything else a page remembers, by the same names as in the web app.
  T get<T>(String key, T other) {
    final s = _p.getString('ham.$key');
    if (s == null) return other;
    final v = jsonDecode(s);
    return v is T ? v : other;
  }

  void set(String key, Object? value) => _p.setString('ham.$key', jsonEncode(value));

  /// 'dark' or 'light'
  String get theme => _p.getString('theme') == 'light' ? 'light' : 'dark';
  set theme(String v) => _p.setString('theme', v);

  bool get ptt => _p.getBool('live.ptt') ?? false;
  set ptt(bool v) => _p.setBool('live.ptt', v);

  /// Register Live calls with the phone, for cars and headsets.
  bool get car => _p.getBool('live.car') ?? false;
  set car(bool v) => _p.setBool('live.car', v);

  bool get face => _p.getBool('live.face') ?? true;
  set face(bool v) => _p.setBool('live.face', v);

  bool get notify => _p.getBool('live.notify') ?? true;
  set notify(bool v) => _p.setBool('live.notify', v);

  /// Notifications about new messages, questions and finished jobs.
  bool get news => _p.getBool('news') ?? true;
  set news(bool v) => _p.setBool('news', v);

  /// Android: stay connected for them when the app is not on the screen.
  bool get background => _p.getBool('news.background') ?? true;
  set background(bool v) => _p.setBool('news.background', v);

  bool get autoplay => _p.getBool('voice.autoplay') ?? true;
  set autoplay(bool v) => _p.setBool('voice.autoplay', v);

  String get pause => _p.getString('live.pause') ?? 'normal';
  set pause(String v) => _p.setString('live.pause', v);

  /// Interrupting by voice needs echo cancellation, which the microphone plug-in has on phones and Macs only.
  bool get talkOver => _p.getBool('live.talkOver') ?? !(Platform.isLinux || Platform.isWindows);
  set talkOver(bool v) => _p.setBool('live.talkOver', v);
}
