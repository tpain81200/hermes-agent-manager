/// One conversation, exactly like the web app's: head, thread, cards, composer.
library;

import 'dart:async';
import 'dart:typed_data';

import 'package:file_selector/file_selector.dart';
import 'package:material_ui/material_ui.dart';

import '../core/app_state.dart';
import '../core/chat_controller.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import '../core/native.dart';
import 'cards.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'live_call_page.dart';
import 'md.dart';
import 'parts.dart';
import 'player.dart';
import 'scope.dart';
import 'thread.dart';

const _voiceMarker = '[Voice note sent from the web app]';

String unquoteTranscript(String text) {
  final t = text.replaceAll(_voiceMarker, '').trim();
  return (RegExp(r'^"([\s\S]*)"$').firstMatch(t)?[1] ?? t).trim();
}

class _Turn {
  _Turn(this.kind, this.at, {this.row});
  final String kind;
  final ChatRow? row;
  DateTime? at, end;
  final parts = <ChatRow>[], results = <ChatRow>[];
  int get id => row?.id ?? (parts.isNotEmpty ? parts : results).first.id;
}

List<_Turn> _turns(List<ChatRow> rows) {
  final all = <_Turn>[];
  _Turn? cur;
  for (final r in rows) {
    if (r.kind == 'user' || r.kind == 'notice' || r.kind == 'system') {
      cur = null;
      if (r.kind != 'system') all.add(_Turn(r.kind, r.at, row: r));
      continue;
    }
    if (cur == null) all.add(cur = _Turn('assistant', r.at));
    if (r.kind == 'assistant') cur.parts.add(r);
    if (r.kind == 'tool_result') cur.results.add(r);
    cur.end = r.at ?? cur.end;
  }
  return all.where((t) => t.row != null || t.parts.isNotEmpty || t.results.isNotEmpty).toList();
}

/// "Run of", "Parent:": a short text with one link.
class LinkText extends StatelessWidget {
  const LinkText(this.before, this.link, this.address, {super.key, this.after = '', this.wrap = false});
  final String before, link, after, address;
  final bool wrap;

  @override
  Widget build(BuildContext context) => Tap(
    onTap: () => context.go(address),
    builder: (context, hover) => Text.rich(
      TextSpan(
        text: before,
        children: [
          TextSpan(
            text: link,
            style: TextStyle(
              color: context.pal.accent2,
              fontWeight: FontWeight.w600,
              decoration: hover ? TextDecoration.underline : null,
            ),
          ),
          TextSpan(text: after),
        ],
      ),
      maxLines: wrap ? null : 1,
      overflow: wrap ? null : TextOverflow.ellipsis,
    ),
  );
}

class ChatPane extends StatefulWidget {
  const ChatPane({
    super.key,
    required this.profile,
    required this.sid,
    this.main = false,
    this.back = 'chats',
    this.onChanged,
  });
  final String profile, sid, back;

  /// Opened as the agent's main conversation.
  final bool main;

  /// After a rename or a delete.
  final VoidCallback? onChanged;

  @override
  State<ChatPane> createState() => _ChatPaneState();
}

class _ChatPaneState extends State<ChatPane> with Every {
  late final AppState _app = context.state;
  late final ChatController chat = _app.acquire(widget.profile, widget.sid);
  late final Player _player = PlayerScope.read(context);
  final _thread = GlobalKey<ThreadScrollState>();
  VoiceClip? _spoken;

  @override
  void initState() {
    super.initState();
    _spoken = chat.spokenReply.value;
    chat.spokenReply.addListener(_onVoice);
    chat.addListener(_onRead);
    _app.addListener(_onRead);
    unawaited(chat.ensureLoaded());
    every(const Duration(seconds: 4), () {
      if (chat.meta['source'] == 'subagent' && chat.meta['ended_at'] == null) unawaited(chat.catchUp());
    });
  }

  @override
  void dispose() {
    chat.spokenReply.removeListener(_onVoice);
    chat.removeListener(_onRead);
    _app.removeListener(_onRead);
    // A reply that was read to its end, but whose stored row is not here yet.
    if (_app.looking && (chat.reply?.complete ?? false)) _app.markRead(widget.profile, widget.sid, _app.serverNow);
    _app.release(chat);
    super.dispose();
  }

  /// What is on the screen is read, here and on every other device.
  void _onRead() {
    if (!_app.looking || !chat.loaded || chat.rows.isEmpty) return;
    final at = chat.rows.last.ts;
    _app.markRead(widget.profile, widget.sid, at > 0 ? at : chat.rows.fold(0, (m, r) => r.ts > m ? r.ts : m));
  }

  void _onVoice() {
    final v = chat.spokenReply.value;
    if (v == null || identical(v, _spoken) || !mounted) return;
    _spoken = v;
    if (liveCallOpen || !_app.prefs.autoplay) return;
    unawaited(
      _player.enqueue(
        'voice:${v.id}',
        '${_app.labelOf(widget.profile)} · voice reply',
        () => _app.api.bytes('/api/voice/file/${v.id}'),
      ),
    );
  }

  String get label => _app.labelOf(widget.profile);
  Json get m => chat.meta;
  bool get _isChat => m['chat_platform'] == true;
  String get _plat => _app.platformLabel(asText(m['source']));

  /// The app's own conversations are not "a chat app" to the person using it.
  bool get _ownApp => _isChat && _plat == 'App';

