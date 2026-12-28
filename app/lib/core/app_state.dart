/// The signed-in state: server, agents, conversations list, private requests.
library;

import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import 'api.dart';
import 'chat_controller.dart';
import 'live_socket.dart';
import 'models.dart';
import 'storage.dart';

enum Phase { starting, signedOut, signedIn }

String deviceName() => switch (Platform.operatingSystem) {
      'android' => 'Android app',
      'ios' => 'iOS app',
      'macos' => 'macOS app',
      'windows' => 'Windows app',
      _ => 'Linux app',
    };

class AppState extends ChangeNotifier {
  AppState({required this.prefs, required this.tokens, this.httpClient, this.connect = connectWire});

  final Prefs prefs;
  final TokenStore tokens;

  /// Replaced in tests.
  final http.Client Function()? httpClient;
  final Connect connect;

  Phase phase = Phase.starting;

  /// Why the user has to sign in again, or that the token could not be stored.
  String? notice;
  String? error;
  Api? _api;
  LiveSocket? _socket;
  Bootstrap? boot;
  List<Session> sessions = [];
  bool sessionsLoaded = false;
  List<OwnerRequest> ownerRequests = [];

  Api get api => _api!;
  LiveSocket get socket => _socket!;
  bool get online => _socket?.connected.value ?? false;

  /// Can messages reach the agents right now?
  bool get hermesConnected => boot?.bridgeConnected ?? false;
  List<Agent> get agents => boot?.agents ?? const [];

  final _chats = <String, ({ChatController chat, int users})>{};
  final _home = <String, ChatController>{};
  Timer? _poll, _sessionsSoon;
  StreamSubscription<Json>? _sub;

  Agent? agent(String id) => agents.where((a) => a.id == id).firstOrNull;
  String labelOf(String profile) => agent(profile)?.label ?? profile;
  String platformLabel(String source) => switch (boot?.platforms[source]) {
        final String l => l,
        _ => const {'cli': 'Terminal', 'tui': 'Terminal', 'cron': 'Scheduled', 'subagent': 'Sub-agent', 'webapp': 'Web'}[
                source] ??
            source,
      };

  // ------------------------------------------------------------------------------------------ sign in / out

  Future<void> start() async {
    final base = parseServerAddress(prefs.address);
    final token = base == null ? null : await tokens.read();
    if (base == null || token == null) {
      phase = Phase.signedOut;
      notifyListeners();
      return;
    }
    _enter(Api(base, token: token, client: httpClient?.call()));
  }

  /// Throws [ApiException] with a message for the user.
  Future<void> signIn(Uri base, String password) async {
    final api = Api(base, client: httpClient?.call());
    try {
      await api.check();
      final token = await api.signIn(password, deviceName());
      prefs.address = '$base';
      notice = await tokens.write(token)
          ? null
          : 'This device has no secure storage, so you will have to sign in again next time.';
    } catch (_) {
      api.close();
      rethrow;
    }
    _enter(api);
  }

  void _enter(Api api) {
    _api = api
      ..onSignedOut = () {
        if (_passwordChange == null) unawaited(_drop('Please sign in again.'));
      };
    final socket = _socket = LiveSocket(api.socketUrl, () => api.authHeaders,
        connect: connect, onSignedOut: () => unawaited(_socketRefused()));
    phase = Phase.signedIn;
    error = null;
    socket.connected.addListener(_onConnection);
    _sub = socket.messages.listen(_onMessage);
    socket.start();
    _poll = Timer.periodic(const Duration(seconds: 30), (_) => unawaited(refresh()));
    notifyListeners();
    unawaited(refresh());
  }

  Future<void> signOut() async {
    final api = _api;
    if (api != null) {
      api.onSignedOut = null;
      try {
        await api.post('/api/logout', {}, timeout: const Duration(seconds: 5));
      } on ApiException {
        // The token stays valid on the server until it runs out; it is forgotten here.
      }
    }
    await _drop(null);
  }

  /// The server closed the live socket because of its token. After a password change there is a new one.
  Future<void> _socketRefused() async {
    try {
      await _passwordChange;
    } on ApiException {
      // Shown where the password was changed.
    }
    final api = _api, socket = _socket;
    if (phase != Phase.signedIn || api == null) return;
    try {
      await api.get('/api/bootstrap'); // 401 signs out
    } on ApiException {
      // Not reachable, or signed out by now.
    }
    if (phase == Phase.signedIn && identical(socket, _socket)) socket?.nudge();
  }

  Future<void>? _passwordChange;

  /// Ends every other sign-in; this one goes on with the new token from the answer.
  Future<void> changePassword(String current, String next) async {
    final api = this.api;
    final change = () async {
      final j = await api.post('/api/password', {'current': current, 'new': next});
      final t = asText(j['token']);
      if (t.isEmpty) return;
      api.token = t;
      await tokens.write(t);
    }();
    _passwordChange = change;
    try {
      await change;
    } finally {
      _passwordChange = null;
    }
  }

