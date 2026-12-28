/// The live socket (docs/API.md, section 5): reconnects with back-off, matches requests with their acks.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';

import 'api.dart';
import 'models.dart';

/// The few things we need from a WebSocket, so tests can use a fake one.
abstract interface class Wire {
  Stream<dynamic> get incoming;
  int? get closeCode;
  void send(String text);
  Future<void> close();

  /// Fewer signs of life, to save battery.
  set calm(bool on);
}

class _IoWire implements Wire {
  _IoWire(this._ws);
  final WebSocket _ws;
  @override
  Stream<dynamic> get incoming => _ws;
  @override
  int? get closeCode => _ws.closeCode;
  @override
  void send(String text) => _ws.add(text);
  @override
  Future<void> close() => _ws.close();
  @override
  set calm(bool on) => _ws.pingInterval = on ? const Duration(minutes: 4) : const Duration(seconds: 20);
}

typedef Connect = Future<Wire> Function(Uri url, Map<String, String> headers);

Future<Wire> connectWire(Uri url, Map<String, String> headers) async {
  final ws = await WebSocket.connect('$url', headers: headers).timeout(const Duration(seconds: 15));
  return _IoWire(ws)..calm = false;
}

class LiveSocket {
  LiveSocket(this._url, this._headers, {this.connect = connectWire, this.onSignedOut, this.onRefused});

  final Uri _url;
  final Map<String, String> Function() _headers;
  final Connect connect;
  final void Function()? onSignedOut;

  /// No connection came about. The reason only shows in an ordinary request.
  final void Function()? onRefused;

  final ValueNotifier<bool> connected = ValueNotifier(false);
  final _messages = StreamController<Json>.broadcast(sync: true);
  final _pending = <String, Completer<Json>>{};
  Wire? _wire;
  Timer? _retry;
  int _failures = 0, _nonce = 0;
  bool _closed = false, _connecting = false;

  /// Everything the server pushes (acks excluded).
  Stream<Json> get messages => _messages.stream;

  void start() => unawaited(_open());

  /// The app is not on the screen: less traffic, and longer pauses between attempts while the server is away.
  set calm(bool on) {
    _calm = on;
    _wire?.calm = on;
  }

  bool _calm = false;

  /// Try again now, for example when the app comes back to the front.
  void nudge() {
    if (_closed || connected.value) return;
    _retry?.cancel();
    _failures = 0;
    unawaited(_open());
  }

  Future<void> _open() async {
    if (_closed || _connecting || _wire != null) return;
    _connecting = true;
    Wire wire;
    try {
      wire = await connect(_url, _headers());
    } on Exception {
      _connecting = false;
      onRefused?.call();
      _again();
      return;
    }
    _connecting = false;
    if (_closed) {
      unawaited(wire.close());
      return;
    }
    _wire = wire;
    if (_calm) wire.calm = true;
    wire.incoming.listen(_receive, onDone: () => _lost(wire), onError: (_) => _lost(wire), cancelOnError: true);
    connected.value = true;
  }

  void _receive(dynamic data) {
    _failures = 0;
    if (data is! String) return;
    final Json m;
    try {
      m = asMap(jsonDecode(data));
    } on FormatException {
      return;
    }
    final nonce = m['nonce'];
    if (nonce is String && _pending.containsKey(nonce)) {
      final done = _pending.remove(nonce)!;
      if (m['type'] == 'ack' && m['ok'] != true) {
        done.completeError(
          ApiException(asText(m['error']).isEmpty ? 'The server refused this.' : asText(m['error']), data: m),
        );
      } else {
        done.complete(m);
      }
      return;
    }
    _messages.add(m);
  }

  void _lost(Wire wire) {
    if (!identical(_wire, wire)) return;
    _wire = null;
    connected.value = false;
    for (final c in _pending.values) {
      c.completeError(ApiException('The connection was lost.'));
    }
    _pending.clear();
    if (wire.closeCode == 4401) {
      onSignedOut?.call();
    } else {
      _again();
    }
  }

  void _again() {
    if (_closed) return;
    _retry?.cancel();
    final most = _calm && _failures > 8 ? 180000 : 15000;
    final wait = math.min(most, 500 * math.pow(2, math.min(_failures++, 9)).toInt());
    _retry = Timer(Duration(milliseconds: wait), _open);
  }

  /// Sends without waiting for an answer. False when there is no connection.
  bool send(Json message) {
    final w = _wire;
    if (w == null) return false;
    w.send(jsonEncode(message));
    return true;
  }

  /// Sends and waits for the ack; throws [ApiException] when it is refused.
  Future<Json> request(Json message, {Duration timeout = const Duration(seconds: 75)}) {
    final nonce = 'n${++_nonce}';
    final done = Completer<Json>();
    _pending[nonce] = done;
    if (!send({...message, 'nonce': nonce})) {
      _pending.remove(nonce);
      return Future.error(ApiException('Not connected to the server.'));
    }
    return done.future.timeout(
      timeout,
      onTimeout: () {
        _pending.remove(nonce);
        throw ApiException('The server did not answer in time.');
      },
    );
  }

  void close() {
    _closed = true;
    _retry?.cancel();
    final w = _wire;
    _wire = null;
    for (final c in _pending.values) {
      c.completeError(ApiException('Signed out.'));
    }
    _pending.clear();
    connected.value = false;
    unawaited(w?.close());
  }
}
