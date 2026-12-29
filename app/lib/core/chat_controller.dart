/// One conversation: stored rows, the streaming reply on top of them, and what the user sends.
library;

import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';

import 'api.dart';
import 'live_socket.dart';
import 'models.dart';

const imageTypes = ['png', 'jpg', 'jpeg', 'gif', 'webp'];
const documentTypes = ['xlsx', 'xlsm', 'ods', 'docx', 'pptx', 'xls', 'pdf', 'csv', 'tsv', 'txt', 'md', 'json'];

String _flat(String s) => s.split(RegExp(r'\s+')).where((w) => w.isNotEmpty).join(' ');

class RunningTool {
  RunningTool(this.id, this.name, [this.args = '']);
  final String id, name, args;
  String summary = '';
  bool done = false;
}

/// The reply while it is being written: a preview until the stored rows arrive.
class ReplyStream {
  ReplyStream(this.afterId);

  /// Newest stored row when the reply began.
  final int afterId;

  /// A new part starts after each tool call; each becomes a stored row of its own.
  final List<String> parts = [''];
  final List<RunningTool> tools = [];
  bool complete = false;
  String thinking = '', status = '';
  String get text => parts.where((p) => p.trim().isNotEmpty).join('\n\n');
}

enum Delivery { sending, sent, queued, steered, failed }

/// A message the user sent that is not among the stored rows yet.
class Outgoing {
  Outgoing(this.text, this.afterId, {this.files = const [], this.isVoice = false});
  String text;
  final int afterId;
  final List<String> files;
  final bool isVoice;
  Delivery state = Delivery.sending;
  String? submissionId, admissionId;
  final DateTime at = DateTime.now();

  /// Pictures and the recording, to show them before the stored row is here.
  List<Uint8List> pictures = const [];
  Uint8List? recording;
}

class Attachment {
  Attachment(this.name, this.bytes, {required this.isImage});
  final String name;
  final Uint8List? bytes;
  final bool isImage;
  int size = 0;
  String? handle, note;
  bool get ready => handle != null || note != null;
}

typedef ChatEvent = ({String type, Json payload});

class ChatController extends ChangeNotifier {
  ChatController(this.api, this.socket, this.profile, this.sessionId);

  final Api api;
  final LiveSocket socket;
  final String profile, sessionId;

  List<ChatRow> rows = [];
  bool loaded = false, hasMore = false, loadingMore = false;
  String? loadError;
  String title = '';
  bool canSend = true;

  /// /api/hermes/session
  Json meta = const {};
  List<Json> subagents = [];
  Timer? _subsSoon;

  /// Filled in by the app state.
  String Function(String source) platformLabel = (s) => s;
  bool Function() hermesUp = () => true;

  /// The added server this agent is on, if it is not on ours.
  String? Function() server = () => null;

  /// Write into a chat-app conversation that is not the active one any more.
  bool allowDetached = false;
  bool get detached => meta['chat_platform'] == true && meta['routed'] == false && !allowDetached;
  int get subagentsRunning => subagents.where((s) => s['status'] == 'running').length;

  bool attached = false, running = false;
  String? attachError;
  List<Prompt> prompts = [];
  List<Queued> pending = [];
  ReplyStream? reply;
  final List<Outgoing> outgoing = [];
  final List<Attachment> attachments = [];

  /// A spoken reply to a voice note that has just arrived, once.
  final ValueNotifier<VoiceClip?> spokenReply = ValueNotifier(null);

  final _events = StreamController<ChatEvent>.broadcast(sync: true);

  /// Live events of this conversation, for the Live call.
  Stream<ChatEvent> get events => _events.stream;

  StreamSubscription<Json>? _sub;
  Timer? _catchUp;
  bool _down = false, _missed = false;
  Future<void>? _loading;

  int get lastRowId => rows.isEmpty ? 0 : rows.last.id;
  List<Queued> get queued => pending.where((p) => p.status == 'queued').toList();

  /// Why nothing can be sent right now, or null.
  String? get blocked => !socket.connected.value
      ? 'Reconnecting to the server…'
      : !canSend
      ? readOnlyReason
      : detached
      ? (_ownApp
            ? 'This is no longer your active conversation.'
            : 'This conversation is no longer active in ${platformLabel(asText(meta['source']))}.')
      : !hermesUp()
      ? (server() == null
            ? 'The bridge to the Hermes gateway is reconnecting…'
            : '${server()} is not connected right now.')
      : attachError != null
      ? 'The gateway refused to attach: $attachError'
      : attached
      ? null
      : 'Attaching to the live conversation…';

