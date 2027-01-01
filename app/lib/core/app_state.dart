/// The signed-in state: server, agents, conversations list, private requests.
library;

import 'dart:async';
import 'dart:io';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import 'api.dart';
import 'apple_push.dart';
import 'chat_controller.dart';
import 'fmt.dart' as fmt;
import 'gate.dart';
import 'live_socket.dart';
import 'models.dart';
import 'native.dart';
import 'router.dart';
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
  AppState({required this.prefs, required this.tokens, this.httpClient, this.connect = connectWire}) {
    router.addListener(notifyListeners); // lists show which page is open
  }

  final Prefs prefs;
  final TokenStore tokens;

  /// Replaced in tests.
  final http.Client Function()? httpClient;
  final Connect connect;
  final router = AppRouter();
  late final push = ApplePush(() => phase == Phase.signedIn ? _api : null, prefs, notifyListeners);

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
  List<Json> ownerRecent = [];

  /// The server's clock minus this device's, in seconds.
  double clockSkew = 0;
  String terminalUrl = '';

  /// A login page in front of the server wants a code before anything works again.
  GateRequired? gate;

  /// /api/status: gateway, bridge and the followed conversations.
  Json status = const {};

  /// Pinned, archived and hidden things, shared with the web app.
  Json marks = const {};
  List<Json> claudeRunning = [], claudeManaged = [];
  Json claudeLimits = const {};

  /// "The agent is done" after a call. Set by the page that can show it.
  void Function(Json notice)? onNotice;

  /// New messages, questions and finished jobs, on all servers. Set by the page that can show them.
  void Function(Json news)? onNews;

  Api get api => _api!;
  LiveSocket get socket => _socket!;
  bool get online => _socket?.connected.value ?? false;

  /// Can messages reach the agents right now?
  bool get hermesConnected => _hermes ?? boot?.bridgeConnected ?? false;
  bool? _hermes;
  bool get canWrite => boot?.allowWrites ?? false;
  List<Agent> get profiles => boot?.profiles ?? const [];
  Agent? _profile(String id) => profiles.where((p) => p.id == id).firstOrNull;

  /// Can messages reach this agent right now? One on an added server has its own answer.
  bool agentUp(String id) {
    final a = _profile(id);
    return a?.server == null ? hermesConnected : a!.up;
  }

  /// The added servers, as Settings shows them.
  List<Json> get servers => _servers ?? asMaps(boot?.raw['servers']);
  List<Json>? _servers;

  final _pictures = <String, Uint8List?>{};
  String pictureVersion(String profile) => _profile(profile)?.picture ?? '';

  /// The agent's own picture. Null when it has none, or while it is being fetched.
  Uint8List? picture(String profile) {
    final v = pictureVersion(profile), key = '$profile:$v';
    if (v.isEmpty || _pictures.containsKey(key)) return v.isEmpty ? null : _pictures[key];
    _pictures[key] = null;
    unawaited(_loadPicture(key, profile, v));
    return null;
  }

  Future<void> _loadPicture(String key, String profile, String v) async {
    final api = _api;
    if (api == null) return;
    try {
      _pictures[key] = await api.bytes('/api/agents/picture', {'profile': profile, 'v': v});
      if (identical(api, _api)) notifyListeners();
    } on ApiException {
      Timer(const Duration(minutes: 1), () => _pictures.remove(key)); // its server is away: again later
    }
  }

  int indexOf(String profile) => math.max(0, profiles.indexWhere((p) => p.id == profile));
  List<Agent> get agents => boot?.agents ?? const [];

  final _chats = <String, ({ChatController chat, int users})>{};
  Timer? _poll, _statusPoll, _sessionsSoon;
  StreamSubscription<Json>? _sub;

  Agent? agent(String id) => agents.where((a) => a.id == id).firstOrNull;
  String labelOf(String profile) => profiles.where((p) => p.id == profile).firstOrNull?.label ?? profile;

  /// Is this agent working in its main conversation?
  bool busy(Agent a) =>
      asMap(asMap(status['watches'])['${a.id}:${a.chatId}'])['running'] == true ||
      sessions.any((s) => s.profile == a.id && s.pinned && s.running);
  Json get gateway => asMap(status['gateway']);
  bool get gatewayUp => gateway['service'] == 'active' || gateway['pid_alive'] == true;
  Json chatApp(String profile) => asMap(asMap(gateway['chat'])[profile]);
  bool isChatApp(String source) => boot?.platforms.containsKey(source) ?? false;
  static const _own = {
    'cli': 'CLI',
    'tui': 'TUI',
    'gui': 'App',
    'local': 'App',
    'oneshot': 'One-shot',
    'cron': 'Cron',
    'subagent': 'Sub-agent',
    'webapp': 'App',
    'tool': 'Tool',
    'acp': 'Editor',
    'desktop': 'Desktop',
    'kanban': 'Kanban', 'webhook': 'Webhook', 'a2a': 'Agent', //
  };
  String platformLabel(String source) =>
      boot?.platforms[source] ??
      _own[source] ??
      (source.isEmpty ? '?' : source[0].toUpperCase() + source.substring(1).replaceAll('_', ' '));

  // ------------------------------------------------------------------------------------------ sign in / out

  Future<void> start() async {
    final base = parseServerAddress(prefs.address);
    final token = base == null ? null : await tokens.read();
    if (base == null || token == null) {
      phase = Phase.signedOut;
      notifyListeners();
      return;
    }
    _enter(await _open(base, token));
  }

  CookieJar? _jar;

  Future<Api> _open(Uri base, [String? token]) async {
    var jar = _jar;
    if (jar == null || jar.origin != base.origin) jar = _jar = CookieJar.decode(base.origin, await tokens.readGate());
    final kept = jar;
    return Api(
      base,
      token: token,
      client: httpClient?.call(),
      cookies: kept,
      onCookies: () => unawaited(tokens.writeGate(kept.encode())),
    );
  }

  /// The code form of the page in front of [base]. Works before and after sign-in.
  Future<GateForm> gateForm(Uri base, GateRequired g) async {
    final api = await _open(base);
    try {
      return await api.gateForm(g.page);
    } finally {
      api.close();
    }
  }

  /// Null when the code was right, else what the page says.
  Future<String?> gateAnswer(Uri base, GateForm form, String code) async {
    final api = await _open(base);
    try {
      final no = await api.gateAnswer(form, code);
      if (no != null) return no;
    } finally {
      api.close();
    }
    if (gate != null) {
      gate = null;
      notifyListeners();
      _socket?.nudge();
      unawaited(refresh());
    }
    return null;
  }

  /// Throws [ApiException] with a message for the user.
  Future<void> signIn(Uri base, String password) async {
    final api = await _open(base);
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
      }
      ..onGate = (g) {
        if (gate != null || phase != Phase.signedIn) return;
        gate = g;
        notifyListeners();
      };
    final socket = _socket = LiveSocket(
      api.socketUrl,
      () => api.authHeaders,
      connect: connect,
      onSignedOut: () => unawaited(_socketRefused()),
      onRefused: () => unawaited(loadStatus()),
    );
    phase = Phase.signedIn;
    error = null;
    socket.connected.addListener(_onConnection);
    _sub = socket.messages.listen(_onMessage);
    socket.start();
    _poll = Timer.periodic(const Duration(seconds: 30), (_) => _away ? null : unawaited(refresh()));
    _statusPoll = Timer.periodic(const Duration(seconds: 10), (_) => _away ? null : unawaited(loadStatus()));
    if (prefs.get<num>('live.lastNotice', 0) == 0)
      prefs.set('live.lastNotice', DateTime.now().millisecondsSinceEpoch / 1000);
    notifyListeners();
    unawaited(refresh());
    applyNews();
    unawaited(loadMarks());
    unawaited(_loadClaude());
  }

  Future<void> signOut() async {
    final api = _api;
    if (api != null) {
      api.onSignedOut = null;
      try {
        if (await push.remove(api)) await api.post('/api/logout', {}, timeout: const Duration(seconds: 5));
      } on ApiException {
        // The token stays valid on the server until it runs out; it is forgotten here.
      }
    }
    await _drop(null);
    _jar = null;
    await tokens.writeGate(null);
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
    _waited(null);
    unawaited(Native.stay(false));
    push.stop();
    _pictures.clear();
    _readAt.clear();
    _servers = null;
    prefs.set('news.last', 0); // another server has another clock
    phase = Phase.signedOut;
    notice = why;
    _poll?.cancel();
    _statusPoll?.cancel();
    gate = null;
    _hermes = null;
    status = marks = claudeLimits = const {};
    claudeRunning = [];
    claudeManaged = [];
    _ccWatched.clear();
    router.reset();
    _sessionsSoon?.cancel();
    unawaited(_sub?.cancel());
    _socket?.connected.removeListener(_onConnection);
    _socket?.close();
    _api?.close();
    for (final e in _chats.values) {
      e.chat.shutDown();
    }
    _chats.clear();
    boot = null;
    sessions = [];
    sessionsLoaded = false;
    ownerRequests = [];
    notifyListeners();
    await tokens.clear();
  }

  // ------------------------------------------------------------------------------------------ data

  Future<void> refresh() async {
    await Future.wait([loadBoot(), loadStatus(), loadSessions(), loadOwnerRequests()]);
  }

  Future<void> loadStatus() async {
    final api = _api;
    if (api == null || phase != Phase.signedIn) return;
    try {
      final s = await api.get('/api/status');
      if (!identical(api, _api) || phase != Phase.signedIn) return;
      status = s;
      notifyListeners();
    } on ApiException {
      // Shown as offline.
    }
  }

  Future<void> loadMarks() async {
    try {
      marks = await api.get('/api/prefs');
      notifyListeners();
    } on ApiException {
      // Older server.
    }
  }

  /// kind: pins, archived or hidden.
  bool marked(String kind, String key) {
    final v = asMap(marks[kind])[key];
    return v != null && v != false;
  }

  Future<void> mark(String kind, String key, bool on) async {
    marks = await api.post('/api/prefs', {'kind': kind, 'key': key, 'value': on});
    notifyListeners();
  }

  /// Brings a chat back that is archived in Hermes (by the daily sweep, or anywhere else).
  Future<void> unarchive(String profile, String id) async {
    await api.post('/api/hermes/session/unarchive', {'profile': profile, 'id': id});
    if (marked('archived', 'hermes:$profile:$id')) await mark('archived', 'hermes:$profile:$id', false);
    await loadSessions();
  }

  // ------------------------------------------------------------------------------------------ read or new

  /// Up to when each agent's main conversation was read, as far as the server knows. It counts on every device; the copy
  /// in the preferences covers the time without a connection.
  final _readAt = <String, double>{};
  double _read(String profile) => math.max(_readAt[profile] ?? 0, prefs.get<num>('chats.seen.$profile', 0).toDouble());

  void _heardRead(String profile, Object? at) {
    if (at is num && at > (_readAt[profile] ?? 0)) _readAt[profile] = at.toDouble();
  }

  /// Has the agent said something in its main conversation [s] that was on no screen yet?
  bool unread(Session? s) =>
      s != null && s.lastMessageAt > 0 && !s.lastMessageMine && s.lastMessageAt > _read(s.profile) + .001;

  /// Messages up to [at] (the server's clock) were on the screen.
  void markRead(String profile, String sessionId, double at) {
    final api = _api;
    if (at <= 0 || api == null || phase != Phase.signedIn || agent(profile)?.chatId != sessionId) return;
    if (at > prefs.get<num>('chats.seen.$profile', 0)) {
      prefs.set('chats.seen.$profile', at);
      scheduleMicrotask(notifyListeners); // this can come out of a page that is just being closed
    }
    final before = _readAt[profile] ?? 0;
    if (at <= before + .001) return;
    _readAt[profile] = at;
    unawaited(_tellRead(api, profile, sessionId, at, before));
  }

  Future<void> _tellRead(Api api, String profile, String sessionId, double at, double before) async {
    try {
      await api.post('/api/chat/read', {'profile': profile, 'session_id': sessionId, 'at': at});
    } on ApiException {
      // The next message, or coming back to the app, tries again.
      if (_readAt[profile] == at) _readAt[profile] = before;
    }
  }

  /// Now, on the server's clock.
  double get serverNow => DateTime.now().millisecondsSinceEpoch / 1000 + clockSkew;

  // ------------------------------------------------------------------------------------------ Claude Code

  /// Names this app to the server, so that only one place drives a session at a time.
  final String clientId = () {
    final r = math.Random.secure();
    return 'c${[for (var i = 0; i < 12; i++) r.nextInt(256).toRadixString(16).padLeft(2, '0')].join()}';
  }();
  final _ccWatched = <String>{};

  Future<Json> cc(String op, [Json more = const {}, Duration timeout = const Duration(seconds: 90)]) =>
      socket.request({'op': op, 'client': clientId, ...more}, timeout: timeout);

  /// Live messages of a session (`cc`, `cc_state`) from now on; its state as it is.
  Future<Json> ccAttach(String sid) async {
    _ccWatched.add(sid);
    return asMap((await cc('cc.attach', {'sid': sid}))['state']);
  }

  void ccDetach(String sid) {
    _ccWatched.remove(sid);
    if (phase == Phase.signedIn) socket.send({'op': 'cc.detach', 'client': clientId, 'sid': sid});
  }

  /// States that arrive when the connection is back.
  final ccAttached = ValueNotifier<(String, Json)?>(null);

  Future<void> _loadClaude() async {
    final api = _api!;
    try {
      final (r, l) = await (api.get('/api/claude/running'), api.get('/api/claude/live')).wait;
      if (!identical(api, _api) || phase != Phase.signedIn) return;
      claudeRunning = asMaps(r['running']);
      claudeManaged = asMaps(l['sessions']);
      claudeLimits = l;
      notifyListeners();
    } on ParallelWaitError {
      // No Claude Code on this server.
    }
  }

  Future<void> loadBoot() async {
    final api = _api;
    if (api == null) return;
    try {
      final b = Bootstrap.from(await api.get('/api/bootstrap'));
      if (!identical(api, _api) || phase != Phase.signedIn) return;
      boot = b;
      _servers = null;
      _hermes = b.bridgeConnected;
      fmt.setZone(b.timezone);
      error = null;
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
      for (final s in sessions.where((s) => s.pinned)) {
        _heardRead(s.profile, s.readAt);
        // An older server does not know: what is there the first time counts as read.
        if (s.readAt == null && prefs.get<num?>('chats.seen.${s.profile}', null) == null)
          prefs.set('chats.seen.${s.profile}', s.lastMessageAt);
      }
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
      _setOwner(await api.get('/api/owner-input'));
    } on ApiException {
      // Older or limited server: no private requests.
    }
  }

  void _setOwner(Json snap) {
    final now = snap['now'];
    if (now is num) clockSkew = now - DateTime.now().millisecondsSinceEpoch / 1000;
    terminalUrl = asText(snap['terminal_url']);
    ownerRecent = asMaps(snap['recent']);
    ownerRequests = asMaps(snap['pending']).map(OwnerRequest.from).where((r) => r.id.isNotEmpty).toList();
    if (phase == Phase.signedIn) notifyListeners();
  }

  Future<void> answerOwner(OwnerRequest r, Json answer) async {
    await api.post('/api/owner-input/respond', {'id': r.id, 'profile': r.profile, ...answer});
    ownerRequests = [
      for (final x in ownerRequests)
        if (x.id != r.id) x,
    ];
    notifyListeners();
  }

  void _onConnection() {
    if (online) {
      unawaited(refresh());
      unawaited(catchUpNotices());
      unawaited(_catchUpNews());
      unawaited(push.tell());
      for (final sid in _ccWatched) {
        cc('cc.attach', {'sid': sid}).then((r) => ccAttached.value = (sid, asMap(r['state']))).ignore();
      }
    }
    notifyListeners();
  }

  void _onMessage(Json m) {
    switch (m['type']) {
      case 'gateway':
        _hermes = m['connected'] == true;
        notifyListeners();
        unawaited(loadBoot());
      case 'routes' || 'settings':
        unawaited(loadBoot());
        if (m['type'] == 'settings') unawaited(push.tell());
      case 'claude_running':
        claudeRunning = asMaps(m['running']);
        notifyListeners();
      case 'cc_managed':
        claudeManaged = asMaps(m['sessions']);
        notifyListeners();
      case 'notice':
        _notice(asMap(m['notice']));
      case 'news':
        _news(asMap(m['notice']));
      case 'servers':
        _servers = asMaps(m['servers']);
        notifyListeners();
      case 'read':
        _heardRead(asText(m['profile']), m['at']);
        notifyListeners();
      case 'sessions_changed':
        _sessionsSoon?.cancel();
        _sessionsSoon = Timer(const Duration(milliseconds: 400), () => unawaited(loadSessions()));
      case 'owner_input':
        _setOwner(m);
    }
  }

  // ------------------------------------------------------------------------------------------ notifications

  /// Asks for permission and stays connected, or stops that, as the settings say.
  void applyNews() {
    if (phase != Phase.signedIn) return;
    if (prefs.news) unawaited(Native.allow());
    unawaited(Native.stay(prefs.news && prefs.background));
    push.start();
  }

  /// Is this conversation open in the app?
  bool isOpen(String profile, String sessionId) => _chats.containsKey('$profile:$sessionId');

  void _news(Json n) {
    final at = n['at'] as num? ?? 0;
    if (at <= prefs.get<num>('news.last', 0)) return;
    prefs.set('news.last', at);
    if (prefs.news) onNews?.call(n);
  }

  /// What happened without a connection. Told only when the app is not on the screen: the lists show it anyway.
  Future<void> _catchUpNews() async {
    try {
      final last = prefs.get<num>('news.last', 0), j = await api.get('/api/news', {'after': '$last'});
      final all = asMaps(j['news']);
      if (last > 0 && _away) return all.skip(math.max(0, all.length - 5)).forEach(_news);
      final now = j['now'];
      if (now is num) prefs.set('news.last', now);
    } on ApiException {
      // Older server.
    }
  }

  bool _away = false, _hidden = false;

  /// A phone app that is not on the screen only listens.
  void away() {
    _hidden = true;
    if (!Native.phone || phase != Phase.signedIn) return;
    _away = true;
    _socket?.calm = true;
  }

  final _waiting = <String>{};

  /// The agent works on after a call: keeps the connection until its notice arrives.
  void waitFor(String profile) {
    _waiting.add(profile);
    unawaited(Native.wait('${labelOf(profile)} is still working'));
  }

  void _waited(String? profile) {
    if (_waiting.isEmpty) return;
    profile == null ? _waiting.clear() : _waiting.remove(profile);
    if (_waiting.isEmpty) unawaited(Native.waitEnd());
  }

  void _notice(Json n) {
    _waited(asText(n['profile']));
    final at = n['at'] as num? ?? 0;
    if (at <= prefs.get<num>('live.lastNotice', 0)) return; // seen before the connection dropped
    prefs.set('live.lastNotice', at);
    if (prefs.notify) onNotice?.call(n);
  }

  /// What ended while the app had no connection.
  Future<void> catchUpNotices() async {
    try {
      final j = await api.get('/api/live/notices', {'after': '${prefs.get<num>('live.lastNotice', 0)}'});
      final all = asMaps(j['notices']);
      all.skip(math.max(0, all.length - 3)).forEach(_notice);
    } on ApiException {
      // Older server.
    }
  }

  /// The app came back to the front.
  void resumed() {
    _away = _hidden = false;
    if (phase != Phase.signedIn) return;
    _socket?.calm = false;
    _socket?.nudge();
    unawaited(refresh());
    unawaited(push.tell());
    for (final e in _chats.values) {
      e.chat.cameBack();
    }
    onResumed.value++;
  }

  /// Counts up each time the app comes back to the front.
  final onResumed = ValueNotifier(0);

  /// Can the owner see the app right now?
  bool get looking => !_hidden;

  // ------------------------------------------------------------------------------------------ conversations

  /// What another app shared, for the composer of this agent's main conversation. Nothing is sent by itself.
  (String profile, Shared what)? incoming;
  void setIncoming((String, Shared)? s) {
    incoming = s;
    notifyListeners();
  }

  /// The shared controller of a conversation. Pair every call with [release].
  ChatController acquire(String profile, String sessionId) {
    final key = '$profile:$sessionId';
    final have = _chats[key];
    if (have != null) {
      _chats[key] = (chat: have.chat, users: have.users + 1);
      return have.chat;
    }
    final c = ChatController(api, socket, profile, sessionId)
      ..platformLabel = platformLabel
      ..hermesUp = (() => agentUp(profile))
      ..server = (() => _profile(profile)?.server)
      ..follow();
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
    await loadBoot();
    unawaited(loadSessions());
    return id;
  }

  void setPref(void Function(Prefs p) change) {
    change(prefs);
    notifyListeners();
  }
}
