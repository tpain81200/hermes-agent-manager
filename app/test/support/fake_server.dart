/// A small stand-in for the Hermes Agent Manager server, speaking the client API of docs/API.md.
/// Used by the tests, and by `dart run tool/fake_server.dart` to try the app without Hermes.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';

typedef J = Map<String, dynamic>;

class FakeServer {
  FakeServer._(this._http, {required this.speed}) {
    _http.listen((r) => unawaited(_handle(r).catchError((Object _) {})));
  }

  static Future<FakeServer> start({int port = 0, Duration speed = const Duration(milliseconds: 15)}) async =>
      FakeServer._(await HttpServer.bind(InternetAddress.loopbackIPv4, port), speed: speed);

  static const password = 'demo-password';
  static const token = 'hamt_demo';

  /// The token that is valid now; a password change replaces it.
  String current = token;

  final HttpServer _http;

  /// Pause between streamed pieces.
  final Duration speed;

  int get port => _http.port;
  String get address => 'http://127.0.0.1:$port';

  final sockets = <WebSocket>[];

  /// Every socket operation received, for assertions.
  final ops = <J>[];

  /// Bodies of POST requests by path.
  final posts = <String, List<J>>{};

  /// What speech to text answers, in order; then the last one again.
  List<String> transcripts = ['What is on my list today?'];
  int transcribed = 0;
  final spoken = <String>[];
  String fishKey = '';
  String fishVoice = '';
  int _nextRow = 100;
  int _receipt = 0;
  bool tokenValid = true;

  /// What it runs, and what it knows about newer versions (null: a server from before 0.4.0).
  String version = '9.0.0';
  J? update;

  /// Answers to "Update server": the first at once, the others when asked again. Null: the server is away.
  List<J?> updating = [];
  String refuse = '';

  final prompts = <String, List<J>>{};
  final rows = <String, List<J>>{
    'chat-atlas': [
      {'id': 1, 'role': 'user', 'kind': 'user', 'text': 'Good morning', 'ts': 1767250000.0},
      {
        'id': 2,
        'role': 'assistant',
        'kind': 'assistant',
        'ts': 1767250005.0,
        'text': 'Good morning. **Two** things are waiting:\n\n- the weekly report\n- a backup check',
        'tool_calls': [
          {'id': 't0', 'name': 'calendar.list', 'args': '{"day": "today"}'},
        ],
      },
      {'id': 3, 'role': 'tool', 'kind': 'tool_result', 'tool_call_id': 't0', 'text': '2 entries'},
    ],
    'chat-nova': [],
  };

  static const _agents = {'atlas': 'Atlas', 'nova': 'Nova'};

  Future<void> close() async {
    for (final s in sockets.toList()) {
      unawaited(s.close());
    }
    await _http.close(force: true);
  }

  void _add(WebSocket s, J message) {
    try {
      s.add(jsonEncode(message));
    } on StateError {
      // The client has just gone.
    }
  }

  void push(J message) {
    for (final s in sockets) {
      _add(s, message);
    }
  }

  /// A reverse proxy's login page in front of everything: the code it wants, or null for none.
  String? gateCode;

  /// Set: the conversations belong to this chat app.
  String? chatSource;
  bool archiveHelpers = true, helperArchived = true;
  J? moveJob;
  final moveStarts = <J>[];

  J _moves() => {
    'supported': true,
    'reason': null,
    'job': moveJob,
    'agents': [
      {
        'id': 'atlas',
        'label': 'Atlas',
        'apps': [
          {'id': 'signal', 'label': 'Signal'},
        ],
        'moved': null,
      },
    ],
  };
  int gateStops = 0, gateRound = 1;