  Future<void> _drop(String? why) async {
    if (phase != Phase.signedIn) return;
    phase = Phase.signedOut;
    notice = why;
    _poll?.cancel();
    _sessionsSoon?.cancel();
    unawaited(_sub?.cancel());
    _socket?.connected.removeListener(_onConnection);
    _socket?.close();
    _api?.close();
    for (final e in _chats.values) {
      e.chat.shutDown();
    }
    _chats.clear();
    _home.clear();
    boot = null;
    sessions = [];
    sessionsLoaded = false;
    ownerRequests = [];
    notifyListeners();
    await tokens.clear();
  }

  // ------------------------------------------------------------------------------------------ data

  Future<void> refresh() async {
    await Future.wait([loadBoot(), loadSessions(), loadOwnerRequests()]);
  }

  Future<void> loadBoot() async {
    final api = _api;
    if (api == null) return;
    try {
      final b = Bootstrap.from(await api.get('/api/bootstrap'));
      if (!identical(api, _api) || phase != Phase.signedIn) return;
      boot = b;
      error = null;
      _followHomeChats();
    } on ApiException catch (e) {
      error = e.message;
    }
    if (phase == Phase.signedIn) notifyListeners();
  }

  Future<void> loadSessions() async {
    final api = _api;
    if (api == null) return;
    try {
      final j = await api.get('/api/hermes/sessions', {'profile': 'all'});
      if (!identical(api, _api) || phase != Phase.signedIn) return;
      sessions = asMaps(j['sessions']).map(Session.from).where((s) => s.id.isNotEmpty).toList();
      sessionsLoaded = true;
      notifyListeners();
    } on ApiException {
      // Shown by loadBoot; the old list stays.
    }
  }

  Future<void> loadOwnerRequests() async {
    final api = _api;
    if (api == null) return;
    try {
      _setOwner((await api.get('/api/owner-input'))['pending']);
    } on ApiException {
      // Older or limited server: no private requests.
    }
  }

  void _setOwner(Object? pending) {
    ownerRequests = asMaps(pending).map(OwnerRequest.from).where((r) => r.id.isNotEmpty).toList();
    if (phase == Phase.signedIn) notifyListeners();
  }

  Future<void> answerOwner(OwnerRequest r, Json answer) async {
    await api.post('/api/owner-input/respond', {'id': r.id, 'profile': r.profile, ...answer});
    ownerRequests = [for (final x in ownerRequests) if (x.id != r.id) x];
    notifyListeners();
  }

  void _onConnection() {
    if (online) unawaited(refresh());
    notifyListeners();
  }

  void _onMessage(Json m) {
    switch (m['type']) {
      case 'gateway' || 'routes' || 'settings':
        unawaited(loadBoot());
      case 'sessions_changed':
        _sessionsSoon?.cancel();
        _sessionsSoon = Timer(const Duration(milliseconds: 400), () => unawaited(loadSessions()));
      case 'owner_input':
        _setOwner(m['pending']);
    }
  }

  /// The app came back to the front.
  void resumed() {
    if (phase != Phase.signedIn) return;
    _socket?.nudge();
    unawaited(refresh());
  }

  // ------------------------------------------------------------------------------------------ conversations

  /// The shared controller of a conversation. Pair every call with [release].
  ChatController acquire(String profile, String sessionId) {
    final key = '$profile:$sessionId';
    final have = _chats[key];
    if (have != null) {
      _chats[key] = (chat: have.chat, users: have.users + 1);
      return have.chat;
    }
    final c = ChatController(api, socket, profile, sessionId)..follow();
    _chats[key] = (chat: c, users: 1);
    return c;
  }

  void release(ChatController c) {
    final key = '${c.profile}:${c.sessionId}';
    final have = _chats[key];
    if (have == null || !identical(have.chat, c)) return;
    if (have.users > 1) {
      _chats[key] = (chat: c, users: have.users - 1);
    } else {
      _chats.remove(key);
      c.shutDown();
    }
  }

  /// Follow each agent's main conversation, so the home screen shows who is working and who needs a tap.
  /// The server allows 16 followed conversations per connection; 10 leaves room for opened ones.
  void _followHomeChats() {
    final want = {for (final a in agents.where((a) => a.chatId != null).take(10)) a.id: a.chatId!};
    for (final id in _home.keys.toList()) {
      final c = _home[id]!;
      if (want[id] == c.sessionId) continue;
      _home.remove(id);
      c.removeListener(notifyListeners);
      release(c);
    }
    want.forEach((id, chat) {
      if (_home.containsKey(id)) return;
      _home[id] = acquire(id, chat)..addListener(notifyListeners);
    });
  }

  ChatController? homeChat(String agentId) => _home[agentId];

  /// The conversation for a Live call: the agent's main one, or a new one.
  Future<String> liveSession(String profile) async {
    final j = await api.post('/api/live/session', {'profile': profile});
    final id = asText(j['session_id']);
    if (id.isEmpty) throw ApiException('The server did not open a conversation.');
    return id;
  }

  Future<String> newChat(String profile) async {
    final j = await api.post('/api/chat/new', {'profile': profile});
    final id = asText(j['session_id']);
    if (id.isEmpty) throw ApiException('The server did not open a conversation.');
    unawaited(loadSessions());
    return id;
  }

  void setPref(void Function(Prefs p) change) {
    change(prefs);
    notifyListeners();
  }
}
