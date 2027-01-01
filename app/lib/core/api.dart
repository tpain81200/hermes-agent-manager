/// REST calls to a Hermes Agent Manager server (docs/API.md).
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';

import 'package:http/http.dart' as http;
import 'package:http/io_client.dart';

import 'gate.dart';
import 'models.dart';

class ApiException implements Exception {
  ApiException(this.message, {this.status = 0, this.data = const {}});
  final String message;

  /// The whole answer, when it says more than the message.
  final Json data;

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

bool isThisDevice(Uri u) =>
    u.host == 'localhost' || u.host == '::1' || RegExp(r'^127\.\d+\.\d+\.\d+$').hasMatch(u.host);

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
  Api(this.base, {this.token, http.Client? client, this.onSignedOut, CookieJar? cookies, this.onGate, this.onCookies})
    : cookies = cookies ?? CookieJar(base.origin),
      _http = client ?? IOClient(HttpClient()..connectionTimeout = const Duration(seconds: 12));

  final Uri base;
  String? token;
  final http.Client _http;

  /// Called when the server no longer accepts the token.
  void Function()? onSignedOut;

  /// What a login page in front of the server handed out.
  final CookieJar cookies;

  /// Called when that page is in the way (again).
  void Function(GateRequired)? onGate;
  void Function()? onCookies;

  /// [path] may carry its own ?query, as in the web app.
  Uri url(String path, [Map<String, String>? query]) =>
      path.contains('?') ? base.resolve(path) : base.replace(path: path, queryParameters: query);

  Uri get socketUrl => base.replace(scheme: base.isScheme('https') ? 'wss' : 'ws', path: '/ws');

  Map<String, String> get authHeaders => {
    if (token != null) 'Authorization': 'Bearer $token',
    'Cookie': ?cookies.header(base),
  };