  /// A conversation of the app's own platform: it is not named as if it were another app.
  bool get _ownApp => meta['chat_platform'] == true && platformLabel(asText(meta['source'])) == 'App';

  /// Why this can only be read.
  String get readOnlyReason {
    if (meta['ended_at'] != null) {
      final why = asText(meta['end_reason']).replaceAll('_', ' ');
      return 'This session ended${why.isEmpty ? '' : ' ($why)'}. It’s read-only.';
    }
    if (_ownApp) return 'This conversation is read-only here.';
    return '${platformLabel(asText(meta['source']))}${meta['chat_platform'] == true ? ' group' : ''} sessions are read-only here.';
  }

  /// Waiting for the first word of an answer.
  bool get awaitingReply =>
      (reply == null || reply!.complete) &&
      (running ||
          outgoing.any(
            (o) =>
                (o.state == Delivery.sent || o.state == Delivery.steered) &&
                DateTime.now().difference(o.at).inSeconds < 60,
          ));

  // ------------------------------------------------------------------------------------------ life

  void follow() {
    _sub = socket.messages.listen(_onMessage);
    socket.connected.addListener(_onConnection);
    _watch();
  }

  void _onConnection() {
    attached = false;
    if (socket.connected.value) {
      _watch();
      cameBack();
    }
    _changed();
  }

  /// After a lost connection or a pause in the background: what happened in the meantime.
  void cameBack() {
    if (!loaded || _down) return;
    unawaited(_fetchNew());
    loadSubagents(now: true);
  }

  // Without rows we ask for the newest ones over REST, so the socket only has to send what comes after.
  void _watch() =>
      socket.send({'op': 'watch', 'profile': profile, 'session_id': sessionId, 'after_id': loaded ? lastRowId : 0});

  void shutDown() {
    if (_down) return;
    _down = true;
    unawaited(_sub?.cancel());
    socket.connected.removeListener(_onConnection);
    _catchUp?.cancel();
    _subsSoon?.cancel();
    socket.send({'op': 'unwatch', 'profile': profile, 'session_id': sessionId});
    unawaited(_events.close());
  }

  void _changed() {
    if (!_down) notifyListeners();
  }

  /// Loads the history once; called when the conversation is opened.
  Future<void> ensureLoaded() => _loading ??= _load().whenComplete(() {
    if (!loaded) _loading = null;
  });

  Future<void> _load() async {
    loadError = null;
    try {
      final (page, info) = await (
        api.get('/api/hermes/messages', {'profile': profile, 'id': sessionId, 'limit': '150'}),
        api.get('/api/hermes/session', {'profile': profile, 'id': sessionId}),
      ).wait;
      meta = info;
      title = asText(info['title']);
      canSend = info['can_send'] != false && info['ended_at'] == null;
      hasMore = page['has_more'] == true;
      loaded = true;
      _merge(page['rows']);
      loadSubagents(now: true);
      if (_missed) unawaited(_fetchNew()); // rows that arrived while the page was on its way
    } on ParallelWaitError catch (e) {
      final (a, b) = e.errors as (AsyncError?, AsyncError?);
      loadError = '${(a ?? b)?.error ?? 'Could not load the conversation.'}';
    }
    _changed();
  }

  int _subsTurn = 0;

  /// How long to wait before asking about the helpers again. Shorter in tests.
  static Duration subagentPause = const Duration(seconds: 5);

  /// The helpers of this conversation; again every few seconds while one is working, also when the server did not answer.
  void loadSubagents({bool now = false}) {
    if (_down || meta['source'] == 'subagent' || (!now && (_subsSoon?.isActive ?? false))) return;
    _subsSoon?.cancel();
    _subsSoon = Timer(now ? Duration.zero : subagentPause, () async {
      final turn = ++_subsTurn;
      try {
        final j = await api.get('/api/hermes/subagents', {'profile': profile, 'id': sessionId});
        if (turn != _subsTurn) return; // a newer answer counts
        subagents = asMaps(j['subagents']);
      } on ApiException {
        if (turn == _subsTurn && subagentsRunning > 0) loadSubagents();
        return;
      }
      _changed();
      if (subagentsRunning > 0) loadSubagents();
    });
  }

  Future<void> reload() async {
    _loading = null;
    loaded = false;
    rows = [];
    reply = null;
    _changed();
    await ensureLoaded();
  }

