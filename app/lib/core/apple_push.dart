/// Notifications on an iPhone whose app is closed (docs/IOS-PUSH.md): gives the server the address Apple has for this app on
/// this phone. On other systems there never is one, and nothing here happens.
library;

import 'dart:async';

import 'api.dart';
import 'models.dart';
import 'native.dart';
import 'storage.dart';

class ApplePush {
  ApplePush(this._api, this._prefs, this._changed);

  /// Null while signed out.
  final Api? Function() _api;
  final Prefs _prefs;
  final void Function() _changed;

  /// From iOS: token, app (bundle id), sandbox.
  Json? _device;

  bool _told = false, _busy = false, _more = false;

  /// The server tells this phone itself. The app then shows no second notification while it is in the background.
  bool get on => _on;
  bool _on = false;
  set on(bool v) {
    if (v == _on) return;
    _on = v;
    _changed();
  }

  /// After sign-in, and when the choices in Settings change.
  void start() {
    unawaited(Native.push(_prefs.news || _prefs.notify));
    unawaited(tell());
  }

  /// iOS gave a token; it may be another one than last time.
  void token(Object? v) {
    final d = asMap(v);
    if (asText(d['token']).isEmpty) return;
    _device = d;
    unawaited(tell());
  }

  /// Also with every new connection and when the app comes back: the server's key may have come or gone, a new password is a
  /// new sign-in, and a server forgets phones that Apple did not know.
  Future<void> tell() async {
    _more = true;
    if (_busy) return; // one after the other, so that the last choice is the one that stays
    _busy = true;
    try {
      while (_more) {
        _more = false;
        await _tell();
      }
    } finally {
      _busy = false;
    }
  }

  Future<void> _tell() async {
    final api = _api(), device = _device, want = _prefs.news || _prefs.notify;
    if (api == null || device == null) return;
    try {
      final r = want
          ? await api.post('/api/push/apple', {...device, 'news': _prefs.news, 'calls': _prefs.notify})
          : await api.post('/api/push/apple/remove', const {});
      if (!identical(api, _api())) return;
      _told = want;
      on = want && r['on'] == true;
    } on ApiException {
      if (!identical(api, _api())) return;
      on = false; // no connection, or an older server; asked again with the next connection
    }
  }

  /// Before signing out. False when the server was not reached.
  Future<bool> remove(Api api) async {
    if (!_told) return true;
    try {
      await api.post('/api/push/apple/remove', const {}, timeout: const Duration(seconds: 5));
    } on ApiException catch (e) {
      return e.status != 0;
    }
    return true;
  }

  /// Signed out. Without a connection the server did not hear of it, so iOS is told too: Apple then refuses what is
  /// still sent, and the server forgets this phone.
  void stop() {
    _device = null;
    _told = _on = false;
    unawaited(Native.push(false));
  }
}