  Future<http.StreamedResponse> _send(
    String method,
    Uri uri, {
    Object? json,
    List<int>? body,
    String? type,
    Duration timeout = const Duration(seconds: 30),
  }) async {
    final req = http.Request(method, uri)
      ..followRedirects =
          false // never carry the token or password to another address
      ..headers.addAll(authHeaders);
    if (json != null) {
      req.headers['Content-Type'] = 'application/json';
      req.bodyBytes = utf8.encode(jsonEncode(json));
    } else if (body != null) {
      req.headers['Content-Type'] = type ?? 'application/octet-stream';
      req.bodyBytes = body;
    }
    try {
      final res = await _http.send(req).timeout(timeout);
      _takeCookies(res);
      return res;
    } on TimeoutException {
      throw ApiException('The server did not answer in time.');
    } on HandshakeException {
      throw ApiException('The secure connection failed. The certificate of this address is not trusted.');
    } on SocketException {
      throw ApiException('Could not reach the server.');
    } on http.ClientException {
      throw ApiException('Could not reach the server.');
    } on OSError {
      throw ApiException('Could not reach the server.'); // a connection reset at the wrong moment comes as it is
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

  void _takeCookies(http.StreamedResponse res) {
    var changed = false;
    for (final c in res.headersSplitValues['set-cookie'] ?? const <String>[]) {
      changed |= cookies.take(c);
    }
    if (changed) onCookies?.call();
  }

  /// Is this answer not from the server but from a login page in front of it?
  GateRequired? _gate(http.BaseResponse res, List<int> body) {
    final s = res.statusCode, to = res.headers['location'];
    if (const {301, 302, 303, 307, 308}.contains(s) && to != null) {
      final page = base.resolve(to);
      // Another host, or the same page under https: not a login page the app can fill in.
      return page.origin == base.origin && page.path != (res.request?.url.path ?? '') ? GateRequired(page) : null;
    }
    final isHtml = (res.headers['content-type'] ?? '').startsWith('text/html');
    if ((s == 401 || s == 403 || s == 200) &&
        isHtml &&
        GateForm.read(base, utf8.decode(body, allowMalformed: true)) != null) {
      return GateRequired(res.request?.url ?? base);
    }
    return null;
  }

  ApiException _error(http.BaseResponse res, List<int> body) {
    final gate = _gate(res, body);
    if (gate != null) {
      onGate?.call(gate);
      return gate;
    }
    final status = res.statusCode;
    var message = '', data = <String, dynamic>{};
    try {
      data = asMap(jsonDecode(utf8.decode(body, allowMalformed: true)));
      message = asText(data['error']);
    } on FormatException {
      if (status == 421) message = utf8.decode(body, allowMalformed: true).trim();
    }
    if (message.isEmpty) {
      message = status >= 300 && status < 400
          ? 'This address forwards to another one. Enter the final address.'
          : 'The server answered with an error ($status).';
    }
    if (status == 401 && token != null) onSignedOut?.call();
    return ApiException(message, status: status, data: data);
  }

  Future<Json> _json(http.StreamedResponse res, Duration timeout) async {
    final body = await _read(res, timeout);
    if (res.statusCode != 200) throw _error(res, body);
    try {
      return asMap(jsonDecode(utf8.decode(body)));
    } on FormatException {
      final gate = _gate(res, body);
      if (gate != null) {
        onGate?.call(gate);
        throw gate;
      }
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
    if (res.statusCode != 200) throw _error(res, body);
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

  // ---------------------------------------------------------------------------------------- the page in front

  /// The form the page asks to be filled in. Throws when the app cannot do that.
  Future<GateForm> gateForm(Uri page) async {
    if (page.origin != base.origin) throw ApiException('The page in front of this server is at another address.');
    final res = await _send('GET', page);
    final body = utf8.decode(await _read(res, const Duration(seconds: 30)), allowMalformed: true);
    final form = GateForm.read(page, body);
    if (form == null) {
      throw ApiException(
        'A page in front of this server asks for something the app cannot fill in. '
        'See docs/CONNECT.md.',
      );
    }
    return form;
  }

  /// Sends the code. Null when it was right, else what the page says.
  Future<String?> gateAnswer(GateForm form, String code) async {
    final res = await _send(
      'POST',
      form.action,
      type: 'application/x-www-form-urlencoded',
      body: utf8.encode(Uri(queryParameters: {...form.hidden, form.field: code}).query),
    );
    final body = utf8.decode(await _read(res, const Duration(seconds: 30)), allowMalformed: true);
    final again = GateForm.read(form.action, body);
    if (again != null) return again.error.isEmpty ? 'That code did not work.' : again.error;
    if (res.statusCode >= 400) return 'The page answered with an error (${res.statusCode}).';
    return null;
  }

  Future<String> signIn(String password, String client) async {
    final j = await post('/api/token', {'password': password, 'client': client}, timeout: const Duration(seconds: 30));
    final t = asText(j['token']);
    if (t.isEmpty) throw ApiException('The server did not return a sign-in token.');
    return token = t;
  }

  Future<String> transcribe(String profile, Uint8List wav) async {
    const limit = Duration(seconds: 90);
    final res = await _send(
      'POST',
      url('/api/live/transcribe', {'profile': profile}),
      body: wav,
      type: 'audio/wav',
      timeout: limit,
    );
    final j = await _json(res, limit);
    if (j['ok'] != true) throw ApiException(asText(j['error']).isEmpty ? 'Speech to text failed.' : asText(j['error']));
    return asText(j['transcript']);
  }

  Future<SpeechStream> speak(String profile, String text) async {
    final res = await _send('POST', url('/api/live/speak'), json: {'profile': profile, 'text': text});
    if (res.statusCode != 200) throw _error(res, await _read(res, const Duration(seconds: 10)));
    return SpeechStream(
      int.tryParse(res.headers['x-sample-rate'] ?? '') ?? 24000,
      res.headers['x-voice-engine'] ?? '',
      res.stream,
    );
  }

  void close() => _http.close();
}