  void rename(String t) {
    title = t;
    meta = {...meta, 'title': t};
    _changed();
  }

  Future<void> loadOlder() async {
    if (loadingMore || !hasMore || rows.isEmpty) return;
    loadingMore = true;
    _changed();
    try {
      final j = await api.get('/api/hermes/messages', {
        'profile': profile,
        'id': sessionId,
        'limit': '150',
        'before_id': '${rows.first.id}',
      });
      hasMore = j['has_more'] == true;
      _merge(j['rows']);
    } on ApiException {
      // The button stays, so it can be tried again.
    }
    loadingMore = false;
    _changed();
  }

  /// For a conversation the server does not follow, like a running helper.
  Future<void> catchUp() async {
    if (!loaded) return ensureLoaded();
    await _fetchNew();
    // Is it still at work?
    try {
      final info = await api.get('/api/hermes/session', {'profile': profile, 'id': sessionId});
      meta = info;
      canSend = info['can_send'] != false && info['ended_at'] == null;
      _changed();
    } on ApiException {
      // The next round.
    }
  }

  Future<void> _fetchNew() async {
    try {
      final j = await api.get('/api/hermes/messages', {
        'profile': profile,
        'id': sessionId,
        'limit': '500',
        'after_id': '$lastRowId',
      });
      _merge(j['rows']);
      _changed();
    } on ApiException {
      // The socket sends them too.
    }
  }

  // ------------------------------------------------------------------------------------------ incoming

  void _merge(Object? list) {
    final fresh = asMaps(list).map(ChatRow.from).where((r) => r.id > 0).toList();
    if (fresh.isEmpty) return;
    final byId = {for (final r in rows) r.id: r, for (final r in fresh) r.id: r};
    rows = byId.values.toList()..sort((a, b) => a.id.compareTo(b.id));
    for (final r in fresh) {
      if (r.kind == 'user') _settle(r);
      if (r.kind == 'assistant') _absorb(r);
    }
  }

  /// A stored user row replaces the bubble it came from.
  void _settle(ChatRow r) {
    final i = outgoing.indexWhere(
      (o) => o.submissionId != null && r.submissionId != null
          ? o.submissionId == r.submissionId
          : r.id > o.afterId && o.text.isNotEmpty && _flat(r.text) == _flat(o.text),
    );
    if (i >= 0) outgoing.removeAt(i);
  }

  /// A stored assistant row replaces the streamed part it came from.
  void _absorb(ChatRow r) {
    final s = reply;
    if (s == null || r.id <= s.afterId) return;
    final t = _flat(r.text);
    if (t.isNotEmpty) {
      final i = s.parts.indexWhere(
        (p) => p.trim().isNotEmpty && (_flat(p) == t || (s.complete && t.contains(_flat(p)))),
      );
      if (i >= 0) s.parts[i] = '';
    }
    final stored = {for (final c in r.toolCalls) c.id};
    s.tools.removeWhere((x) => stored.contains(x.id));
    if (s.complete && s.text.isEmpty) reply = null;
  }

  void _state(Json s) {
    if (s.containsKey('running')) running = s['running'] == true;
    if (s.containsKey('pending')) pending = asMaps(s['pending']).map(Queued.from).toList();
    if (s.containsKey('prompts'))
      prompts = asMaps(s['prompts']).map(Prompt.from).where((p) => p.id.isNotEmpty).toList();
  }

  void _onMessage(Json m) {
    if (_down || m['profile'] != profile || (m['session_id'] != sessionId && m['requested_id'] != sessionId)) return;
    switch (m['type']) {
      case 'watch':
        attached = m['attached'] == true;
        final e = m['error'];
        attachError = attached || e == null ? null : (e is Map ? asText(e['message']) : '$e');
        _state(m);
      case 'rows':
        if (loaded) {
          _merge(m['rows']);
        } else {
          _missed = true;
        }
      case 'voice':
        final v = VoiceClip.from(asMap(m['voice']));
        for (final r in rows) {
          if (r.id == m['row_id']) r.voice = v;
        }
        spokenReply.value = v;
      case 'event':
        _state(asMap(m['state']));
        final ev = asMap(m['event']);
        _onEvent(asText(ev['type']), asMap(ev['payload']));
      default:
        return;
    }
    _changed();
  }

  ReplyStream _open() {
    final s = reply;
    return s != null && !s.complete ? s : reply = ReplyStream(lastRowId);
  }

