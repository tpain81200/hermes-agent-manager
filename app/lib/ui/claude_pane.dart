/// One Claude Code session: its transcript, and the running process behind it when it is driven from here.
///
/// The transcript file is the truth. While a process runs, its messages arrive over the socket with the same keys the
/// file uses, so reading the file again after every turn changes nothing on the screen.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'chat_pane.dart' show LinkText, SubCard;
import 'claude_view.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';
import 'thread.dart';

const claudeModes = {'auto': 'Auto', 'default': 'Ask first', 'acceptEdits': 'Accept edits', 'plan': 'Plan only'};
const _modeHelp = {
  'auto':
      'Auto: Claude runs commands and edits files itself, like your terminal session; actions its safety check '
      'flags as risky still ask you here.',
  'default': 'Ask first: every file edit and command waits for your approval.',
  'acceptEdits': 'Accept edits: file edits go through, commands still ask.',
  'plan': 'Plan only: Claude reads and plans but changes nothing.',
};

class _Sent {
  _Sent(this.text, this.images, this.state, {this.steered = false});
  final String text;
  final int images;
  String state;
  String? uuid;
  bool steered;
  final at = DateTime.now();
}

class _Part {
  _Part(this.type, this.name, this.text);
  final String type, name;
  String text;
}

class _Partial {
  _Partial(this.msg, this.done);
  final Object? msg;
  int done;
  final blocks = <int, _Part>{};
}

class _Pic {
  _Pic(this.name);
  final String name;
  String? handle;
}

String _flat(String s) => s.replaceAll(RegExp(r'\s+'), ' ').trim();

class ClaudePane extends StatefulWidget {
  const ClaudePane({super.key, required this.sid, this.agent});
  final String sid;

  /// A helper's transcript inside the session.
  final String? agent;

  @override
  State<ClaudePane> createState() => _ClaudePaneState();
}

class _ClaudePaneState extends State<ClaudePane> with Every {
  late final AppState _app = context.state;
  final _thread = GlobalKey<ThreadScrollState>();
  StreamSubscription<Json>? _sub;
  Timer? _soon, _subsSoon;
  Json? _data;
  String? _error;
  Json _live = const {};
  final _items = <String, Json>{};
  _Partial? _partial;
  var _sent = <_Sent>[];
  final _pics = <_Pic>[];
  List<Json> _subs = const [];
  bool _sending = false, _older = false, _drawer = false;
  late bool _meta = _app.prefs.get('claude.showMeta', false);
  late String _mode = _app.prefs.get('claude.mode', 'auto');

  /// Tells an open side panel to draw again.
  final _changed = ValueNotifier(0);

  String get sid => widget.sid;
  bool get _agentView => widget.agent != null;

  @override
  void initState() {
    super.initState();
    if (!_agentView) {
      _sub = _app.socket.messages.listen(_onMessage);
      _app.ccAttached.addListener(_onAttached);
      _app.onResumed.addListener(_refreshSubsNow);
      _app.ccAttach(sid).then(_setLive).ignore();
    }
    unawaited(_load());
    every(const Duration(seconds: 5), () {
      if (_data == null) return;
      if (_agentView ? _data!['running'] == true : _elsewhere != null) unawaited(_load());
    });
  }

  @override
  void dispose() {
    unawaited(_sub?.cancel());
    _soon?.cancel();
    _subsSoon?.cancel();
    if (!_agentView) {
      _app.ccAttached.removeListener(_onAttached);
      _app.onResumed.removeListener(_refreshSubsNow);
      _app.ccDetach(sid);
    }
    _changed.dispose();
    super.dispose();
  }

  void _redraw() {
    if (!mounted) return;
    setState(() {});
    if (_drawer) _changed.value++;
  }

  // ------------------------------------------------------------------------------------------ data

  Future<void> _load({int? before}) async {
    if (before != null) setState(() => _older = true);
    try {
      final d = _agentView
          ? await _app.api.get('/api/claude/subagent', {'id': sid, 'agent': widget.agent!})
          : await _app.api.get('/api/claude/transcript', {'id': sid, 'limit': '400', 'before': ?before?.toString()});
      if (!mounted) return;
      if (_agentView) {
        final info = asMap(d['info']), up = claudeSessions.find(sid);
        d.addAll({
          'title': info['description'] ?? widget.agent,
          'state': up?['state'] ?? 'saved',
          'project_label': up?['project_label'] ?? '',
          'running': info['status'] == 'running',
        });
      }
      if (before != null && _data != null) d['items'] = [...asMaps(d['items']), ...asMaps(_data!['items'])];
      _data = d;
      if (d['subagents'] != null) _subs = asMaps(d['subagents']);
      // Between turns the file is complete. During one, keep what it lacks.
      if (!_busy) {
        _items.clear();
      } else {
        for (final i in asMaps(d['items'])) {
          _items.remove(i['key']);
        }
      }
      if (d['live'] is Map && _live.isEmpty) _setLive(asMap(d['live']));
      _error = null;
    } on ApiException catch (e) {
      _error = e.message;
    }
    _redraw();
    if (_older) WidgetsBinding.instance.addPostFrameCallback((_) => mounted ? setState(() => _older = false) : null);
  }

  void _reloadSoon([int ms = 350]) {
    _soon?.cancel();
    _soon = Timer(Duration(milliseconds: ms), _load);
  }

  void _onAttached() {
    final a = _app.ccAttached.value;
    if (a == null || a.$1 != sid) return;
    _setLive(a.$2);
    _refreshSubsNow();
  }

  void _setLive(Json st) {
    if (!mounted || st.isEmpty) return;
    final was = _live;
    _live = st;
    if (!_busy) {
      final waiting = {for (final q in asMaps(st['queue'])) q['uuid']};
      _sent = _sent.where((o) => !o.steered || o.uuid == null || waiting.contains(o.uuid)).toList();
    }
    final part = asMap(st['partial']);
    if (part.isNotEmpty && _partial?.msg != part['msg']) {
      final n = _partial = _Partial(part['msg'], asInt(part['done']) ?? 0);
      for (final b in asMaps(part['blocks'])) {
        n.blocks[asInt(b['index']) ?? 0] = _Part(asText(b['type']), asText(b['name']), asText(b['text']));
      }
    }
    if (!_managed || st['state'] == 'exited') _partial = null;
    if (was['managed'] == true && !_managed) {
      final exit = asMap(st['exit']);
      if (exit['reason'] == 'idle') {
        toast('Claude Code stopped after 10 idle minutes. Send a message to continue.');
      } else if (exit['detail'] != null) {
        toast('Claude Code exited: ${exit['detail']}', 'err');
      }
      _reloadSoon(200);
      unawaited(claudeSessions.load(_app));
    }
    _redraw();
  }

