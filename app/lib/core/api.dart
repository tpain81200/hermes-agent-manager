/// REST calls to a Hermes Agent Manager server (docs/API.md).
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:http/io_client.dart';

import 'models.dart';

class ApiException implements Exception {
  ApiException(this.message, {this.status = 0});
  final String message;

  /// HTTP status, or 0 when the server was not reached.
  final int status;

  @override
  String toString() => message;
}

/// What the user typed, as a base address. Null when it cannot be one.
/// Without a scheme: this device gets http, everything else https.
Uri? parseServerAddress(String typed) {
  var s = typed.trim();
  if (s.isEmpty) return null;
  if (!s.contains('://')) {
    final guess = Uri.tryParse('http://$s');
    if (guess == null) return null;
    s = '${isThisDevice(guess) ? 'http' : 'https'}://$s';
  }
  final u = Uri.tryParse(s);
  if (u == null || !(u.isScheme('http') || u.isScheme('https')) || u.host.isEmpty || u.userInfo.isNotEmpty) return null;
  if (u.host.contains(' ') || u.host.contains('%')) return null;
  return Uri(scheme: u.scheme, host: u.host, port: u.hasPort ? u.port : null);
}

bool isThisDevice(Uri u) => u.host == 'localhost' || u.host == '::1' || RegExp(r'^127\.\d+\.\d+\.\d+$').hasMatch(u.host);

/// Would a password sent here be readable on the way?
bool isUnprotected(Uri u) => u.isScheme('http') && !isThisDevice(u);

class SpeechStream {
  SpeechStream(this.rate, this.engine, this.bytes);
  final int rate;
  final String engine;

  /// Signed 16-bit little-endian mono PCM. Cancelling the subscription closes the request.
  final Stream<List<int>> bytes;
}

class Api {
  Api(this.base, {this.token, http.Client? client, this.onSignedOut})
      : _http = client ?? IOClient(HttpClient()..connectionTimeout = const Duration(seconds: 12));

  final Uri base;
  String? token;
  final http.Client _http;

  /// Called when the server no longer accepts the token.
  void Function()? onSignedOut;

  Uri url(String path, [Map<String, String>? query]) => base.replace(path: path, queryParameters: query);

  Uri get socketUrl => base.replace(scheme: base.isScheme('https') ? 'wss' : 'ws', path: '/ws');

  Map<String, String> get authHeaders => {if (token != null) 'Authorization': 'Bearer $token'};

  Future<http.StreamedResponse> _send(String method, Uri uri,
      {Object? json, List<int>? body, String? type, Duration timeout = const Duration(seconds: 30)}) async {
    final req = http.Request(method, uri)
      ..followRedirects = false // never carry the token or password to another address
      ..headers.addAll(authHeaders);
    if (json != null) {
      req.headers['Content-Type'] = 'application/json';
      req.bodyBytes = utf8.encode(jsonEncode(json));
    } else if (body != null) {
      req.headers['Content-Type'] = type ?? 'application/octet-stream';
      req.bodyBytes = body;
    }
    try {
      return await _http.send(req).timeout(timeout);
    } on TimeoutException {
      throw ApiException('The server did not answer in time.');
    } on HandshakeException {
      throw ApiException('The secure connection failed. The certificate of this address is not trusted.');
    } on SocketException {
      throw ApiException('Could not reach the server.');
    } on http.ClientException {
      throw ApiException('Could not reach the server.');
    }
  }

  Future<Uint8List> _read(http.StreamedResponse res, Duration timeout) async {
    try {
      return await res.stream.toBytes().timeout(timeout);
    } on TimeoutException {
      throw ApiException('The server did not answer in time.');
    } on Exception {
      throw ApiException('The connection was lost.');
    }
  }

  ApiException _error(int status, List<int> body) {
    var message = '';
    try {
      message = asText(asMap(jsonDecode(utf8.decode(body, allowMalformed: true)))['error']);
    } on FormatException {
      if (status == 421) message = utf8.decode(body, allowMalformed: true).trim();
    }
    if (message.isEmpty) {
      message = status >= 300 && status < 400
          ? 'This address forwards to another one. Enter the final address.'
          : 'The server answered with an error ($status).';
    }
    if (status == 401 && token != null) onSignedOut?.call();
    return ApiException(message, status: status);
  }

  Future<Json> _json(http.StreamedResponse res, Duration timeout) async {
    final body = await _read(res, timeout);
    if (res.statusCode != 200) throw _error(res.statusCode, body);
    try {
      return asMap(jsonDecode(utf8.decode(body)));
    } on FormatException {
      throw ApiException('This address does not look like a Hermes Agent Manager server.');
    }
  }

  Future<Json> get(String path, [Map<String, String>? query]) async =>
      _json(await _send('GET', url(path, query)), const Duration(seconds: 30));

  Future<Json> post(String path, Json body, {Duration timeout = const Duration(seconds: 60)}) async =>
      _json(await _send('POST', url(path), json: body, timeout: timeout), timeout);

  Future<Uint8List> bytes(String path, [Map<String, String>? query]) async {
    final res = await _send('GET', url(path, query));
    final body = await _read(res, const Duration(seconds: 90));
    if (res.statusCode != 200) throw _error(res.statusCode, body);
    return body;
  }

  /// Is a Hermes Agent Manager server at this address?
  Future<void> check() async {
    final j = await get('/healthz');
    if (j['app'] != 'hermes-agent-manager') {
      throw ApiException('This address does not look like a Hermes Agent Manager server.');
    }
    if ((asInt(j['api']) ?? 1) > 1) throw ApiException('This server is newer than the app. Please update the app.');
  }

  Future<String> signIn(String password, String client) async {
    final j = await post('/api/token', {'password': password, 'client': client}, timeout: const Duration(seconds: 30));
    final t = asText(j['token']);
    if (t.isEmpty) throw ApiException('The server did not return a sign-in token.');
    return token = t;
  }

  Future<String> transcribe(String profile, Uint8List wav) async {
    const limit = Duration(seconds: 90);
    final res = await _send('POST', url('/api/live/transcribe', {'profile': profile}),
        body: wav, type: 'audio/wav', timeout: limit);
    final j = await _json(res, limit);
    if (j['ok'] != true) throw ApiException(asText(j['error']).isEmpty ? 'Speech to text failed.' : asText(j['error']));
    return asText(j['transcript']);
  }

  Future<SpeechStream> speak(String profile, String text) async {
    final res = await _send('POST', url('/api/live/speak'), json: {'profile': profile, 'text': text});
    if (res.statusCode != 200) throw _error(res.statusCode, await _read(res, const Duration(seconds: 10)));
    return SpeechStream(
        int.tryParse(res.headers['x-sample-rate'] ?? '') ?? 24000, res.headers['x-voice-engine'] ?? '', res.stream);
  }

  void close() => _http.close();
}