  void _onEvent(String type, Json p) {
    final text = p['text'] is String ? p['text'] as String : '';
    switch (type) {
      case 'message.start':
        final s = _open();
        if (s.parts.last.isNotEmpty) s.parts.add('');
      case 'message.delta':
        final s = _open();
        s.parts.last += text;
      case 'message.interim':
        final s = _open();
        if (text.isNotEmpty) s.parts.last = text;
        s.parts.add('');
      case 'tool.start':
        final s = _open();
        if (s.parts.last.isNotEmpty) s.parts.add('');
        final args = p['args'] ?? p['context'];
        s.tools.add(
          RunningTool(
            asText(p['tool_id']),
            asText(p['name']).isEmpty ? 'tool' : asText(p['name']),
            args is Map ? jsonEncode(args) : asText(args),
          ),
        );
      case 'thinking.delta' || 'reasoning.delta':
        _open().thinking += text;
      case 'tool.complete' || 'tool.progress':
        for (final t in _open().tools) {
          if (t.id != asText(p['tool_id'])) continue;
          if (type == 'tool.complete') t.done = true;
          if (asText(p['summary']).isNotEmpty) t.summary = asText(p['summary']);
        }
      case 'message.complete':
        final s = _open();
        if (text.length > s.parts.last.length) s.parts.last = text;
        s.complete = true;
        s.status = asText(p['status']);
        // The rows may have arrived before this event.
        for (final r in rows) {
          if (r.kind == 'assistant') _absorb(r);
        }
        _catchUp?.cancel();
        _catchUp = Timer(const Duration(milliseconds: 700), () async {
          if (loaded) await _fetchNew();
          // Whatever is still a preview by now has a stored twin that reads differently.
          _catchUp = Timer(const Duration(seconds: 6), () {
            if (loaded && identical(reply, s)) reply = null;
            _changed();
          });
        });
    }
    if (type.startsWith('subagent.')) loadSubagents(now: type == 'subagent.complete');
    if (!_events.isClosed) _events.add((type: type, payload: p));
  }

  // ------------------------------------------------------------------------------------------ outgoing

  Json _op(String op, [Json more = const {}]) => {'op': op, 'profile': profile, 'session_id': sessionId, ...more};

  void _receipt(Outgoing o, Json ack) {
    final r = asMap(ack['receipt']);
    o.submissionId = r['submission_id'] as String?;
    o.admissionId = r['admission_id'] as String?;
    o.state = asMap(ack['steer'])['mode'] == 'steered'
        ? Delivery.steered
        : r['status'] == 'queued' && running
        ? Delivery.queued
        : Delivery.sent;
    // The stored row can be here before the ack.
    for (final row in rows) {
      if (row.kind == 'user' && row.id > o.afterId && outgoing.contains(o)) _settle(row);
    }
  }

  Future<Json> _deliver(Outgoing o, Future<Json> Function() call) async {
    outgoing.add(o);
    _changed();
    try {
      final ack = await call();
      _receipt(o, ack);
      _changed();
      return ack;
    } catch (_) {
      outgoing.remove(o);
      _changed();
      rethrow;
    }
  }

  /// Sends the text with the attachments that are ready. [now] puts it into the running work instead of the queue.
  /// On failure the attachments are kept and the caller keeps the text.
  /// Returns what is worth telling: that it went into the running work, or why not.
  Future<String?> send(String text, {bool now = false}) async {
    final files = attachments.where((a) => a.ready).toList();
    final typed = text.trim();
    if (typed.isEmpty && files.isEmpty) return null;
    final why = blocked;
    if (why != null) throw ApiException(why);
    final notes = files.map((a) => a.note).nonNulls.join('\n');
    final body = [if (typed.isNotEmpty) typed, if (notes.isNotEmpty) notes].join('\n\n');
    attachments.removeWhere(files.contains);
    final steering = now && running;
    try {
      final ack = await _deliver(
        Outgoing(
            typed,
            lastRowId,
            files: [
              for (final f in files)
                if (!f.isImage) f.name,
            ],
          )
          ..pictures = [
            for (final f in files)
              if (f.isImage) f.bytes!,
          ],
        () => socket.request(
          _op(steering ? 'steer' : 'send', {
            'text': body.isEmpty ? '(image)' : body,
            'attachments': files.map((a) => a.handle).nonNulls.toList(),
          }),
        ),
      );
      final steer = asMap(ack['steer']);
      if (!steering) return null;
      final said = asText(steer['message']);
      return switch (steer['mode']) {
        'steered' => 'Sent into the current work',
        'queued' =>
          said.isNotEmpty
              ? said
              : steer['why'] == 'attachments'
              ? 'Images cannot be steered in, so it was queued.'
              : 'Could not steer it in, so it was queued.',
        _ => steer['why'] == 'idle' ? 'The agent had just finished, so this was sent normally.' : null,
      };
    } catch (_) {
      attachments.addAll(files);
      _changed();
      rethrow;
    }
  }