  void _onMessage(Json m) {
    if (m['sid'] != sid) return;
    if (m['type'] == 'cc_state') return _setLive(asMap(m['state']));
    if (m['type'] != 'cc') return;
    final ev = asMap(m['ev']);
    switch (ev['k']) {
      case 'stream':
        for (final op in asMaps(ev['ops'])) {
          if (op['k'] == 'pstart') {
            _partial = _Partial(op['msg'], 0);
            continue;
          }
          final p = _partial, i = asInt(op['index']) ?? 0;
          if (p == null || p.msg != op['msg']) continue;
          if (op['k'] == 'pblock') p.blocks[i] = _Part(asText(op['type']), asText(op['name']), '');
          if (op['k'] == 'delta') p.blocks[i]?.text += asText(op['text']);
        }
      case 'items':
        for (final it in asMaps(ev['items'])) {
          final key = asText(it['key']);
          _items[key] = it;
          if (it['kind'] == 'user') {
            _sent = _sent
                .where(
                  (o) =>
                      !(o.uuid != null && key.startsWith('${o.uuid}:')) &&
                      !(o.steered && _flat(o.text) == _flat(asText(it['text']))),
                )
                .toList();
          }
        }
        if (ev['msg'] != null && _partial?.msg == ev['msg'] && ev['done'] is num) _partial!.done = asInt(ev['done'])!;
      case 'result':
        _partial = null;
        _sent = _sent.where((o) => o.state == 'queued' || o.steered).toList();
        if (ev['error'] != null && ev['subtype'] != 'error_during_execution')
          toast('Claude Code: ${ev['error']}', 'err');
        _reloadSoon();
        unawaited(claudeSessions.load(_app));
      case 'approval_done':
        if (ev['by'] == 'timeout') toast('An approval timed out after 10 minutes and was denied', 'err');
      case 'note':
        if (ev['level'] != 'info') toast(asText(ev['text']), ev['level'] == 'err' ? 'err' : '');
      case 'taken_over':
        if (ev['prev'] == _app.clientId) toast('Another place took over this Claude Code session');
    }
    _redraw();
  }

  // ------------------------------------------------------------------------------------------ derived

  bool get _managed => _live['managed'] == true;
  Object? get _owner => _live['owner'];
  bool get _mine => _managed && (_owner == null || _owner == _app.clientId);
  bool get _locked => _managed && _owner != null && _owner != _app.clientId;
  bool get _busy => _managed && (_live['busy'] == true || _live['state'] == 'busy');

  Json? get _elsewhere {
    final x = _app.claudeRunning.where((x) => x['session_id'] == sid && x['managed'] != true).firstOrNull;
    if (x != null) return x;
    return !_managed && _data?['running'] == true && _data?['pending_file'] != true ? const {} : null;
  }

  bool get _canChat => !_agentView && _data?['state'] == 'saved' && _app.canWrite && _elsewhere == null;
  List<Json> get _tasks =>
      asMaps(_live['tasks'])
          .where((t) => asText(t['subagent_type']).isNotEmpty || asText(t['task_type']).contains('agent'))
          .toList();

  (int, int) get _count {
    final ids = {for (final s in _subs) ?s['tool_use_id']};
    final only = _tasks.where((t) => !ids.contains(t['tool_use_id'])).toList();
    final run = {
      for (final t in _tasks)
        if (t['status'] == 'running') t['tool_use_id'],
    };
    return (
      _subs.length + only.length,
      _subs.where((s) => s['status'] == 'running' || run.contains(s['tool_use_id'])).length +
          only.where((t) => t['status'] == 'running').length,
    );
  }

  // ------------------------------------------------------------------------------------------ build

  @override
  Widget build(BuildContext context) => ChatDrop(child: _pane(context));

  Widget _pane(BuildContext context) {
    final app = context.app; // running processes arrive here
    final d = _data;
    if (d == null) {
      return Column(
        children: [
          PaneHead(title: _error == null ? 'Loading…' : '', onBack: () => context.go('claude')),
          Expanded(
            child: _error == null
                ? const Padding(padding: EdgeInsets.all(22), child: SkeletonList(n: 3))
                : Align(
                    alignment: Alignment.topCenter,
                    child: Empty('alert', 'Couldn’t open this session', _error, top: true),
                  ),
          ),
        ],
      );
    }
    return LayoutBuilder(
      builder: (context, c) => Column(
        children: [
          _agentView ? _agentHead(d) : _head(app, d, c.maxWidth),
          Expanded(
            child: ThreadScroll(key: _thread, blocks: _blocks(d), growsAbove: _older),
          ),
          if (!_agentView) _foot(app, d),
        ],
      ),
    );
  }

  Widget _agentHead(Json d) {
    final i = asMap(d['info']), up = claudeSessions.find(sid), phone = context.phone;
    final task = asText(i['goal']).split('\n').where((l) => l.trim().isNotEmpty).firstOrNull ?? '';
    return PaneHead(
      title: 'Sub-agent · ${d['title']}',
      onBack: () => context.go('claude/$sid'),
      sub: MetaLine(size: 12, gap: 8, [
        Flexible(
          child: LinkText('Parent: ', asText(asMap(d['parent'])['title'] ?? up?['title'] ?? 'session'), 'claude/$sid'),
        ),
        Tag(asText(i['status'] ?? '?'), tone: _tone(asText(i['status']))),
        Tag(asText(i['type'] ?? 'agent')),
        if (!phone && i['first_at'] != null) Ell('started ${fullStamp(i['first_at'])}'),
        if (!phone && task.isNotEmpty) Ell('· ${clip(task, 90)}'),
      ]),
      actions: [Btn('Parent session', icon: 'back', sm: true, onTap: () => context.go('claude/$sid'))],
    );
  }

  Widget _head(AppState app, Json d, double width) {
    final (n, run) = _count;
    final wide = width > 860, phone = context.phone;
    final remote = asMap(_live['remote']), limit = asMap(_live['context'])['percentage'], cost = _live['cost'];
    final state = _live['state'], url = asText(remote['session_url']);
    final status = _managed
        ? switch (state) {
            'starting' => 'starting…',
            'stopping' => 'stopping…',
            _ => _busy ? (_live['status_line'] == 'compacting' ? 'compacting…' : 'working…') : 'live · idle',
          }
        : _elsewhere != null
        ? 'open in another process'
        : null;
    final list = claudeSessions.find(sid);
    final admin = _admin(d);
    return PaneHead(
      title: asText(d['title']),
      onBack: () => context.go('claude'),
      below: phone,
      sub: MetaLine(size: 12, gap: 8, [
        if (status != null)
          Tag(
            status,
            tone: _busy
                ? 'running'
                : _managed
                ? 'accent'
                : 'amber',
            dot: _managed ? (_busy ? 'green pulse' : 'green') : null,
          )
        else
          Tag(asText(d['state']), tone: d['state'] == 'archived' ? null : 'accent'),
        if (remote['enabled'] == true && url.isNotEmpty)
          Tag(
            'remote',
            tone: 'accent',
            icon: 'external',
            tip: 'Open this session on claude.ai / the Claude app',
            onTap: () => openLink(url),
          )
        else if (d['remote_on'] == true)
          const Tag('Remote control: ON', tone: 'accent', keepCase: true)
        else if (d['remote_used'] == true && !phone)
          const Text('used remote control ·'),
        if (d['helper'] == true)
          Tag(
            d['launcher'] == 'agent' ? 'helper' : asText(d['launcher_label']),
            tip: 'Helper agent launched by ${d['launcher_label']}',
          ),
        Ell(asText(d['project_label']), fixed: true),
        if (_managed && !phone) ...[
          Text('· ${claudeModes[_live['mode']] ?? _live['mode']} mode'),
          if (limit != null || (cost is num && cost > 0))
            Text(
              '· ${limit != null ? '$limit% context' : ''}${cost is num && cost > 0 ? ' · \$${cost.toStringAsFixed(2)}' : ''}',
            ),
        ],
        if (!_managed && !phone)
          Ell(
            '· ${bytes(d['size'])} · ${number(d['total'])} entries'
            '${list == null ? '' : ' · last active ${fullStamp(list['mtime'])}'}',
          ),
      ]),
      actions: [
        Btn(
          phone ? null : 'Sub-agents',
          icon: 'layers',
          kind: Kind.ghost,
          sm: true,
          tip: 'Sub-agents of this session',
          onTap: _openSubs,
          trailing: n == 0 ? null : Tag(run > 0 ? '$run running' : '$n', tone: run > 0 ? 'running' : null),
        ),
        if (_canChat || _managed) ...[_remoteSwitch(phone), _modeSelect()],
        if (_mine) IconBtn('stop', 'Stop the Claude Code process (the conversation is kept)', onTap: _stopProcess),
        if (width > 1000) ...[Tag(sid.substring(0, 8), fixed: true), CopyBtn(() => sid, label: 'Copy session id')],
        if (wide)
          IconBtn(
            'eye',
            'Show system / meta entries',
            on: _meta,
            onTap: () {
              setState(() => _meta = !_meta);
              _app.prefs.set('claude.showMeta', _meta);
            },
          ),
        if (d['pending_file'] != true)
          if (wide)
            for (final a in admin) IconBtn(a.$1, a.$3, on: a.$5, onTap: a.$4)
          else
            Builder(
              builder: (b) => IconBtn(
                'sliders',
                'More actions',
                onTap: () => showActions(b, [for (final a in admin) (a.$1, a.$2, a.$4)]),
              ),
            ),
      ],
    );
  }

