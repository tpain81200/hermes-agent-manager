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
  RunningTool(this.id, this.name);
  final String id, name;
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
}

class Attachment {
  Attachment(this.name, this.bytes, {required this.isImage});
  final String name;
  final Uint8List? bytes;
  final bool isImage;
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
          ? 'This conversation has ended. It can only be read.'
          : attachError ?? (attached ? null : 'Connecting to the agent…');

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
      if (loaded) unawaited(_fetchNew());
    }
    _changed();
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
      final (page, meta) = await (
        api.get('/api/hermes/messages', {'profile': profile, 'id': sessionId, 'limit': '150'}),
        api.get('/api/hermes/session', {'profile': profile, 'id': sessionId}),
      ).wait;
      title = asText(meta['title']);
      canSend = meta['can_send'] != false && meta['ended_at'] == null;
      hasMore = page['has_more'] == true;
      loaded = true;
      _merge(page['rows']);
      if (_missed) unawaited(_fetchNew()); // rows that arrived while the page was on its way
    } on ParallelWaitError catch (e) {
      final (a, b) = e.errors as (AsyncError?, AsyncError?);
      loadError = '${(a ?? b)?.error ?? 'Could not load the conversation.'}';
    }
    _changed();
  }

  Future<void> loadOlder() async {
    if (loadingMore || !hasMore || rows.isEmpty) return;
    loadingMore = true;
    _changed();
    try {
      final j = await api.get('/api/hermes/messages',
          {'profile': profile, 'id': sessionId, 'limit': '150', 'before_id': '${rows.first.id}'});
      hasMore = j['has_more'] == true;
      _merge(j['rows']);
    } on ApiException {
      // The button stays, so it can be tried again.
    }
    loadingMore = false;
    _changed();
  }

  Future<void> _fetchNew() async {
    try {
      final j = await api.get('/api/hermes/messages',
          {'profile': profile, 'id': sessionId, 'limit': '500', 'after_id': '$lastRowId'});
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
    final i = outgoing.indexWhere((o) => o.submissionId != null && r.submissionId != null
        ? o.submissionId == r.submissionId
        : r.id > o.afterId && o.text.isNotEmpty && _flat(r.text) == _flat(o.text));
    if (i >= 0) outgoing.removeAt(i);
  }

  /// A stored assistant row replaces the streamed part it came from.
  void _absorb(ChatRow r) {
    final s = reply;
    if (s == null || r.id <= s.afterId) return;
    final t = _flat(r.text);
    if (t.isNotEmpty) {
      final i = s.parts.indexWhere((p) => p.trim().isNotEmpty && (_flat(p) == t || (s.complete && t.contains(_flat(p)))));
      if (i >= 0) s.parts[i] = '';
    }
    final stored = {for (final c in r.toolCalls) c.id};
    s.tools.removeWhere((x) => stored.contains(x.id));
    if (s.complete && s.text.isEmpty) reply = null;
  }

  void _state(Json s) {
    if (s.containsKey('running')) running = s['running'] == true;
    if (s.containsKey('pending')) pending = asMaps(s['pending']).map(Queued.from).toList();
    if (s.containsKey('prompts')) prompts = asMaps(s['prompts']).map(Prompt.from).where((p) => p.id.isNotEmpty).toList();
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
        s.tools.add(RunningTool(asText(p['tool_id']), asText(p['name']).isEmpty ? 'tool' : asText(p['name'])));
      case 'tool.complete':
        for (final t in _open().tools) {
          if (t.id == asText(p['tool_id'])) t.done = true;
        }
      case 'message.complete':
        final s = _open();
        if (text.length > s.parts.last.length) s.parts.last = text;
        s.complete = true;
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
  Future<void> send(String text, {bool now = false}) async {
    final files = attachments.where((a) => a.ready).toList();
    final typed = text.trim();
    if (typed.isEmpty && files.isEmpty) return;
    final why = blocked;
    if (why != null) throw ApiException(why);
    final notes = files.map((a) => a.note).nonNulls.join('\n');
    final body = [if (typed.isNotEmpty) typed, if (notes.isNotEmpty) notes].join('\n\n');
    attachments.removeWhere(files.contains);
    try {
      await _deliver(
          Outgoing(typed, lastRowId, files: [for (final f in files) f.name]),
          () => socket.request(_op(now && running ? 'steer' : 'send', {
                'text': body.isEmpty ? '(image)' : body,
                'attachments': files.map((a) => a.handle).nonNulls.toList(),
              })));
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
    await _deliver(Outgoing(text, lastRowId),
        () => socket.request(_op('live_send', {'text': text, 'interrupted': interrupted})));
  }

  Future<void> sendVoice(Uint8List wav, double seconds) async {
    final why = blocked;
    if (why != null) throw ApiException(why);
    await _deliver(Outgoing('', lastRowId, isVoice: true), () async {
      final j = await api.post(
          '/api/chat/voice',
          {
            'profile': profile, 'session_id': sessionId, 'mime': 'audio/wav',
            'duration': (seconds * 10).round() / 10, 'data_b64': base64Encode(wav),
          },
          timeout: const Duration(minutes: 4));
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
    final a = Attachment(name, isImage ? bytes : null, isImage: isImage);
    attachments.add(a);
    _changed();
    try {
      final j = await api.post(
          isImage ? '/api/chat/attach' : '/api/chat/document',
          {'profile': profile, 'session_id': sessionId, 'filename': name, 'data_b64': base64Encode(bytes)},
          timeout: const Duration(minutes: 3));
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

  Future<void> sendQueuedNow(Queued q) async {
    await socket.request(_op('steer_queued', {'admission_id': q.admissionId}));
    for (final o in outgoing.where((o) => o.admissionId == q.admissionId)) {
      // The stored row of steered words carries other ids; its text settles the bubble.
      o
        ..state = Delivery.steered
        ..submissionId = null
        ..admissionId = null;
    }
    _changed();
  }
}