  /// Words said in a Live call. The server refuses them while a card waits for a tap.
  Future<void> sendLive(String text, {required bool interrupted}) async {
    final why = blocked;
    if (why != null) throw ApiException(why);
    await _deliver(
      Outgoing(text, lastRowId),
      () => socket.request(_op('live_send', {'text': text, 'interrupted': interrupted})),
    );
  }

  Future<void> sendVoice(Uint8List wav, double seconds) async {
    final why = blocked;
    if (why != null) throw ApiException(why);
    await _deliver(Outgoing('', lastRowId, isVoice: true)..recording = wav, () async {
      final j = await api.post('/api/chat/voice', {
        'profile': profile,
        'session_id': sessionId,
        'mime': 'audio/wav',
        'duration': (seconds * 10).round() / 10,
        'data_b64': base64Encode(wav),
      }, timeout: const Duration(minutes: 4));
      if (j['ok'] != true) {
        throw ApiException(j['empty'] == true ? 'No speech was heard, so nothing was sent.' : asText(j['error']));
      }
      return j;
    });
  }

  Future<void> attach(String name, Uint8List bytes) async {
    final ext = name.contains('.') ? name.split('.').last.toLowerCase() : '';
    final isImage = imageTypes.contains(ext);
    if (!isImage && !documentTypes.contains(ext)) throw ApiException('Files of this type cannot be attached.');
    final limit = isImage ? 10 : 25;
    if (bytes.length > limit * 1024 * 1024) throw ApiException('This file is too large ($limit MB at most).');
    if (bytes.isEmpty) throw ApiException('This file is empty.');
    final a = Attachment(name, isImage ? bytes : null, isImage: isImage)..size = bytes.length;
    attachments.add(a);
    _changed();
    try {
      final j = await api.post(isImage ? '/api/chat/attach' : '/api/chat/document', {
        'profile': profile,
        'session_id': sessionId,
        'filename': name,
        'data_b64': base64Encode(bytes),
      }, timeout: const Duration(minutes: 3));
      if (isImage) {
        a.handle = j['handle'] as String?;
      } else {
        a.note = (j['note'] ?? j['line']) as String?;
      }
      if (!a.ready) throw ApiException('The server did not accept the file.');
    } catch (_) {
      attachments.remove(a);
      rethrow;
    } finally {
      _changed();
    }
  }

  void removeAttachment(Attachment a) {
    attachments.remove(a);
    _changed();
  }

  Future<void> respond(Prompt p, String answer) =>
      socket.request(_op('respond', {'kind': p.kind, 'prompt_id': p.id, 'answer': answer}));

  Future<void> interrupt() => socket.request(_op('interrupt'));

  Future<void> cancelQueued(Queued q) async {
    await socket.request(_op('cancel', {'admission_id': q.admissionId}));
    outgoing.removeWhere((o) => o.admissionId == q.admissionId);
    _changed();
  }

  /// Null when it went into the running work, else what happened instead.
  Future<String?> sendQueuedNow(Queued q) async {
    final after = lastRowId;
    final ack = await socket.request(_op('steer_queued', {'admission_id': q.admissionId}));
    final steer = asMap(ack['steer']), steered = steer['mode'] == null || steer['mode'] == 'steered';
    final mine = outgoing
        .where((o) => o.admissionId == q.admissionId || (o.submissionId != null && o.submissionId == q.inputId))
        .toList();
    if (steered) {
      // The stored row of steered words carries other ids; its text settles the bubble, so it has to be newer.
      outgoing
        ..removeWhere(mine.contains)
        ..add(Outgoing(q.text, after)..state = Delivery.steered);
    } else {
      for (final o in mine) {
        _receipt(o, ack);
      }
    }
    _changed();
    if (steered) return null;
    if (steer['mode'] == 'sent') return 'The agent had just finished, so this was sent normally.';
    final said = asText(steer['message']);
    return said.isEmpty ? 'Could not steer it in, so it stays queued.' : said;
  }
}