  /// icon, label, longer label, action, on
  List<(String, String, String, VoidCallback?, bool)> _admin(Json d) {
    final run = d['running'] == true || _managed, why = run ? ' (stop the session first)' : '';
    final helper = d['helper'] == true, saved = d['state'] == 'saved';
    return [
      (
        'cpu',
        helper ? 'Mark as mine' : 'Mark as helper',
        helper ? 'Helper agent (launched by ${d['launcher_label']}): click to mark as mine' : 'Mark as helper',
        _toggleHelper,
        helper,
      ),
      if (_app.canWrite) ...[
        ('edit', 'Rename', 'Rename$why', run ? null : _rename, false),
        saved
            ? ('archive', 'Archive', 'Archive$why', run ? null : () => _move(true), false)
            : ('restore', 'Restore', 'Restore$why', run ? null : () => _move(false), false),
        ('trash', 'Delete permanently', 'Delete permanently$why', run ? null : _delete, false),
      ],
    ];
  }

  Widget _remoteSwitch(bool phone) {
    final r = asMap(_live['remote']), on = r['enabled'] == true;
    final wait = r['state'] == 'connecting' || r['state'] == 'disconnecting';
    final p = context.pal;
    return Tooltip(
      message: on
          ? 'Remote Control is on. It ends when this session’s process stops.'
          : 'Remote Control: continue this session from claude.ai/code or the Claude app on your phone. '
                'The session keeps running on this server.',
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          wait ? const Spinner() : Ico('external', color: p.text2),
          const SizedBox(width: 6),
          if (!phone) ...[const Text('Remote', style: TextStyle(fontSize: 12)), const SizedBox(width: 6)],
          Toggle(
            on,
            label: 'Remote Control',
            onChanged: wait || _locked || !_app.canWrite ? null : (v) => unawaited(_toggleRemote(v)),
          ),
        ],
      ),
    );
  }

  Widget _modeSelect() {
    final cur = _managed ? asText(_live['mode']) : _mode;
    return Select<String>(
      sm: true,
      label: 'Permission mode',
      value: cur,
      options: [for (final e in claudeModes.entries) (e.key, e.value)],
      onChanged: _locked
          ? null
          : (v) async {
              if (!await confirm(
                context,
                title: 'Switch to “${claudeModes[v]}” mode?',
                text:
                    '${_modeHelp[v]}${_managed ? ' Applies from the next action.' : ' Used when this session starts here.'}',
                yes: 'Switch',
                icon: 'sliders',
              )) {
                return;
              }
              _mode = v;
              _app.prefs.set('claude.mode', v);
              if (_managed) {
                await attempt(() async {
                  await _app.cc('cc.mode', {'sid': sid, 'mode_value': v});
                  toast('${claudeModes[v]} mode', 'ok');
                });
              }
              _redraw();
            },
    );
  }

  // ------------------------------------------------------------------------------------------ thread

  static String? _tone(String status) => switch (status) {
    'running' => 'running',
    'failed' => 'red',
    'stopped' || 'killed' => 'amber',
    _ => null,
  };

  List<Block> _blocks(Json d) {
    final out = <Block>[];
    void add(String key, Object sig, WidgetBuilder b) => out.add((key: key, sig: sig, build: b));
    final info = asMap(d['info']), start = asInt(d['start']) ?? 0;
    if (_agentView && info.isNotEmpty) {
      add(
        'info',
        '${info['status']}|${info['messages']}|${asText(info['summary']).length}',
        (_) => ClaudeSubCard(sid: sid, info: info, inline: true),
      );
    }
    if (start > 0) {
      add(
        'more',
        '$start$_older',
        (_) => Center(
          child: Padding(
            padding: const EdgeInsets.only(top: 6, bottom: 14),
            child: Btn(
              'Load earlier ($start more)',
              icon: 'chevDown',
              sm: true,
              onTap: _older ? null : () => _load(before: start),
            ),
          ),
        ),
      );
    }
    final file = asMaps(d['items']), keys = {for (final i in file) i['key']};
    final items = [
      ...file,
      for (final i in _items.values)
        if (!keys.contains(i['key'])) i,
    ];
    final results = {
      for (final i in items)
        if (i['kind'] == 'tool_result') i['tool_use_id']: i,
    };
    var group = <Json>[];
    void close() {
      if (group.isEmpty) return;
      final g = group;
      group = [];
      final sig = [
        for (final i in g)
          '${i['key']}:${asText(i['text']).length}:${results[i['id']] == null ? '-' : '${results[i['id']]!['is_error']}'}',
        // A row that waits for its result shows a spinner while Claude works.
        if (g.any((i) => i['kind'] == 'tool_use' && results[i['id']] == null)) _busy,
      ].join(',');
      add('a:${g.first['key']}', sig, (context) => _group(context, g, results));
    }

    Object? before;
    for (final it in items) {
      final kind = it['kind'], quiet = kind == 'meta' || kind == 'system';
      if (kind == 'tool_result' || (!_meta && (it['sidechain'] == true || quiet))) continue;
      final ts = it['ts'];
      if (ts != null && (before == null || !sameDay(before, ts))) {
        close();
        final day = dateLong(ts);
        add('day:$day', day, (_) => DaySep(day));
      }
      before = ts ?? before;
      if (kind == 'user') {
        close();
        add(
          'u:${it['key']}',
          asText(it['text']).length,
          (_) => _user(asText(it['text']), asInt(it['images']) ?? 0, it['ts'], null),
        );
      } else if (quiet || kind == 'agent_report') {
        close();
        add('m:${it['key']}', '', (_) => _note(it));
      } else {
        group.add(it);
      }
    }
    close();
    for (final o in _sent) {
      add('opt:${identityHashCode(o)}', o.state, (_) => _user(o.text, o.images, o.at, o.state));
    }
    final p = _partial;
    final streaming = _managed && (_busy || (p?.blocks.keys.any((i) => i >= p.done) ?? false));
    if (streaming) {
      final sig =
          '${p?.done}|${p?.blocks.entries.map((e) => '${e.key}${e.value.text.length}').join(',')}'
          '|${asMaps(_live['approvals']).length}|${_live['status_line']}';
      add('stream:${p?.msg}', sig, _stream);
    }
    if (items.isEmpty && _sent.isEmpty && !streaming) {
      add(
        'empty',
        '$_canChat$_mode',
        (_) => _canChat
            ? Empty(
                'code',
                d['pending_file'] == true ? 'New Claude Code session' : 'Empty transcript',
                'Working in ${d['project_label']}. Type below to start; Claude runs here on your server in '
                    '${claudeModes[_live['mode'] ?? _mode]} mode.',
              )
            : const Empty('code', 'Empty transcript', 'This session has no messages yet.'),
      );
    }
    return out;
  }

  static const _avatar = Avatar(0, 'Claude', sm: true, text: 'C');

  Widget _user(String text, int images, Object? at, String? state) => UserBubble(
    text: text,
    stamp: [
      if (state == 'steered') ...[
        const Tag('steer', tone: 'amber', tip: 'Send now: Claude takes this into its current work'),
        const Text('sent into the current work'),
      ] else if (state != null)
        Tag(state == 'starting' ? 'starting Claude…' : state, tone: 'amber'),
      Text(timeOfDay(at)),
    ],
    children: [
      if (text.isNotEmpty) SelectableText(text),
      if (images > 0) FileTag('image', '$images image${images > 1 ? 's' : ''}'),
    ],
  );

  Widget _note(Json it) {
    final report = it['kind'] == 'agent_report', raw = asText(it['text']), text = report ? _report(raw) : raw;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: AgentRow(
        avatar: null,
        child: Fold(
          id: 'm:${it['key']}',
          summary: [
            Ico(report ? 'layers' : 'info', size: 14),
            Text(
              report
                  ? 'Sub-agent report'
                  : it['kind'] == 'system'
                  ? 'System'
                  : 'Meta / injected context',
            ),
            if (report) Flexible(child: Text('· ${clip(text.split('\n').first, 80)}', overflow: TextOverflow.ellipsis)),
          ],
          body: (_) => report
              ? Padding(padding: const EdgeInsets.fromLTRB(18, 6, 0, 0), child: Md(text))
              : Padding(padding: const EdgeInsets.only(top: 6), child: Pre(clip(text, 20000), wrap: true)),
        ),
      ),
    );
  }

  /// The report inside Claude Code's own frame around it.
  static String _report(String raw) {
    final m = RegExp(r'The report follows:\s*\n([\s\S]*?)</agent-message>\s*$').firstMatch(raw);
    final body =
        m?[1] ??
        raw.replaceFirst(RegExp(r'^<agent-message[^>]*>'), '').replaceFirst(RegExp(r'</agent-message>\s*$'), '');
    final lines = body.split('\n');
    var indent = 8;
    for (final l in lines.where((l) => l.trim().isNotEmpty)) {
      final n = l.length - l.trimLeft().length;
      if (n < indent) indent = n;
    }
    final out = lines.map((l) => l.length >= indent ? l.substring(indent) : l).join('\n').trim();
    return out.isEmpty ? raw : out;
  }

  Widget _group(BuildContext context, List<Json> items, Map<Object?, Json> results) {
    final body = <Widget>[];
    var run = <Json>[];
    void flush() {
      if (run.isEmpty) return;
      final calls = run;
      run = [];
      if (calls.length == 1) return body.add(_tool(calls.single, results[calls.single['id']]));
      final names = {for (final c in calls) c['name']};
      body.add(
        StepsFold(
          id: 'tg:${calls.first['key']}',
          icon: 'tool',
          label: 'Used ${calls.length} tools',
          extra: names.take(4).join(', '),
          busy: _busy && calls.any((c) => results[c['id']] == null),
          steps: () => [for (final c in calls) _tool(c, results[c['id']])],
        ),
      );
    }

    for (final it in items) {
      if (it['kind'] == 'tool_use' && it['name'] != 'TodoWrite') {
        run.add(it);
        continue;
      }
      flush();
      final text = asText(it['text']);
      if (it['kind'] == 'tool_use') body.add(_Todos(text));
      if (it['kind'] == 'thinking') body.add(ThinkFold('th:${it['key']}', text));
      if (it['kind'] == 'assistant') {
        body.add(
          Msg(
            builder: (context, near) => Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Md(text),
                if (it['truncated'] == true) const Faint('Message truncated for display.', size: 11.5),
                Stamp([
                  NearCopy(near, text),
                  Text(timeOfDay(it['ts'])),
                  if (it['model'] != null) Text('${it['model']}'),
                ]),
              ],
            ),
          ),
        );
      }
    }
    flush();
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: AgentRow(
        avatar: _avatar,
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: body),
      ),
    );
  }

  Widget _tool(Json call, Json? result) {
    final args = _decode(call['text']), agent = call['name'] == 'Task' || call['name'] == 'Agent';
    String label = '';
    for (final k
        in agent
            ? const ['description', 'subagent_type']
            : const ['command', 'file_path', 'path', 'pattern', 'url', 'description', 'prompt']) {
      if (label.isEmpty) label = asText(args[k]);
    }
    final pending = result == null && _busy;
    return ToolFold(
      id: 'tool:${call['key']}',
      icon: agent ? 'layers' : 'tool',
      name: asText(call['name']),
      label: clip(label.split('\n').first, 160),
      failed: result?['is_error'] == true,
      extra: agent
          ? Tag(
              'sub-agent',
              tone: 'accent',
              icon: 'layers',
              tip: 'Show this sub-agent in the Sub-agents panel',
              onTap: () => _openSubs(focus: call['id']),
            )
          : pending
          ? const Spinner()
          : null,
      body: (_) => [
        ToolInput(name: asText(call['name']), text: asText(call['text']), truncated: call['truncated'] == true),
        if (result == null)
          Faint(pending ? 'Running…' : 'No result recorded')
        else ...[
          SmallLabel(result['is_error'] == true ? 'Error' : 'Output'),
          Out(asText(result['text']), truncated: result['truncated'] == true),
        ],
      ],
    );
  }

  Widget _stream(BuildContext context) {
    final p = _partial;
    final blocks = p == null
        ? const <_Part>[]
        : [
            for (final i in p.blocks.keys.toList()..sort())
              if (i >= p.done) p.blocks[i]!,
          ];
    String of(bool Function(_Part) f) => blocks.where(f).map((b) => b.text).join();
    final thinking = of((b) => b.type.contains('thinking')), text = of((b) => b.type == 'text');
    final tool = blocks.where((b) => b.type == 'tool_use').firstOrNull;
    final waiting = asMaps(_live['approvals']).isNotEmpty, line = asText(_live['status_line']);
    final status = waiting
        ? 'waiting for your approval'
        : line == 'requesting'
        ? ''
        : line;
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: AgentRow(
        avatar: _avatar,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (thinking.isNotEmpty && text.isEmpty) ThinkText(thinking, live: true),
            if (text.isNotEmpty) Md(text),
            if (tool != null)
              Padding(
                padding: const EdgeInsets.symmetric(vertical: 4),
                child: Row(
                  children: [
                    const Spinner(),
                    const SizedBox(width: 8),
                    Text(
                      'Preparing ${tool.name.isEmpty ? 'tool' : tool.name}…',
                      style: TextStyle(fontSize: 12, color: context.pal.muted),
                    ),
                  ],
                ),
              )
            else if (text.isEmpty && !waiting)
              const Typing(),
            if (status.isNotEmpty) Stamp([Tag(status, tone: 'amber')]),
          ],
        ),
      ),
    );
  }

  // ------------------------------------------------------------------------------------------ foot

  Widget _foot(AppState app, Json d) {
    final mine = _mine, other = _elsewhere, exit = asMap(_live['exit']);
    final pushed = {
      for (final o in _sent)
        if (o.steered) ?o.uuid,
    };
    final running = _tasks.where((t) => t['status'] == 'running').length;
    final Widget? banner;
    if (d['state'] == 'archived') {
      banner = const Notice(
        'info',
        'archive',
        'Archived sessions are read-only. Restore it to continue the conversation here.',
      );
    } else if (!app.canWrite) {
      banner = const Notice('info', 'eye', 'This deployment is read-only.');
    } else if (other != null) {
      final more = [
        if (other['pid'] != null) 'pid ${other['pid']}',
        if (other['uptime'] != null) 'running ${duration(other['uptime'])}',
        if (other['entrypoint'] != null) '${other['entrypoint']}',
      ].join(', ');
      banner = Notice(
        'warn',
        'terminal',
        'This session is open in another Claude Code process${more.isEmpty ? '' : ' ($more)'}. '
            'Close it there to chat here; until then this view follows it read-only.',
      );
    } else if (_locked) {
      banner = Notice(
        'warn',
        'keyboard',
        'This session is being driven from another tab or device.',
        action: Btn('Take over here', sm: true, onTap: _takeOver),
      );
    } else if (!_managed && exit['detail'] != null && exit['reason'] != 'idle') {
      banner = Notice('err', 'alert', 'Claude Code stopped: ${exit['detail']}');
    } else {
      banner = null;
    }
    return ComposerWrap(
      children: [
        if (_managed)
          for (final a in asMaps(_live['approvals'])) _Approval(key: ValueKey(a['id']), info: a, mine: mine, sid: sid),
        if (running > 0) AgentStrip(running, onView: _openSubs),
        if (_managed)
          for (final q in asMaps(_live['queue']))
            if (!pushed.contains(q['uuid']))
              QueueRow(
                key: ValueKey(q['uuid']),
                text: asText(q['text']).isEmpty ? '(image)' : asText(q['text']),
                why: 'queued',
                nowTip:
                    'Send now: Claude takes this into its current work right away instead of waiting for its next step',
                onNow: !mine
                    ? null
                    : () async {
                        final r = await _app.cc('cc.send_now', {'sid': sid, 'uuid': q['uuid']});
                        _sayNow(r);
                        if (!_items.containsKey('${q['uuid']}:0')) {
                          _sent.add(
                            _Sent(asText(q['text']), asInt(q['images']) ?? 0, 'steered', steered: true)
                              ..uuid = asText(q['uuid']),
                          );
                        }
                        _redraw();
                      },
                onCancel: !mine
                    ? null
                    : () async {
                        final r = await _app.cc('cc.cancel', {'sid': sid, 'uuid': q['uuid']});
                        toast(r['cancelled'] == true ? 'Removed from queue' : 'Too late: Claude already picked it up');
                      },
              ),
        if (banner != null) Padding(padding: const EdgeInsets.only(bottom: 8), child: banner),
        if (_canChat && !_locked)
          Composer(
            draftKey: 'claude.$sid',
            label: 'Message Claude Code',
            hint: !_managed
                ? 'Message Claude Code… (starts the session on this server)'
                : _busy
                ? 'Claude is working. Type to queue a message…'
                : 'Message Claude Code…',
            note: !app.online
                ? 'Reconnecting to the server…'
                : _managed
                ? '${claudeModes[_live['mode']] ?? _live['mode']} mode · runs in ${d['project_label']}'
                : 'Resumes this session in ${d['project_label']} · ${claudeModes[_mode]} mode',
            noteIcon: _managed ? 'terminal' : 'info',
            chosen: [
              for (final a in _pics)
                (
                  name: a.name,
                  icon: 'image',
                  pending: a.handle == null,
                  size: null,
                  remove: () => setState(() => _pics.remove(a)),
                ),
            ],
            types: const ['png', 'jpg', 'jpeg', 'gif', 'webp'],
            typesLabel: 'images (PNG, JPEG, GIF, WebP)',
            attachTip: 'Attach image',
            onAttach: _attach,
            onSend: _send,
            onStop: () => attempt(() async {
              await _app.cc('cc.interrupt', {'sid': sid});
              toast('Stopping…');
            }),
            running: _busy && mine,
            canStop: _busy && mine,
            blocked: !app.online || _sending,
            nowTip: 'Send now (Ctrl+Shift+Enter): Claude takes this into its current work right away instead of queueing it',
            stopTip: 'Stop this turn (Esc)',
          ),
      ],
    );
  }

  void _sayNow(Json r) => switch (r['send_now']) {
    'stopped' || 'delivering' => toast('Sent now: Claude is taking it into its current work', 'ok'),
    'nothing_waiting' => toast('Claude had already picked it up'),
    'idle' => toast('Claude was idle, so it was sent normally'),
    _ => toast('Sent now'),
  };

  Future<void> _attach(String name, Uint8List data) async {
    if (data.length > 5 * 1024 * 1024) throw ApiException('Images up to 5 MB');
    final a = _Pic(name);
    setState(() => _pics.add(a));
    try {
      final j = await _app.api.post('/api/claude/live/stage', {'filename': name, 'data_b64': base64Encode(data)});
      a.handle = asText(j['handle']);
    } catch (_) {
      _pics.remove(a);
      rethrow;
    } finally {
      _redraw();
    }
  }

  Future<bool> _send(String text, bool now) async {
    if (_sending) return false;
    final pics = _pics.where((a) => a.handle != null).toList(), queued = _busy, steer = now && queued;
    final o = _Sent(
      text,
      pics.length,
      steer
          ? 'steered'
          : queued
          ? 'queued'
          : _managed
          ? 'sending'
          : 'starting',
      steered: steer,
    );
    if (!queued || steer) _sent.add(o);
    _pics.removeWhere(pics.contains);
    _sending = true;
    _redraw();
    _thread.currentState?.toEnd();
    var ok = true;
    try {
      final r = await _app.cc(steer ? 'cc.send_now' : 'cc.send', {
        'sid': sid,
        'text': text,
        'images': [for (final a in pics) a.handle],
        'mode': _mode,
      }, const Duration(minutes: 2));
      if (steer) _sayNow(r);
      o.uuid = r['uuid'] as String?;
      if (r['send_now'] == 'idle') o.steered = false;
      o.state = o.steered
          ? 'steered'
          : r['queued'] == true
          ? 'queued'
          : 'sent';
      if ((r['queued'] == true && !o.steered) || _items.containsKey('${o.uuid}:0')) _sent.remove(o);
    } on ApiException catch (e) {
      _sent.remove(o);
      _pics.addAll(pics);
      ok = false;
      unawaited(_explain(e));
    }
    _sending = false;
    _redraw();
    return ok;
  }

  Future<void> _explain(ApiException e) async {
    final live = asMaps(e.data['live']);
    if (e.data['code'] == 'locked') return toast(e.message, 'err');
    if (e.data['code'] != 'capacity' || live.isEmpty || !mounted) return toast('Not sent: ${e.message}', 'err');
    final stopped = <Object?>{};
    await showBox<void>(
      context,
      (box) => StatefulBuilder(
        builder: (context, set) => DialogFrame(
          title: 'Too many live sessions',
          buttons: [Btn('OK', kind: Kind.primary, onTap: () => Navigator.pop(box))],
          body: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Text(e.message),
              for (final s in live)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Row(
                    children: [
                      Dot(s['busy'] == true ? 'green pulse' : 'green'),
                      const SizedBox(width: 8),
                      Expanded(
                        child: Text(
                          '${claudeSessions.find(asText(s['sid']))?['title'] ?? s['title'] ?? s['sid']}  ${shortPath(_app, s['cwd'])}',
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      if (stopped.contains(s['sid']))
                        const Tag('stopped')
                      else
                        Btn(
                          'Stop',
                          icon: 'stop',
                          kind: Kind.danger,
                          sm: true,
                          onTap: () => attempt(() async {
                            await _app.cc('cc.stop', {'sid': s['sid']});
                            toast('Stopped', 'ok');
                            set(() => stopped.add(s['sid']));
                          }),
                        ),
                    ],
                  ),
                ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _takeOver() async {
    if (!await confirm(
      context,
      title: 'Drive this session from here?',
      text:
          'The other tab or device becomes read-only for this session. Only one place can send messages and '
          'answer approvals at a time.',
      yes: 'Take over',
      icon: 'keyboard',
    )) {
      return;
    }
    await attempt(() async {
      _setLive(asMap((await _app.cc('cc.claim', {'sid': sid}))['state']));
      toast('You are driving this session now', 'ok');
    });
  }

  Future<void> _stopProcess() async {
    if (!await confirm(
      context,
      title: 'Stop Claude Code for this session?',
      text:
          'The process on the server stops (and Remote Control with it). The conversation is saved; send a message '
          'any time to continue it.',
      yes: 'Stop process',
      danger: true,
      icon: 'stop',
    )) {
      return;
    }
    await attempt(() async {
      await _app.cc('cc.stop', {'sid': sid});
      toast('Stopped', 'ok');
    });
  }

  Future<void> _toggleRemote(bool on) async {
    final idle = asInt(_app.claudeLimits['idle_timeout']) ?? 600;
    if (on &&
        !await confirm(
          context,
          title: 'Turn on Remote Control?',
          yes: 'Turn on',
          icon: 'external',
          text:
              'Remote Control registers this session with your Claude account so you can continue it from '
              'claude.ai/code or the Claude app (for example on your phone). Claude keeps running here, on this '
              'server, with the same permission mode; approvals can then also be answered there.\n\n'
              'It stays on while this session’s process runs. A session stops after ${idle ~/ 60} idle minutes '
              '(60 while Remote Control is on), which also ends Remote Control.'
              '${_managed ? '' : '\n\nThis starts the session on the server first.'}',
        )) {
      return;
    }
    try {
      await _app.cc('cc.remote', {'sid': sid, 'enabled': on, 'confirm': true, 'mode': _mode});
      toast(on ? 'Remote Control is on' : 'Remote Control is off', 'ok');
    } on ApiException catch (e) {
      await _explain(e);
    }
  }

  // ------------------------------------------------------------------------------------------ sub-agents

  void _refreshSubsNow() => _refreshSubs(now: true);

  void _refreshSubs({bool now = false}) {
    _subsSoon?.cancel();
    _subsSoon = Timer(Duration(seconds: now ? 0 : 4), () async {
      try {
        _subs = asMaps((await _app.api.get('/api/claude/subagents', {'id': sid}))['subagents']);
      } on ApiException {
        if (mounted && (_drawer || _count.$2 > 0)) _refreshSubs(); // it asks on until it knows
        return;
      }
      _redraw();
      if (mounted && (_drawer || _count.$2 > 0)) _refreshSubs();
    });
  }

  Future<void> _openSubs({Object? focus}) async {
    _drawer = true;
    _refreshSubs(now: true);
    var showHidden = false;
    await showDrawer(
      context,
      title: 'Sub-agents',
      icon: 'layers',
      body: (box) => StatefulBuilder(
        builder: (box, set) => ValueListenableBuilder(
          valueListenable: _changed,
          builder: (box, _, _) {
            final app = box.app, by = {for (final t in _tasks) t['tool_use_id'] ?? t['task_id']: t};
            final ids = {for (final s in _subs) ?s['tool_use_id']};
            final rows = <Json>[
              for (final t in _tasks)
                if (!ids.contains(t['tool_use_id']))
                  {
                    'tool_use_id': t['tool_use_id'], 'description': t['description'], 'status': t['status'],
                    'type': t['subagent_type'] ?? t['task_type'], 'live': t, 'first_at': t['started_at'], //
                  },
              for (final s in _subs) {...s, 'live': by[s['tool_use_id']]},
            ];
            bool hid(Json x) => x['agent_id'] != null && app.marked('hidden', 'claude:$sid:${x['agent_id']}');
            bool focused(Json x) => focus != null && x['tool_use_id'] == focus;
            final n = rows.where(hid).length;
            if (rows.isEmpty) {
              return const Empty(
                'layers',
                'No sub-agents',
                'When Claude delegates work (the Task / Agent tool), the helpers show up here with their status, type, start time and token use.',
              );
            }
            return ListView(
              padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
              children: [
                for (final x in [...rows.where(focused), ...rows.where((x) => !focused(x))])
                  if (showHidden || !hid(x) || focused(x))
                    ClaudeSubCard(
                      key: ValueKey(x['agent_id'] ?? x['tool_use_id']),
                      sid: sid,
                      info: x,
                      focus: focused(x),
                      onOpen: () => Navigator.pop(box),
                      onStop: _mine && asMap(x['live'])['status'] == 'running'
                          ? () => _stopTask(box, asMap(x['live']))
                          : null,
                    ),
                if (n > 0)
                  Btn(
                    showHidden ? 'Hide hidden' : 'Show $n hidden',
                    kind: Kind.ghost,
                    sm: true,
                    onTap: () => set(() => showHidden = !showHidden),
                  ),
              ],
            );
          },
        ),
      ),
    );
    _drawer = false;
  }

  Future<void> _stopTask(BuildContext box, Json t) async {
    if (!await confirm(
      box,
      title: 'Stop this sub-agent?',
      text:
          '“${t['description'] ?? t['subagent_type'] ?? 'Sub-agent'}” stops; Claude gets told it was stopped and '
          'carries on with the main task.',
      yes: 'Stop sub-agent',
      danger: true,
      icon: 'stop',
    )) {
      return;
    }
    await attempt(() async {
      final r = await _app.cc('cc.stop_task', {'sid': sid, 'task_id': t['task_id'], 'confirm': true});
      toast(r['already'] == null ? 'Stopping sub-agent…' : 'It had already ${r['already']}', 'ok');
    });
  }

  // ------------------------------------------------------------------------------------------ admin

  Json get _id => {'id': _data!['id'], 'project': _data!['project'], 'confirm': true};

  Future<void> _toggleHelper() => attempt(() async {
    final d = _data!;
    final r = await _app.api.post('/api/claude/helper', {'id': d['id'], 'helper': d['helper'] != true});
    for (final k in const ['helper', 'helper_source', 'launcher', 'launcher_label']) {
      d[k] = r[k];
    }
    toast(
      r['helper'] == true
          ? 'Marked as a helper agent (launched by ${r['launcher_label']})'
          : 'Marked as yours: it’s back among your own sessions',
      'ok',
    );
    unawaited(claudeSessions.load(_app));
    _redraw();
  });

  Future<void> _rename() async {
    final old = asText(_data!['title']);
    final v = await ask(
      context,
      title: 'Rename Claude Code session',
      yes: 'Review',
      fields: [(name: 'title', label: 'Title', hint: '', help: '', value: old)],
    );
    final t = v?['title']?.trim() ?? '';
    if (t.isEmpty || t == old || !mounted) return;
    if (!await confirm(
      context,
      title: 'Rename this session?',
      text:
          '“$old” → “$t”. Saved the way Claude Code stores titles; a backup goes to the backups folder on the server.',
      yes: 'Rename',
      icon: 'edit',
    )) {
      return;
    }
    if (await attempt(() => _app.api.post('/api/claude/rename', {..._id, 'title': t}))) {
      toast('Renamed', 'ok');
      unawaited(claudeSessions.load(_app));
      unawaited(_load());
    }
  }

  Future<void> _delete() async {
    final d = _data!;
    final typed = await confirmTyped(
      context,
      title: 'Delete this session permanently?',
      yes: 'Delete forever',
      danger: true,
      icon: 'trash',
      require: ['DELETE', asText(d['title'])],
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          KV([
            ('Session', d['title']),
            ('Entries', number(d['total'])),
            ('Sub-agents', asMaps(d['subagents']).length),
            ('Id', d['id']),
          ]),
          const Notice(
            'err',
            'alert',
            'This permanently deletes the transcript and its folder (sub-agents, tool results). It can’t be undone. '
                'Archive instead if you might want it back.',
            margin: EdgeInsets.only(top: 12),
          ),
        ],
      ),
    );
    if (typed == null) return;
    if (await attempt(() => _app.api.post('/api/claude/delete', {..._id, 'confirm_text': typed}))) {
      toast('Deleted', 'ok');
      unawaited(claudeSessions.load(_app));
      if (mounted) context.go('claude');
    }
  }

  Future<void> _move(bool archive) async {
    final d = _data!;
    if (!await confirm(
      context,
      title: archive ? 'Archive this session?' : 'Restore this session?',
      text: archive
          ? 'Moves the transcript (and its folder of sub-agents and tool results, if any) into '
                '~/.claude/archived-projects. Nothing is deleted, and you can restore it any time.'
          : 'Moves the transcript back into ~/.claude/projects so Claude Code lists it again.',
      body: KV([('Session', d['title']), ('Project', d['project']), ('Id', d['id'])]),
      yes: archive ? 'Archive' : 'Restore',
      icon: archive ? 'archive' : 'restore',
    )) {
      return;
    }
    if (await attempt(
      () => _app.api.post('/api/claude/move', {..._id, 'direction': archive ? 'archive' : 'restore'}),
    )) {
      toast(archive ? 'Archived' : 'Restored', 'ok');
      unawaited(claudeSessions.load(_app));
      unawaited(_load());
    }
  }
}

// ---------------------------------------------------------------------------------------------- pieces

Json _decode(Object? s) {
  try {
    return asMap(jsonDecode(asText(s)));
  } on FormatException {
    return {};
  }
}

/// What a tool gets, the way a person reads it: commands as code, edits as a diff, new files as text.
class ToolInput extends StatelessWidget {
  const ToolInput({super.key, required this.name, required this.text, this.truncated = false});
  final String name, text;
  final bool truncated;

  @override
  Widget build(BuildContext context) {
    final a = _decode(text), path = asText(a['file_path']);
    final out = <Widget>[];
    if (name == 'Bash' && asText(a['command']).isNotEmpty) {
      out.addAll([const SmallLabel('Command'), Out(asText(a['command']))]);
      if (asText(a['description']).isNotEmpty) out.add(Faint(asText(a['description'])));
    } else if ((name == 'Edit' || name == 'MultiEdit') && path.isNotEmpty) {
      final edits = a['edits'] is List ? asMaps(a['edits']) : [a];
      String side(String sign, Object? s) => asText(s).split('\n').map((l) => '$sign$l').join('\n');
      final diff = edits.map((e) => '${side('-', e['old_string'])}\n${side('+', e['new_string'])}').join('\n@@\n');
      out.addAll([SmallLabel('Edit', path: path), DiffView(clip(diff, 60000))]);
      if (diff.length > 60000) {
        out.add(
          Row(
            children: [
              Faint('Diff shown up to 60,000 of ${number(diff.length)} characters', size: 11.5),
              CopyBtn(() => diff),
            ],
          ),
        );
      }
    } else if (name == 'Write' && path.isNotEmpty) {
      out.addAll([SmallLabel('Write', path: path), Out(asText(a['content']))]);
    } else {
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          const SmallLabel('Input'),
          Out(text, truncated: truncated),
        ],
      );
    }
    // Everything else in the input, so nothing is approved unseen.
    const shown = {'command', 'description', 'file_path', 'old_string', 'new_string', 'edits', 'content'};
    final rest = {
      for (final e in a.entries)
        if (!shown.contains(e.key)) e.key: e.value,
    };
    if (rest.isNotEmpty) {
      out.addAll([
        const SizedBox(height: 6),
        const SmallLabel('Other parameters'),
        Out(const JsonEncoder.withIndent(' ').convert(rest)),
      ]);
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: out);
  }
}

class _Approval extends StatefulWidget {
  const _Approval({super.key, required this.info, required this.mine, required this.sid});
  final Json info;
  final bool mine;
  final String sid;

  @override
  State<_Approval> createState() => _ApprovalState();
}

class _ApprovalState extends State<_Approval> {
  final _note = TextEditingController();
  bool _busy = false;

  @override
  void dispose() {
    _note.dispose();
    super.dispose();
  }

  Future<void> _respond(bool allow) async {
    final app = context.state;
    setState(() => _busy = true);
    await attempt(
      () => app.cc('cc.respond', {
        'sid': widget.sid, 'request_id': widget.info['id'], 'decision': allow ? 'allow' : 'deny',
        'message': allow ? '' : _note.text.trim(), //
      }),
    );
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal, a = widget.info, input = asText(a['input']);
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      decoration: BoxDecoration(
        color: Color.alphaBlend(p.amber.withValues(alpha: .06), p.bg),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: p.amber.withValues(alpha: .45)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Ico('alert', color: p.amber),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Claude wants to use ${a['tool']}',
                  style: TextStyle(fontWeight: FontWeight.w600, color: p.amber),
                ),
              ),
              Faint('auto-deny ${timeOfDay(a['expires'])}', size: 11.5),
            ],
          ),
          const SizedBox(height: 8),
          if (asText(a['description']).isNotEmpty) ...[Text(asText(a['description'])), const SizedBox(height: 8)],
          if (a['input_truncated'] == true)
            Notice(
              'err',
              'alert',
              'This request is too large to show in full (${number(a['input_size'])} characters; the first '
                  '${number(input.length)} are shown below as raw text). Approving runs ALL of it. Deny unless you are sure.',
              margin: const EdgeInsets.only(bottom: 8),
            ),
          ToolInput(name: asText(a['tool_name']), text: input),
          if (asText(a['blocked_path']).isNotEmpty)
            Padding(padding: const EdgeInsets.only(top: 8), child: Faint('Path: ${a['blocked_path']}')),
          if (asText(a['reason']).isNotEmpty)
            Fold(
              margin: const EdgeInsets.only(top: 8),
              summary: const [Text('Why Claude asks')],
              body: (_) => Padding(
                padding: const EdgeInsets.fromLTRB(18, 4, 0, 0),
                child: Text(asText(a['reason']), style: const TextStyle(fontSize: 12.5)),
              ),
            ),
          const SizedBox(height: 8),
          if (!widget.mine)
            const Faint('Waiting for the tab that drives this session.', size: 13)
          else
            Wrap(
              spacing: 6,
              runSpacing: 6,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Btn('Approve', icon: 'check', kind: Kind.primary, sm: true, onTap: _busy ? null : () => _respond(true)),
                Btn('Deny', icon: 'x', kind: Kind.danger, sm: true, onTap: _busy ? null : () => _respond(false)),
                SizedBox(
                  width: 300,
                  child: Field(
                    controller: _note,
                    label: 'Note to Claude',
                    hint: 'Optional note to Claude when denying',
                    onSubmitted: (_) => _respond(false),
                  ),
                ),
              ],
            ),
        ],
      ),
    );
  }
}