  Future<void> _gatePage(HttpRequest r, HttpResponse res) async {
    var error = '';
    if (r.method == 'POST') {
      final f = Uri.splitQueryString(await utf8.decodeStream(r));
      if (f['otp'] == gateCode && f['csrf'] == 'c1') {
        res
          ..statusCode = 303
          ..headers.add('set-cookie', 'gate=open$gateRound; Path=/; Max-Age=2592000; Secure; HttpOnly; SameSite=Lax')
          ..headers.set('location', '/');
        return res.close();
      }
      error = '<p class="err">Wrong code.</p>';
      res.statusCode = 401;
    }
    res
      ..headers.contentType = ContentType.html
      ..write(
        '<h1>Gate</h1><form method="post" action="/gate/login"><input type="hidden" name="csrf" value="c1">'
        '<label for="c">Authenticator code</label><input id="c" name="otp" maxlength="6">'
        '<button>Go</button>$error</form>',
      );
    return res.close();
  }

  Future<void> _handle(HttpRequest r) async {
    final path = r.uri.path, q = r.uri.queryParameters;
    final res = r.response;
    void json(Object body, [int status = 200]) {
      res
        ..statusCode = status
        ..headers.contentType = ContentType.json
        ..write(jsonEncode(body));
      unawaited(res.close());
    }

    if (gateCode != null) {
      if (path == '/gate/login') return _gatePage(r, res);
      if (!(r.headers.value('cookie') ?? '').split('; ').contains('gate=open$gateRound')) {
        gateStops++;
        res
          ..statusCode = 302
          ..headers.set('location', '/gate/login')
          ..headers.contentType = ContentType.html
          ..write('<html>Found</html>');
        return unawaited(res.close());
      }
    }
    if (path == '/healthz') return json({'ok': true, 'app': 'hermes-agent-manager', 'version': '0.1.0', 'api': 1});
    if (path == '/api/token') {
      final b = jsonDecode(await utf8.decodeStream(r)) as J;
      return b['password'] == password
          ? json({'token': token, 'token_type': 'Bearer', 'id': 'x'})
          : json({'error': 'Wrong password.'}, 403);
    }
    if (!tokenValid || r.headers.value('authorization') != 'Bearer $current')
      return json({'error': 'Sign in first.'}, 401);
    if (path == '/api/agents/picture' && r.method == 'GET') {
      final b = pictures[q['profile']];
      if (b == null) return json({'error': 'no picture'}, 404);
      res
        ..headers.contentType = ContentType('image', 'png')
        ..add(b);
      return unawaited(res.close());
    }
    if (path == '/ws') {
      final ws = await WebSocketTransformer.upgrade(r);
      sockets.add(ws);
      ws.add(jsonEncode({'type': 'gateway', 'connected': true}));
      ws.listen((d) => unawaited(_op(ws, jsonDecode(d as String) as J)), onDone: () => sockets.remove(ws));
      return;
    }
    if (path == '/api/live/transcribe') {
      final wav = await r.fold(BytesBuilder(), (b, d) => b..add(d));
      if (utf8.decode(wav.toBytes().sublist(0, 4), allowMalformed: true) != 'RIFF')
        return json({'error': 'not a WAV'}, 400);
      final t = transcripts[math.min(transcribed++, transcripts.length - 1)];
      return json({'ok': true, 'transcript': t, 'ms': 5});
    }
    if (r.method == 'POST') {
      final body = jsonDecode(await utf8.decodeStream(r)) as J;
      (posts[path] ??= []).add(body);
      switch (path) {
        case '/api/live/speak':
          spoken.add(body['text'] as String);
          res.headers
            ..set('X-Sample-Rate', '24000')
            ..set('X-Voice-Engine', 'fish')
            ..contentType = ContentType.binary;
          final pcm = _tone(0.3 + (body['text'] as String).length * 0.045);
          // Odd pieces on purpose: the client has to put samples back together.
          for (var i = 0; i < pcm.length; i += 4801) {
            res.add(pcm.sublist(i, math.min(i + 4801, pcm.length)));
            await res.flush();
          }
          return unawaited(res.close());
        case '/api/agents/picture':
          pictures['${body['profile']}'] = base64Decode('${body['data_b64']}');
          return json({'ok': true, 'picture': 'v1'});
        case '/api/agents/picture/remove':
          pictures.remove('${body['profile']}');
          return json({'ok': true, 'picture': ''});
        case '/api/servers/check':
          return json({
            'attempt': 'a1',
            'url': 'https://cabin.example',
            'name': 'Demo',
            'step': 'code',
            'title': 'Gate',
            'label': 'Code',
            'digits': 6,
          });
        case '/api/servers/code':
          final ok = body['code'] == '246810';
          return json({
            'attempt': 'a1', 'url': 'https://cabin.example', 'name': 'Demo', //
            if (ok)
              'step': 'password'
            else ...{
              'step': 'code',
              'title': 'Gate',
              'label': 'Code',
              'error': 'Wrong code.',
            },
          });
        case '/api/servers/add':
          if (body['password'] != password) return json({'error': 'Wrong password.'}, 403);
          far = true;
          return json({'ok': true, 'servers': _servers()});
        case '/api/servers/remove':
          far = false;
          return json({'servers': _servers()});
        case '/api/password':
          if (body['current'] != password) return json({'error': 'Wrong password.'}, 403);
          current = 'hamt_new';
          for (final s in sockets.toList()) {
            unawaited(s.close(4401, 'signed out'));
          }
          return json({'ok': true, 'token': current});
        case '/api/live/hangup':
          return json({'ok': true, 'waiting': true});
        case '/api/live/session':
          return json({
            'ok': true,
            'profile': body['profile'],
            'session_id': 'chat-${body['profile']}',
            'created': false,
          });
        case '/api/chat/read' when keepsRead:
          final p = '${body['profile']}', at = (body['at'] as num).toDouble();
          if (at > (readAt[p] ?? 0)) {
            readAt[p] = at;
            push({'type': 'read', 'profile': p, 'at': at});
          }
          return json({'ok': true});
        case '/api/chat/new':
          final id = 'new-${++_receipt}';
          rows[id] = [];
          return json({'ok': true, 'profile': body['profile'], 'session_id': id});
        case '/api/chat/attach':
          return json({'handle': 'h${++_receipt}', 'name': body['filename']});
        case '/api/chat/document':
          return json({'line': "[The user sent a document: '${body['filename']}'.]", 'name': body['filename']});
        case '/api/chat/voice':
          final sid = body['session_id'] as String, sub = 'v${++_receipt}';
          unawaited(_turn(body['profile'] as String, sid, '"This is a voice note"', sub, voice: true));
          return json({
            'ok': true,
            'transcript': 'This is a voice note',
            'receipt': {'submission_id': sub, 'admission_id': 'a$sub', 'status': 'started'},
          });
        case '/api/settings/fish-key':
          fishKey = body['key'] as String;
          return json({'ok': true});
        case '/api/push/apple' when pushAnswers:
          pushDevices.add(body);
          return json({'ok': true, 'on': pushKeys.isNotEmpty});
        case '/api/push/apple/remove' when pushAnswers:
          pushDevices.add(const {});
          return json({'ok': true});
        case '/api/push/apple' || '/api/push/apple/remove':
          return json({'error': 'away'}, 502);
        case '/api/settings/apple-push':
          if (body['key_id'] == '') return json({'error': 'The key ID is missing.'}, 400);
          pushKeys.add(body);
          return json(_settings());
        case '/api/settings/apple-push/remove':
          pushKeys.clear();
          return json(_settings());
        case '/api/settings/fish-test':
          return json({'ok': fishKey.startsWith('good'), 'error': 'key refused', 'ms': 200});
        case '/api/settings/speaking':
          return json(_settings());
        case '/api/platform-move/plan':
          return json({
            'working': null,
            'agents': [
              {
                'id': 'atlas',
                'label': 'Atlas',
                'blocker': null,
                'conversations': 1,
                'messages': 3,
                'jobs': ['Morning note'],
                'mentions': ['Morning note'],
                'env_lines': 4,
              },
            ],
          });
        case '/api/platform-move/start':
          moveStarts.add(body);
          moveJob = {'action': body['action'], 'state': 'done', 'step': 'Done'};
          return json(_moves());
        case '/api/hermes/session/unarchive':
          helperArchived = false;
          return json({'ok': true});
        case '/api/settings':
          if (body['update_check'] is bool) updateCheck = body['update_check'] as bool;
          if (body['archive_helpers'] is bool) archiveHelpers = body['archive_helpers'] as bool;
          final v = body['voice'];
          if (v is Map && v['fish_voice'] is String) fishVoice = v['fish_voice'] as String;
          final own = body['agents'];
          if (own is Map) {
            for (final e in own.entries) {
              ownVoice[e.key as String] = '${(e.value as Map)['fish_voice'] ?? ''}';
            }
          }
          return json(_settings());
        case '/api/updates/server':
          if (refuse.isNotEmpty) return json({'error': refuse}, 409);
          return json((update = updating.removeAt(0))!);
        case '/api/settings/voice-everywhere':
          everywhere = true;
          return json(_settings());
      }
      return json({'ok': true});
    }
    switch (path) {
      case '/api/bootstrap':
        return json({
          'app': 'hermes-agent-manager',
          'version': version,
          'update': ?update,
          'api': 1,
          'name': 'Demo',
          'agents': [
            for (final a in _agents.entries)
              {
                'id': a.key,
                'label': a.value,
                'picture': pictures.containsKey(a.key) ? 'v1' : '',
                'chat': {'id': 'chat-${a.key}', 'source': 'telegram', 'title': 'Main chat'},
              },
            if (far)
              {
                'id': 's00000001~atlas',
                'label': 'Atlas (Cabin)',
                'server': {'id': 's00000001', 'name': 'Cabin'},
                'up': farUp,
                'chat': {'id': 'chat-atlas', 'source': 'telegram', 'title': 'Main chat'},
              },
          ],
          'servers': _servers(),
          'platforms': {'telegram': 'Telegram', 'ham': 'App'},
          'voice': {'ready': true, 'engine': 'fish', 'local': true},
          'bridge': {'connected': true, 'error': null},
        });
      case '/api/hermes/sessions':
        return json({
          'sessions': [
            for (final a in _agents.keys)
              {
                'id': 'chat-$a',
                'profile': a,
                'source': 'telegram',
                'title': 'Main chat',
                'last_at': 1767250005.0,
                'message_count': rows['chat-$a']!.length,
                'chat_pinned': true,
                if (rows['chat-$a']!.isNotEmpty)
                  'last_message': {
                    'role': newest(a)['role'],
                    'text': newest(a)['kind'] == 'assistant'
                        ? '${newest(a)['text']}'.split('\n').first
                        : newest(a)['text'],
                    'ts': newest(a)['ts'],
                  },
                if (keepsRead) 'read_at': readAt[a] ??= (newest(a)['ts'] as num? ?? 0).toDouble(),
              },
            {
              'id': 'old-1',
              'profile': 'atlas',
              'source': 'cli',
              'title': 'Trip planning',
              'last_at': 1767150005.0,
              'message_count': 8,
              'ended_at': 1767150009.0,
            },
            {
              'id': 'helper-1',
              'profile': 'atlas',
              'source': 'subagent',
              'parent_session_id': 'old-1',
              'title': 'Old helper',
              'last_at': 1767100000.0,
              'message_count': 2,
              'ended_at': 1767100009.0,
              'archived': helperArchived ? 1 : 0,
            },
            {
              'id': 'run-1',
              'profile': 'atlas',
              'source': 'cron',
              'title': 'Nightly check',
              'last_at': 1767200000.0,
              'message_count': 3,
              'machine': true,
            },
          ],
          'pinned': <String, String>{},
        });
      case '/api/hermes/session':
        final id = q['id']!;
        return json({
          'id': id,
          'title': 'Main chat',
          if (id == 'helper-1') 'archived': helperArchived ? 1 : 0,
          'can_send': id != 'old-1',
          'routed': false,
          'chat_platform': chatSource != null, // by default an ordinary conversation, not one of a chat app
          if (chatSource != null) ...{'source': chatSource, 'routed': true, 'chat_type': 'dm', 'main': true},
          'ended_at': id == 'old-1' ? 1.0 : null,
        });
      case '/api/hermes/messages':
        final after = int.parse(q['after_id'] ?? '0');
        return json({
          'rows': [
            for (final r in rows[q['id']] ?? <J>[])
              if ((r['id'] as int) > after) r,
          ],
          'has_more': false,
        });
      case '/api/hermes/subagents':
        helpersAsked++;
        return helpersFail ? json({'error': 'away'}, 502) : json({'subagents': helpers});
      case '/api/owner-input':
        return json({'pending': <J>[]});
      case '/api/platform-move':
        return json(_moves());
      case '/api/settings':
        return json(_settings());
      case '/api/settings/fish-voices':
        return json({
          'voices': [
            {
              'id': '0' * 32,
              'title': 'Calm narrator',
              'languages': ['en'],
              'mine': false,
            },
            {
              'id': '1' * 32,
              'title': 'Bright guide',
              'languages': ['en', 'de'],
              'mine': true,
            },
          ],
        });
      case '/api/updates':
        if (updating.isNotEmpty) {
          final next = updating.removeAt(0);
          if (next == null) return json({'error': 'away'}, 502);
          update = next;
        }
        return json({...?update, 'blocked': ''});
      case '/api/devices':
        return json({
          'devices': [
            {'id': 'x', 'client': 'Linux app', 'current': true, 'used': 1767250005.0},
          ],
        });
    }
    return json({'error': 'not found'}, 404);
  }