  @override
  Widget build(BuildContext context) {
    final app = context.app;
    return ChatDrop(
      child: ListenableBuilder(
        listenable: chat,
        builder: (context, _) {
          if (chat.loadError != null && !chat.loaded) {
            return Column(
              children: [
                PaneHead(
                  title: 'Session unavailable',
                  onBack: () => context.go(widget.back),
                  avatar: AgentAvatar(widget.profile),
                ),
                Expanded(
                  child: Align(
                    alignment: Alignment.topCenter,
                    child: Empty('alert', 'Couldn’t open this session', chat.loadError, top: true),
                  ),
                ),
              ],
            );
          }
          return Column(
            children: [
              _head(app),
              Expanded(
                child: !chat.loaded
                    ? const Padding(padding: EdgeInsets.all(22), child: SkeletonList(n: 3))
                    : ThreadScroll(key: _thread, blocks: _blocks(app), growsAbove: chat.loadingMore),
              ),
              if (chat.loaded) _foot(app),
            ],
          );
        },
      ),
    );
  }

  // ------------------------------------------------------------------------------------------ head

  Widget _head(AppState app) {
    final wide = !context.phone, running = chat.running, sid = widget.sid, p = context.pal;
    final goal = m['source'] == 'subagent'
        ? asText(asMap(m['subagent'])['goal'])
              .split('\n')
              .first
              .replaceFirst(RegExp(r'^(Read-only job:|CONTEXT:|NAME:)\s*', caseSensitive: false), '')
        : '';
    final title = !chat.loaded
        ? (widget.main ? label : 'Loading…')
        : _isChat && m['main'] == true
        ? label
        : goal.isNotEmpty
        ? 'Sub-agent · ${clip(goal, 90)}'
        : chat.title.isNotEmpty
        ? chat.title
        : '$label · $_plat session';
    final job = asMap(m['cron_job']), parent = asMap(m['parent']);
    final n = chat.subagents.length, busy = chat.subagentsRunning;
    final sub = !chat.loaded
        ? null
        : MetaLine(size: 12, gap: 8, wrap: wide, [
            if (_isChat)
              Tag(_plat, tone: 'chatapp', icon: 'bubble')
            else
              Tag(_plat, tone: m['source'] == 'cron' ? 'cron' : null),
            if (_ownApp && m['main'] != true)
              Ell(
                m['routed'] == true ? 'Another open conversation' : 'Earlier conversation (no longer the active one)',
              ),
            if (_isChat && !_ownApp)
              Ell(
                m['main'] == true
                    ? 'Same live conversation as your $_plat chat'
                    : m['chat_type'] != 'dm'
                    ? '$_plat group (read-only here)'
                    : m['routed'] == true
                    ? 'Another open $_plat chat'
                    : 'Earlier $_plat conversation (no longer the active chat)',
              ),
            if (job.isNotEmpty)
              Flexible(
                child: LinkText(
                  'Run of ',
                  asText(job['name']),
                  'cron/job/${enc(asText(job['profile']))}/${enc(asText(job['id']))}',
                ),
              ),
            if (m['source'] == 'subagent' && parent.isNotEmpty)
              if (parent['exists'] == true)
                Flexible(
                  child: LinkText(
                    'Parent: ',
                    asText(parent['title']).isEmpty ? asText(parent['id']) : asText(parent['title']),
                    'chats/${enc(widget.profile)}/${enc(asText(parent['id']))}',
                  ),
                )
              else
                Ell('Parent: ${parent['id']} (deleted)'),
            if (wide && _isChat && m['main'] == true && chat.title.isNotEmpty)
              Ell('· ${chat.title}', style: TextStyle(color: p.faint)),
            if (wide) ...[
              Dot(
                running
                    ? 'accent pulse'
                    : m['ended_at'] != null
                    ? 'grey'
                    : 'green',
              ),
              Text(
                running
                    ? 'working'
                    : m['ended_at'] != null
                    ? 'ended'
                    : 'idle',
              ),
            ],
          ]);
    return PaneHead(
      title: title,
      avatar: AgentAvatar(widget.profile),
      onBack: () => context.go(widget.back),
      sub: sub,
      actions: [
        if (chat.loaded) ...[
          if (wide && MediaQuery.sizeOf(context).width > 1000) ...[
            Tag(sid.length > 26 ? '${sid.substring(0, 24)}…' : sid, fixed: true, tip: 'Hermes session id'),
            CopyBtn(() => sid, label: 'Copy session id'),
          ],
          if (m['source'] != 'subagent')
            Btn(
              wide ? 'Sub-agents' : null,
              icon: 'layers',
              kind: Kind.ghost,
              sm: true,
              tip: 'Sub-agents of this conversation',
              onTap: _openSubagents,
              trailing: n == 0 ? null : Tag(busy > 0 ? '$busy running' : '$n', tone: busy > 0 ? 'running' : null),
            ),
          if (app.canWrite) ...[IconBtn('edit', 'Rename', onTap: _rename), IconBtn('trash', 'Delete', onTap: _delete)],
          IconBtn('refresh', 'Reload', onTap: () => unawaited(chat.reload())),
          IconBtn('info', 'Session details', onTap: _info),
        ],
      ],
    );
  }

  Future<Json?> _admin(String what) async {
    Json? info;
    await attempt(
      () async => info = await _app.api.get('/api/hermes/session/admin', {'profile': widget.profile, 'id': widget.sid}),
    );
    final i = info;
    if (i == null || !mounted) return null;
    if (i['allowed'] == true) return i;
    await confirm(context, title: 'Can’t $what this session', text: asText(i['reason']), yes: 'OK', icon: 'alert');
    return null;
  }