class _Todos extends StatelessWidget {
  const _Todos(this.text);
  final String text;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, all = asMaps(_decode(text)['todos']);
    final done = all.where((t) => t['status'] == 'completed').length;
    return Container(
      margin: const EdgeInsets.symmetric(vertical: 6),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: p.panel,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: p.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Ico('check', size: 14, color: p.muted),
              const SizedBox(width: 6),
              Text(
                'Plan · $done/${all.length} done',
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: p.muted),
              ),
            ],
          ),
          for (final t in all.take(40))
            () {
              final s = t['status'], now = s == 'in_progress';
              return Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    SizedBox(
                      width: 20,
                      child: Text(
                        s == 'completed'
                            ? '✓'
                            : now
                            ? '▸'
                            : '○',
                        style: TextStyle(fontSize: 12.5, color: s == 'completed' ? p.green : p.accentFg),
                      ),
                    ),
                    Expanded(
                      child: Text(
                        asText(now && t['activeForm'] != null ? t['activeForm'] : t['content']),
                        style: TextStyle(
                          fontSize: 13,
                          color: s == 'completed'
                              ? p.faint
                              : now
                              ? p.text
                              : p.text2,
                          decoration: s == 'completed' ? TextDecoration.lineThrough : null,
                        ),
                      ),
                    ),
                  ],
                ),
              );
            }(),
        ],
      ),
    );
  }
}