  final pictures = <String, List<int>>{};

  /// Up to when each main conversation was read; an older server keeps nothing.
  final readAt = <String, double>{};
  bool keepsRead = true;
  J newest(String agent) =>
      rows['chat-$agent']!.lastWhere((r) => r['kind'] == 'assistant' || r['kind'] == 'user', orElse: () => {});

  /// The helpers of every conversation, and whether asking for them fails.
  List<J> helpers = [];
  bool helpersFail = false;
  int helpersAsked = 0;

  /// An added server with one agent.
  bool far = false, farUp = true;
  List<J> _servers() => [
    if (far)
      {
        'id': 's00000001',
        'name': 'Cabin',
        'url': 'https://cabin.example',
        'state': farUp ? 'online' : 'offline', //
        'error': '', 'hermes': farUp, 'agents': 1,
      },
  ];

  bool everywhere = false;
  final ownVoice = <String, String>{};

  bool updateCheck = true;

  /// What iPhones said about themselves; an empty one: removed.
  final pushDevices = <J>[];
  bool pushAnswers = true;

  /// What was sent as a key for iPhone notifications.
  final pushKeys = <J>[];

  J _settings() => {
    'name': 'Demo',
    'update_check': updateCheck,
    'archive_helpers': archiveHelpers,
    'agents': {
      for (final a in _agents.entries)
        a.key: {'label': a.value, 'fish_voice': ownVoice[a.key] ?? '', 'everywhere': everywhere},
    },
    'voice': {
      'engine': 'auto',
      'fish_voice': fishVoice,
      'piper_voice': '',
      'fish_key': {'set': fishKey.isNotEmpty, 'source': 'app'},
    },
    'apple_push': {'set': pushKeys.isNotEmpty, 'app': pushKeys.isEmpty ? '' : 'com.example.app'},
    'stt': {
      'model': 'base',
      'models': ['tiny', 'base', 'small'],
    },
    'options': {
      'engines': ['auto', 'fish', 'piper'],
      'piper_voices': [
        {'id': 'demo-voice', 'label': 'Demo voice', 'installed': false},
      ],
    },
  };