  Future<void> _rename() async {
    final info = await _admin('rename');
    if (info == null || !mounted) return;
    final old = asText(info['title']);
    final v = await ask(
      context,
      title: 'Rename session',
      yes: 'Review',
      fields: [(name: 'title', label: 'Title', hint: '', help: '', value: old)],
    );
    final t = v?['title']?.trim() ?? '';
    if (t.isEmpty || t == old || !mounted) return;
    if (!await confirm(
      context,
      title: 'Rename this session?',
      text: '“${old.isEmpty ? widget.sid : old}” → “$t”. Hermes saves the new title.',
      yes: 'Rename',
      icon: 'edit',
    )) {
      return;
    }
    if (await attempt(
      () => _app.api.post('/api/hermes/session/rename', {
        'profile': widget.profile,
        'id': widget.sid,
        'title': t,
        'confirm': true,
      }),
    )) {
      toast('Renamed', 'ok');
      chat.rename(t);
      unawaited(_app.loadSessions());
      widget.onChanged?.call();
    }
  }

  Future<void> _delete() async {
    final info = await _admin('delete');
    if (info == null || !mounted) return;
    final title = asText(info['title']), kids = asInt(info['children']) ?? 0;
    var export = false;
    final typed = await confirmTyped(
      context,
      title: 'Delete this session?',
      yes: 'Delete',
      danger: true,
      icon: 'trash',
      require: ['DELETE', if (title.isNotEmpty) title],
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          KV([
            ('Session', title.isEmpty ? info['id'] : title),
            ('Messages', number(info['message_count'] ?? 0)),
            ('Platform', info['source']),
          ]),
          if (kids > 0)
            Notice(
              'warn',
              'alert',
              'Hermes also deletes this session’s $kids sub-agent conversation${kids > 1 ? 's' : ''}.',
              margin: const EdgeInsets.only(top: 12),
            ),
          const SizedBox(height: 12),
          const Text('Hermes permanently deletes the session and all its messages. This can’t be undone.'),
          const SizedBox(height: 12),
          StatefulBuilder(
            builder: (context, set) => CheckRow(
              'Export first (JSONL saved in data/exports on the server)',
              export,
              (v) => set(() => export = v),
            ),
          ),
        ],
      ),
    );
    if (typed == null || !mounted) return;
    await attempt(() async {
      final r = await _app.api.post('/api/hermes/session/delete', {
        'profile': widget.profile, 'id': widget.sid, 'confirm': true, 'confirm_text': typed, 'export_first': export, //
      });
      final n = asInt(r['children']) ?? 0, file = asMap(r['exported'])['file'];
      toast(
        'Deleted${n > 0 ? ' (with ${r['children_removed']}/$n sub-agents)' : ''}${file == null ? '' : ' · exported to $file'}',
        'ok',
      );
      unawaited(_app.loadSessions());
      widget.onChanged?.call();
      if (mounted) context.go(widget.back);
    });
  }

  Future<void> _info() async {
    final line = asMaps(m['lineage']);
    String type() => asText(m['chat_type']);
    await showBox<void>(
      context,
      (box) => DialogFrame(
        title: 'Session details',
        icon: 'info',
        buttons: [Btn('Close', kind: Kind.primary, onTap: () => Navigator.pop(box))],
        body: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            KV([
              ('Profile', '$label (${widget.profile})'),
              ('Session id', widget.sid),
              ('Platform', '${m['source']}${type().isEmpty ? '' : ' · ${type()}'}'),
              (
                'Gateway route',
                !_isChat
                    ? 'local / n.a.'
                    : m['routed'] == true
                    ? (_ownApp ? 'active conversation' : 'active $_plat conversation')
                    : 'not routed (active: ${m['routed_session_id'] ?? 'none'})',
              ),
              ('Attached', chat.attached ? 'yes' : 'no'),
              ('Model', m['model']),
              ('Messages', number(m['message_count'])),
              ('Tool calls', number(m['tool_call_count'])),
              ('Started', fullStamp(m['started_at'])),
              ('Last activity', fullStamp(m['last_activity_at'])),
              if (m['ended_at'] != null) ('Ended', '${fullStamp(m['ended_at'])} (${m['end_reason'] ?? 'ended'})'),
              ('Tokens in / out', '${number(m['input_tokens'])} / ${number(m['output_tokens'])}'),
            ]),
            if (line.isNotEmpty) const SectionTitle('Earlier parts of this conversation'),
            for (final x in line)
              NavItem(
                '${asText(x['title']).isEmpty ? x['id'] : x['title']} · ${x['message_count']} msgs',
                icon: 'restore',
                onTap: () {
                  Navigator.pop(box);
                  context.go('chats/${enc(widget.profile)}/${enc(asText(x['id']))}');
                },
              ),
          ],
        ),
      ),
    );
  }

  void _openSubagents() {
    chat.loadSubagents(now: true);
    var hidden = false;
    unawaited(
      showDrawer(
        context,
        title: 'Sub-agents',
        icon: 'layers',
        body: (context) => StatefulBuilder(
          builder: (context, set) => ListenableBuilder(
            listenable: chat,
            builder: (context, _) {
              final app = context.app, all = chat.subagents;
              bool isHidden(Json x) =>
                  x['session_id'] != null && app.marked('hidden', 'hermes:${widget.profile}:${x['session_id']}');
              final n = all.where(isHidden).length;
              if (all.isEmpty) {
                return const Empty(
                  'layers',
                  'No sub-agents',
                  'When the agent delegates work (delegate_task), the helpers show up here with their goal, status and result.',
                );
              }
              return ListView(
                padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                children: [
                  for (final x in all)
                    if (hidden || !isHidden(x))
                      SubagentCard(
                        key: ValueKey(x['session_id'] ?? x['subagent_id']),
                        profile: widget.profile,
                        parent: widget.sid,
                        info: x,
                        onChange: () => chat.loadSubagents(now: true),
                        onOpen: () => Navigator.pop(context),
                      ),
                  if (n > 0)
                    Btn(
                      hidden ? 'Hide hidden' : 'Show $n hidden',
                      kind: Kind.ghost,
                      sm: true,
                      onTap: () => set(() => hidden = !hidden),
                    ),
                ],
              );
            },
          ),
        ),
      ),
    );
  }

  // ------------------------------------------------------------------------------------------ thread

  List<Block> _blocks(AppState app) {
    final out = <Block>[], rows = chat.rows, line = asMaps(m['lineage']);
    void add(String key, Object sig, WidgetBuilder b) => out.add((key: key, sig: sig, build: b));

    if (chat.hasMore) {
      add(
        'more',
        chat.loadingMore,
        (_) => Center(
          child: Padding(
            padding: const EdgeInsets.only(top: 6, bottom: 14),
            child: Btn(
              'Load earlier messages',
              icon: 'chevDown',
              sm: true,
              onTap: chat.loadingMore ? null : chat.loadOlder,
            ),
          ),
        ),
      );
    } else if (line.isNotEmpty) {
      final x = line.first;
      add(
        'lineage',
        '${x['id']}',
        (context) => Padding(
          padding: const EdgeInsets.only(top: 4, bottom: 12),
          child: Column(
            children: [
              Faint(
                x['end_reason'] == 'compression'
                    ? 'Earlier messages were compressed into the previous part'
                    : 'This conversation was reset; the previous one is still available',
              ),
              const SizedBox(height: 6),
              Btn(
                'Open previous conversation',
                icon: 'restore',
                sm: true,
                onTap: () => context.go('chats/${enc(widget.profile)}/${enc(asText(x['id']))}'),
              ),
            ],
          ),
        ),
      );
    }
    if (m['source'] == 'subagent') {
      final s = asMap(m['subagent']);
      add(
        'sa',
        '${s['status']}|${s['summary']}|${s['error']}|${s['goal']}',
        (_) => SubagentCard(
          profile: widget.profile,
          parent: m['parent_session_id'] as String?,
          info: {...s, 'session_id': widget.sid},
          inline: true,
          onChange: chat.reload,
        ),
      );
    }
    if (m['archived'] == 1 || m['archived'] == true) {
      add(
        'archived',
        widget.sid,
        (_) => Notice(
          'warn',
          'archive',
          'This chat is archived.',
          margin: const EdgeInsets.only(bottom: 12),
          action: Btn(
            'Unarchive',
            sm: true,
            onTap: () => unawaited(
              attempt(() async {
                await _app.unarchive(widget.profile, widget.sid);
                await chat.reload();
              }),
            ),
          ),
        ),
      );
    }
    final now = asText(m['routed_session_id']);
    if (_isChat && m['chat_type'] == 'dm' && m['routed'] != true && now.isNotEmpty) {
      add(
        'detached',
        now,
        (_) => Notice(
          'warn',
          'alert',
          '',
          margin: const EdgeInsets.only(bottom: 12),
          child: LinkText(
            _ownApp
                ? 'This is an earlier conversation. It now continues in '
                : 'This is an earlier $_plat conversation. That chat now continues in ',
            'the current conversation',
            'chats/${enc(widget.profile)}/${enc(now)}',
            after: '.',
            wrap: true,
          ),
        ),
      );
    }
    final live = chat.pending
        .where(
          (q) =>
              q.status != 'queued' &&
              (q.text.isNotEmpty || q.mediaCount > 0) &&
              !chat.outgoing.any(
                (o) =>
                    (o.submissionId != null && o.submissionId == q.inputId) ||
                    (o.admissionId != null && o.admissionId == q.admissionId) ||
                    (o.submissionId == null && o.text.isNotEmpty && o.text.trim() == q.text.trim()),
              ) &&
              !rows.reversed
                  .take(60)
                  .any(
                    (r) =>
                        r.kind == 'user' &&
                        (q.inputId.isNotEmpty ? r.submissionId == q.inputId : r.text.trim() == q.text.trim()),
                  ),
        )
        .toList();
    final queued = {
      for (final q in chat.queued) ...[q.admissionId, q.inputId],
    };
    final mine = chat.outgoing
        .where((o) => !queued.contains(o.admissionId ?? '-') && !queued.contains(o.submissionId ?? '-'))
        .toList();
    if (rows.isEmpty && chat.reply == null && mine.isEmpty && live.isEmpty) {
      add(
        'empty',
        '${m['source']}',
        (_) => Empty(
          'chat',
          'No messages yet',
          _isChat && !_ownApp
              ? 'Say something. It goes into the same conversation as your $_plat chat, and the reply arrives on both.'
              : m['can_send'] == true
              ? 'Say something, or tap Live to talk.'
              : 'This session has no messages.',
        ),
      );
    }
    DateTime? before;
    for (final t in _turns(rows)) {
      final at = t.at;
      if (at != null && (before == null || !sameDay(before, at))) {
        final day = dateLong(at);
        add('day:$day', day, (_) => DaySep(day));
      }
      before = at ?? before;
      final sig = t.row != null
          ? '${t.row!.text.length}|${t.row!.voice?.id}'
          : '${t.parts.map((r) => '${r.id}:${r.text.length}:${r.voice?.id}').join(',')}#${t.results.map((r) => r.id).join(',')}';
      add('turn:${t.kind}${t.id}', sig, (context) => _turn(context, t));
    }
    for (final (i, q) in live.indexed) {
      add(
        'pend:${q.admissionId}${q.inputId}$i',
        q.text,
        (_) => UserBubble(
          text: q.text,
          stamp: [q.mine ? const Via('chat', 'Sent from web') : const Via('bubble', 'Received')],
          children: [
            if (q.text.isNotEmpty) SelectableText(q.text),
            if (q.mediaCount > 0) FileTag('image', '${q.mediaCount} attachment${q.mediaCount > 1 ? 's' : ''}'),
          ],
        ),
      );
    }
    for (final o in mine) {
      add('opt:${identityHashCode(o)}', '${o.state}|${o.text}', (context) => _outgoing(context, o));
    }
    final s = chat.reply;
    if (s != null && (s.text.isNotEmpty || s.tools.isNotEmpty || !s.complete)) {
      final tools = s.tools.map((t) => '${t.id}${t.done}${t.summary.length}').join(',');
      add(
        'stream:${identityHashCode(s)}',
        '${s.text.length}|${s.thinking.length}|${s.complete}|${s.status}|$tools',
        (context) => _stream(context, s),
      );
    } else if (chat.awaitingReply && live.isEmpty) {
      add(
        'wait',
        '',
        (_) => Padding(
          padding: const EdgeInsets.symmetric(vertical: 6),
          child: AgentRow(avatar: AgentAvatar(widget.profile, sm: true), child: const Typing()),
        ),
      );
    }
    return out;
  }

  Widget _media(ChatRow r, MediaItem x, [String transcript = '']) {
    Future<Uint8List> load() => _app.api.bytes('/api/media/row', {
      'profile': widget.profile,
      'session': widget.sid,
      'id': '${r.id}',
      'i': '${x.index}',
    });
    final audio = x.kind == 'audio' || x.kind == 'voice';
    if (x.kind == 'document') return FileTag('file', x.name.isEmpty ? 'Document' : x.name);
    if (!x.fetchable) {
      return FileTag(
        x.kind == 'image'
            ? 'image'
            : audio
            ? 'mic'
            : 'file',
        x.kind == 'image'
            ? 'Image'
            : x.name.isEmpty
            ? 'Attachment'
            : x.name,
      );
    }
    if (x.kind == 'image') return Picture(load, name: x.name);
    if (audio) {
      return VoiceNote(
        id: 'media:${r.id}:${x.index}',
        load: load,
        transcript: transcript,
        missing: 'Voice note no longer on the server (Hermes clears received audio after about a day)',
      );
    }
    final name = x.name.isEmpty ? 'Attachment' : x.name;
    return MouseRegion(
      cursor: SystemMouseCursors.click,
      child: GestureDetector(onTap: () => _saveFile(name, load), child: FileTag('file', name)),
    );
  }

  Future<void> _saveFile(String name, Future<Uint8List> Function() load) async {
    if (Native.phone) return toast('On a phone, files can be opened in the web app');
    try {
      final to = await getSaveLocation(suggestedName: name);
      if (to == null) return;
      await XFile.fromData(await load(), name: name).saveTo(to.path);
      toast('Saved');
    } catch (e) {
      toast('Not saved: $e', 'err');
    }
  }

  Widget _row(List<Widget> media) => Padding(
    padding: const EdgeInsets.only(top: 6, bottom: 2),
    child: Wrap(spacing: 8, runSpacing: 8, children: media),
  );

  Widget _user(BuildContext context, ChatRow r) {
    final audio = r.media.where((x) => x.kind == 'audio' || x.kind == 'voice').toList(), v = r.voice;
    final said = unquoteTranscript(r.text);
    final spoken = v != null || audio.isNotEmpty || r.text.contains(_voiceMarker);
    final rest = spoken ? r.media.where((x) => !audio.contains(x)).toList() : r.media;
    final kids = [
      if (v != null)
        VoiceNote(
          id: 'voice:${v.id}',
          label: 'Voice note · web',
          transcript: v.transcript.isEmpty ? said : v.transcript,
          seconds: v.seconds,
          load: () => _app.api.bytes('/api/voice/file/${v.id}'),
        )
      else if (audio.isNotEmpty)
        for (final x in audio) _media(r, x, said)
      else if (spoken)
        VoiceNote(
          id: 'none:${r.id}',
          label: 'Voice note · web',
          transcript: said,
          load: null,
          missing: 'Recording not stored here',
        ),
      if (!spoken && r.text.isNotEmpty && r.text != '(image)') SelectableText(r.text),
      if (rest.isNotEmpty) _row([for (final x in rest) _media(r, x)]),
    ];
    return UserBubble(
      text: r.text,
      stamp: [
        if (r.steer) const Tag('steer', tone: 'amber'),
        if (_isChat && !_ownApp)
          r.viaApp
              ? Via('chat', 'app', tip: 'Sent from an app (the reply also goes to $_plat)')
              : Via('bubble', _plat, tip: 'Received on $_plat'),
        Text(timeOfDay(r.at)),
      ],
      children: kids.isEmpty ? const [Faint('(empty message)')] : kids,
    );
  }

  Widget _outgoing(BuildContext context, Outgoing o) => UserBubble(
    text: o.text,
    faded: o.state == Delivery.sending || o.state == Delivery.queued,
    stamp: switch (o.state) {
      Delivery.sending => const [Spinner(), Text('Sending…')],
      Delivery.queued => const [Via('clock', 'Queued')],
      Delivery.failed => [Text('Not sent', style: TextStyle(color: context.pal.red))],
      Delivery.steered => [
        const Tag(
          'steer',
          tone: 'amber',
          tip:
              'Send now: put into the work the agent is doing right now. '
              'Hermes stores it after the next tool step.',
        ),
        const Via('zap', 'Sent into the current work'),
        Text(timeOfDay(o.at)),
      ],
      Delivery.sent => [const Via('chat', 'app', tip: 'Sent from this app'), Text(timeOfDay(o.at))],
    },
    children: [
      if (o.isVoice)
        VoiceNote(
          id: o,
          label: 'Voice note · app',
          transcript: o.state == Delivery.sending ? 'Transcribing…' : '',
          load: () async => o.recording!,
        )
      else if (o.text.isNotEmpty)
        SelectableText(o.text),
      if (o.pictures.isNotEmpty) _row([for (final b in o.pictures) Picture(() async => b)]),
      if (o.files.isNotEmpty) _row([for (final f in o.files) FileTag('file', f)]),
    ],
  );

  Widget _turn(BuildContext context, _Turn t) {
    final row = t.row;
    if (t.kind == 'user') return _user(context, row!);
    if (t.kind == 'notice') {
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: AgentRow(
          avatar: null,
          child: Fold(
            id: 'note:${row!.id}',
            summary: [
              const Ico('info', size: 14),
              Flexible(
                child: Text(
                  row.title.isEmpty ? 'System note' : row.title,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(fontSize: 11.5),
                ),
              ),
              Faint('· ${timeOfDay(row.at)}', size: 11.5),
            ],
            body: (_) => Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Pre(row.text.isEmpty ? '(no details)' : clip(row.text, 20000), wrap: true),
            ),
          ),
        ),
      );
    }
    final results = {for (final r in t.results) r.toolCallId: r};
    final body = <Widget>[];
    var steps = <({ToolCall? call, ChatRow? think})>[];
    Widget step(({ToolCall? call, ChatRow? think}) s) =>
        s.call != null ? _tool(s.call!, results[s.call!.id]) : ThinkFold('th:${s.think!.id}', s.think!.reasoning);
    void flush() {
      if (steps.isEmpty) return;
      final all = steps;
      steps = [];
      if (all.length == 1) return body.add(step(all.single));
      final calls = [for (final s in all) ?s.call], thoughts = all.length - calls.length;
      final names = {for (final c in calls) c.name};
      body.add(
        StepsFold(
          id: 'grp:${all.first.call?.id ?? all.first.think!.id}',
          icon: calls.isEmpty ? 'brain' : 'tool',
          label: calls.isEmpty ? 'Thought $thoughts times' : 'Used ${calls.length} tool${calls.length > 1 ? 's' : ''}',
          extra: [
            if (calls.isNotEmpty && thoughts > 0) '$thoughts thinking step${thoughts > 1 ? 's' : ''}',
            if (names.isNotEmpty) names.take(3).join(', ') + (names.length > 3 ? '…' : ''),
          ].join(' · '),
          steps: () => [for (final s in all) step(s)],
        ),
      );
    }

    final texts = <String>[];
    for (final r in t.parts) {
      if (r.reasoning.isNotEmpty) steps.add((call: null, think: r));
      if (r.text.trim().isNotEmpty) {
        flush();
        final v = r.voice;
        if (v != null) {
          body.add(
            Padding(
              padding: const EdgeInsets.only(bottom: 6),
              child: VoiceNote(
                id: 'voice:${v.id}',
                label: 'Voice reply',
                seconds: v.seconds,
                load: () => _app.api.bytes('/api/voice/file/${v.id}'),
              ),
            ),
          );
        }
        texts.add(r.text);
        body.add(Md(r.text));
        if (r.media.isNotEmpty) body.add(_row([for (final x in r.media) _media(r, x)]));
      }
      for (final c in r.toolCalls) {
        steps.add((call: c, think: null));
      }
    }
    flush();
    final shown = {for (final r in t.parts) ...r.toolCalls.map((c) => c.id)};
    final orphans = t.results.where((r) => !shown.contains(r.toolCallId)).toList();
    if (orphans.isNotEmpty) {
      body.add(
        StepsFold(
          id: 'orph:${orphans.first.id}',
          icon: 'tool',
          label: '${orphans.length} tool result${orphans.length > 1 ? 's' : ''}',
          steps: () => [for (final o in orphans) _tool(ToolCall(o.toolCallId, o.name, ''), o)],
        ),
      );
    }
    return Msg(
      builder: (context, near) => AgentRow(
        avatar: AgentAvatar(widget.profile, sm: true),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            ...body,
            Stamp([Text(timeOfDay(t.end ?? t.at)), if (texts.isNotEmpty) NearCopy(near, texts.join('\n\n'))]),
          ],
        ),
      ),
    );
  }

  Widget _tool(ToolCall c, ChatRow? r, {bool running = false, String? summary}) {
    final head = clip(r?.text ?? '', 400);
    final failed =
        RegExp(r'"(error|exit_code)":\s*("|[1-9])').hasMatch(head) && clip(head, 200).toLowerCase().contains('error');
    final text = r?.text ?? summary;
    return ToolFold(
      id: c.id.isEmpty ? null : 'tool:${c.id}',
      name: c.name.isEmpty ? 'tool' : c.name,
      label: toolLabel(c.args),
      running: running,
      failed: failed,
      body: (_) => [
        if (c.args.isNotEmpty) ...[const SmallLabel('Input'), Out(c.args)],
        if (text != null) ...[
          const SmallLabel('Output'),
          Out(text, truncated: r?.truncated ?? false),
        ] else if (running)
          const Faint('Running…'),
      ],
    );
  }

  Widget _stream(BuildContext context, ReplyStream s) {
    final stored = {for (final r in chat.rows) ...r.toolCalls.map((c) => c.id)};
    final tools = s.tools.where((t) => !stored.contains(t.id)).toList(), text = s.text;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: AgentRow(
        avatar: AgentAvatar(widget.profile, sm: true),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            for (final t in tools.skip(tools.length > 6 ? tools.length - 6 : 0))
              _tool(ToolCall(t.id, t.name, t.args), null, running: !t.done, summary: t.done ? t.summary : null),
            if (s.thinking.isNotEmpty && text.isEmpty) ThinkText(s.thinking, live: true),
            if (text.isNotEmpty) Md(text),
            if (!s.complete) const Typing(),
            if (s.status.isNotEmpty && s.status != 'complete') Stamp([Tag(s.status, tone: 'amber')]),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------------------------------ foot

  Widget _foot(AppState app) {
    final readOnly = !chat.canSend, off = readOnly || chat.detached, why = chat.blocked;
    return ComposerWrap(
      children: [
        for (final r in app.ownerRequests)
          if (r.profile == widget.profile) OwnerCard(key: ValueKey(r.id), request: r),
        if (chat.subagentsRunning > 0) AgentStrip(chat.subagentsRunning, onView: _openSubagents),
        for (final x in chat.prompts) PromptCard(key: ValueKey(x.id), chat: chat, prompt: x),
        for (final q in chat.queued)
          QueueRow(
            key: ValueKey(q.admissionId),
            text: q.text.isEmpty ? '(attachment)' : q.text,
            why: q.mine ? 'queued from web' : 'queued',
            nowTip: 'Send now: put this into the work the agent is doing right now instead of waiting in the queue',
            onNow: () async {
              final said = await chat.sendQueuedNow(q);
              toast(said ?? 'Sent into the current work', said == null ? 'ok' : '');
            },
            onCancel: () async {
              await chat.cancelQueued(q);
              toast('Removed from queue');
            },
          ),
        if (readOnly)
          Notice('', 'eye', chat.readOnlyReason)
        else if (chat.detached)
          Notice(
            'warn',
            'alert',
            _ownApp
                ? 'This is no longer your active conversation.'
                : 'This conversation is no longer your active $_plat chat, so replies would only appear here.',
            action: Btn('Continue here anyway', sm: true, onTap: () => setState(() => chat.allowDetached = true)),
          ),
        if (!off)
          Composer(
            draftKey: '${widget.profile}.${widget.sid}',
            incoming: widget.main && app.incoming?.$1 == widget.profile ? app.incoming!.$2 : null,
            onIncoming: () => app.setIncoming(null),
            label: 'Message',
            hint: chat.running ? 'Agent is working. Enter queues, Send now steers it in…' : 'Message $label…',
            note:
                why ??
                (_ownApp
                    ? ''
                    : _isChat
                    ? 'Part of your $_plat chat · replies arrive here and in $_plat'
                    : 'Sends into this Hermes session'),
            noteIcon: why != null
                ? null
                : _isChat
                ? 'bubble'
                : 'info',
            chosen: [
              for (final a in chat.attachments)
                (
                  name: a.name,
                  icon: a.isImage ? 'image' : 'file',
                  pending: !a.ready,
                  size: a.isImage ? null : bytes(a.size),
                  remove: () => chat.removeAttachment(a),
                ),
            ],
            types: const [...imageTypes, ...documentTypes],
            typesLabel: 'images and documents',
            attachTip: 'Attach images, spreadsheets or documents',
            onAttach: chat.attach,
            onSend: _send,
            onStop: _interrupt,
            running: chat.running,
            canStop: chat.running,
            blocked: why != null,
            onVoice: _voice,
            voiceBlocked: () => chat.blocked,
            onLive: () {
              final no = chat.blocked;
              no != null ? toast(no, 'err') : unawaited(talkTo(context, widget.profile, sessionId: widget.sid));
            },
            nowTip: 'Send now (Ctrl+Shift+Enter): put this into the work the agent is doing right now instead of queueing it',
            stopTip: 'Stop (Esc)',
          ),
      ],
    );
  }

  Future<bool> _send(String text, bool now) {
    _thread.currentState?.toEnd();
    return attempt(() async {
      final said = await chat.send(text, now: now);
      unawaited(Native.used(widget.profile));
      if (said != null) toast(said, said == 'Sent into the current work' ? 'ok' : '');
    }, before: 'Not sent: ');
  }

  Future<void> _voice(Uint8List wav, double seconds) {
    _thread.currentState?.toEnd();
    return chat.sendVoice(wav, seconds);
  }

  Future<void> _interrupt() async {
    if (await confirm(
      context,
      title: 'Stop the current turn?',
      text: '$label will stop what it is doing in this conversation${_isChat && !_ownApp ? ' (also on $_plat)' : ''}.',
      yes: 'Stop',
      danger: true,
      icon: 'stop',
    )) {
      await attempt(chat.interrupt);
    }
  }
}

// ---------------------------------------------------------------------------------------------- sub-agents

class SubagentCard extends StatefulWidget {
  const SubagentCard({
    super.key,
    required this.profile,
    required this.parent,
    required this.info,
    required this.onChange,
    this.onOpen,
    this.inline = false,
  });
  final String profile;
  final String? parent;
  final Json info;
  final VoidCallback onChange;
  final VoidCallback? onOpen;
  final bool inline;

  @override
  State<SubagentCard> createState() => _SubagentCardState();
}

class _SubagentCardState extends State<SubagentCard> {
  bool _busy = false;

  Future<void> _stop() async {
    final app = context.state;
    if (!await confirm(
      context,
      title: 'Interrupt this sub-agent?',
      text: 'Hermes stops this helper; the parent conversation gets its partial result and carries on.',
      yes: 'Interrupt',
      danger: true,
      icon: 'stop',
    )) {
      return;
    }
    setState(() => _busy = true);
    await attempt(() async {
      final r = await app.api.post('/api/hermes/subagent/interrupt', {
        'profile': widget.profile,
        'session_id': widget.parent,
        'subagent_id': widget.info['subagent_id'],
        'confirm': true, //
      });
      final found = r['found'] == true;
      toast(found ? 'Interrupted' : 'It had already finished', found ? 'ok' : '');
      widget.onChange();
    });
    if (mounted) setState(() => _busy = false);
  }

  void _go(String sid) {
    widget.onOpen?.call();
    context.state.router.go('chats/${enc(widget.profile)}/${enc(sid)}');
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, x = widget.info, inline = widget.inline;
    String t(String k) => asText(x[k]);
    final status = t('status').isEmpty ? 'unknown' : t('status'), running = status == 'running';
    final name = (t('goal').isEmpty ? t('title') : t('goal'))
        .split('\n')
        .first
        .replaceFirst(RegExp(r'^(Subagent:|Read-only job:|CONTEXT:|NAME:)\s*', caseSensitive: false), '');
    final sid = x['session_id'] as String?, key = 'hermes:${widget.profile}:$sid';
    final hidden = app.marked('hidden', key);
    return SubCard(
      dot: switch (status) {
        'running' => 'green pulse',
        'finished' => 'green',
        'failed' => 'red',
        'interrupted' => 'amber',
        _ => 'grey',
      },
      title: inline || name.isEmpty ? 'Sub-agent' : clip(name, 70),
      head: [
        Tag(
          status,
          tone: switch (status) {
            'failed' => 'red',
            'interrupted' => 'amber',
            'running' => 'running',
            _ => null,
          },
        ),
        if (x['background'] == true) const Tag('background'),
        if (t('model').isNotEmpty) Faint(t('model'), size: 11, fixed: true),
        if (x['live'] == true && t('last_tool').isNotEmpty)
          Faint('· ${x['tool_count'] ?? 0} tools · last ${t('last_tool')}', size: 11.5),
      ],
      actions: [
        if (inline && widget.parent != null)
          Btn('Parent conversation', icon: 'back', sm: true, onTap: () => _go(widget.parent!)),
        if (!inline && sid != null) Btn('Open transcript', icon: 'eye', sm: true, onTap: () => _go(sid)),
        if (running && x['subagent_id'] != null && widget.parent != null && app.canWrite)
          Btn('Interrupt', icon: 'stop', kind: Kind.danger, sm: true, onTap: _busy ? null : _stop),
        if (!inline && sid != null && !running)
          Btn(
            hidden ? 'Unhide' : 'Hide',
            icon: hidden ? 'eye' : 'archive',
            kind: Kind.ghost,
            sm: true,
            onTap: () => attempt(() => app.mark('hidden', key, !hidden)),
          ),
      ],
      children: [
        if (t('goal').isNotEmpty)
          Text.rich(
            TextSpan(
              children: [
                TextSpan(
                  text: 'Goal  ',
                  style: TextStyle(color: p.faint),
                ),
                TextSpan(text: clip(t('goal'), 600)),
              ],
            ),
            style: const TextStyle(fontSize: 13),
          ),
        if (t('context').isNotEmpty)
          Fold(
            summary: const [Text('Context')],
            body: (_) => Padding(
              padding: const EdgeInsets.fromLTRB(18, 4, 0, 0),
              child: SelectableText(t('context'), style: TextStyle(fontSize: 12.5, color: p.text2)),
            ),
          ),
        if (t('summary').isNotEmpty)
          Fold(
            open: inline,
            summary: const [Text('Result summary')],
            body: (_) => Padding(padding: const EdgeInsets.fromLTRB(18, 6, 0, 0), child: Md(t('summary'))),
          ),
        if (t('error').isNotEmpty) Text(t('error'), style: TextStyle(fontSize: 12.5, color: p.red)),
      ],
    );
  }
}

/// The frame of a helper's card, for Hermes and for Claude Code.
class SubCard extends StatelessWidget {
  const SubCard({
    super.key,
    required this.dot,
    required this.title,
    required this.head,
    required this.children,
    required this.actions,
    this.focus = false,
  });
  final String dot, title;
  final List<Widget> head, children, actions;
  final bool focus;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      decoration: BoxDecoration(
        color: p.panel,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: focus ? p.accentLine : p.border),
        boxShadow: focus ? [BoxShadow(color: p.accentSoft, spreadRadius: 3)] : null,
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 4,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Dot(dot),
              Text(title, style: const TextStyle(fontWeight: FontWeight.w700)),
              ...head,
            ],
          ),
          for (final c in children) Padding(padding: const EdgeInsets.only(top: 6), child: c),
          if (actions.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 10),
              child: Wrap(spacing: 6, runSpacing: 6, children: actions),
            ),
        ],
      ),
    );
  }
}