class ClaudeSubCard extends StatelessWidget {
  const ClaudeSubCard({
    super.key,
    required this.sid,
    required this.info,
    this.inline = false,
    this.focus = false,
    this.onStop,
    this.onOpen,
  });
  final String sid;
  final Json info;
  final bool inline, focus;
  final VoidCallback? onStop, onOpen;

  @override
  Widget build(BuildContext context) {
    final app = context.app, x = info, live = asMap(x['live']), ls = live['status'];
    final status = asText(ls == 'running' || (ls != null && x['status'] == 'running') ? ls : x['status']);
    final agent = x['agent_id'] as String?, key = 'claude:$sid:$agent', hidden = app.marked('hidden', key);
    final n = asInt(x['messages']) ?? 0,
        tokens = live['total_tokens'] ?? x['tokens'],
        tools = asInt(live['tool_uses']) ?? 0;
    final goal = asText(x['goal']), summary = asText(x['summary'] ?? live['summary']), run = status == 'running';
    return SubCard(
      focus: focus,
      dot: switch (status) {
        'running' => 'green pulse',
        'failed' => 'red',
        'stopped' || 'killed' => 'amber',
        _ => 'green',
      },
      title: asText(x['description'] ?? agent ?? 'Sub-agent'),
      head: [
        Tag(status.isEmpty ? '?' : status, tone: _ClaudePaneState._tone(status)),
        Tag(asText(x['type'] ?? 'agent')),
        if (x['background'] == true) const Tag('background'),
        Faint(
          [
            if (n > 0) '${number(n)} msgs',
            if (tokens is num && tokens > 0) '${compact(tokens)} tokens',
            if (tools > 0) '$tools tools',
            if (run && live['last_tool'] != null) 'last ${live['last_tool']}',
            'started ${x['first_at'] != null
                ? fullStamp(x['first_at'])
                : x['mtime'] != null
                ? timeShort(x['mtime'])
                : '—'}',
          ].join(' · '),
          size: 11.5,
        ),
      ],
      actions: [
        if (!inline && agent != null)
          Btn(
            'Open transcript',
            icon: 'eye',
            sm: true,
            onTap: () {
              onOpen?.call();
              app.router.go('claude/$sid/$agent');
            },
          ),
        if (onStop != null) Btn('Stop', icon: 'stop', kind: Kind.danger, sm: true, onTap: onStop),
        if (!inline && agent != null && !run)
          Btn(
            hidden ? 'Unhide' : 'Hide',
            icon: hidden ? 'eye' : 'archive',
            kind: Kind.ghost,
            sm: true,
            onTap: () => attempt(() => app.mark('hidden', key, !hidden)),
          ),
      ],
      children: [
        if (goal.isNotEmpty)
          Fold(
            open: inline,
            summary: const [Text('Goal / instructions')],
            body: (_) => Padding(padding: const EdgeInsets.only(top: 6), child: Pre(goal, wrap: true, maxHeight: 260)),
          ),
        if (summary.isNotEmpty)
          Fold(
            open: inline,
            summary: [Text(run ? 'Latest' : 'Result')],
            body: (_) => Padding(padding: const EdgeInsets.fromLTRB(18, 6, 0, 0), child: Md(summary)),
          ),
      ],
    );
  }
}