  Uint8List _tone(double seconds) {
    final n = (24000 * seconds).round(), d = ByteData(n * 2);
    for (var i = 0; i < n; i++) {
      final fade = math.min(1.0, math.min(i, n - i) / 600);
      d.setInt16(i * 2, (math.sin(2 * math.pi * 220 * i / 24000) * 6000 * fade).round(), Endian.little);
    }
    return d.buffer.asUint8List();
  }

  // ---------------------------------------------------------------------------------------- live socket

  J _stateOf(String sid, {bool running = false}) => {
    'running': running,
    'pending': <J>[],
    'prompts': prompts[sid] ?? <J>[],
  };

  void event(String profile, String sid, String type, J payload, {bool running = true}) => push({
    'type': 'event',
    'profile': profile,
    'session_id': sid,
    'event': {'type': type, 'payload': payload},
    'state': _stateOf(sid, running: running),
  });

  void store(String profile, String sid, J row) {
    final r = {'id': _nextRow++, 'ts': DateTime.now().millisecondsSinceEpoch / 1000, ...row};
    rows[sid]!.add(r);
    push({
      'type': 'rows',
      'profile': profile,
      'session_id': sid,
      'rows': [r],
    });
  }

  Future<void> _op(WebSocket ws, J m) async {
    ops.add(m);
    final op = m['op'], profile = '${m['profile']}', sid = '${m['session_id']}';
    void ack([J more = const {}]) => _add(ws, {'type': 'ack', 'nonce': m['nonce'], 'ok': true, 'op': op, ...more});
    void refuse(String why) => _add(ws, {'type': 'ack', 'nonce': m['nonce'], 'ok': false, 'op': op, 'error': why});
    switch (op) {
      case 'watch':
        _add(ws, {
          'type': 'watch',
          'profile': profile,
          'session_id': sid,
          'attached': true,
          'error': null,
          ..._stateOf(sid),
        });
      case 'send' || 'live_send' || 'steer':
        if (op == 'live_send' && (prompts[sid] ?? []).isNotEmpty) return refuse('Tap the card first.');
        final sub = 's${++_receipt}';
        ack({
          'receipt': {'submission_id': sub, 'admission_id': 'a$sub', 'status': 'started'},
          'steer': {'mode': 'sent'},
        });
        await _turn(profile, sid, '${m['text']}', sub);
      case 'respond':
        ack();
        prompts[sid] = [];
        event(profile, sid, 'approval.settled', {'prompt_id': m['prompt_id']});
        await _reply(
          profile,
          sid,
          m['answer'] == 'deny' ? 'Understood. I left it alone.' : 'Done. The check has finished.',
        );
      default:
        ack();
    }
  }

  Future<void> _turn(String profile, String sid, String text, String sub, {bool voice = false}) async {
    await Future<void>.delayed(speed);
    store(profile, sid, {
      'role': 'user',
      'kind': 'user',
      'submission_id': sub,
      'text': voice ? '$text\n[Voice note sent from the web app]' : text,
      if (voice) 'voice': {'id': 'f' * 32, 'kind': 'in', 'transcript': 'This is a voice note', 'duration': 2.0},
    });
    event(profile, sid, 'message.start', {});
    if (text.contains('backup')) {
      prompts[sid] = [
        {
          'kind': 'approval',
          'prompt_id': 'p1',
          'command': 'backup --check',
          'description': 'Run the backup check',
          'choices': ['once', 'deny'],
        },
      ];
      event(profile, sid, 'approval.request', prompts[sid]!.first);
      return;
    }
    event(profile, sid, 'tool.start', {'tool_id': 't$sub', 'name': 'notes.search'});
    await Future<void>.delayed(speed * 10);
    event(profile, sid, 'tool.complete', {'tool_id': 't$sub', 'name': 'notes.search'});
    store(profile, sid, {
      'role': 'assistant',
      'kind': 'assistant',
      'text': '',
      'tool_calls': [
        {'id': 't$sub', 'name': 'notes.search', 'args': '{}'},
      ],
    });
    await _reply(profile, sid, 'You have two things today. First the weekly report. Then the backup check at five.');
  }

  Future<void> _reply(String profile, String sid, String full) async {
    for (final w in full.split(RegExp('(?<= )'))) {
      event(profile, sid, 'message.delta', {'text': w});
      await Future<void>.delayed(speed);
    }
    event(profile, sid, 'message.complete', {'text': full, 'status': 'complete'}, running: false);
    store(profile, sid, {'role': 'assistant', 'kind': 'assistant', 'text': full});
  }
}
