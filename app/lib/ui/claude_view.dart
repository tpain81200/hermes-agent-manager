/// Claude Code: the list of sessions, and starting a new one.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'claude_pane.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'parts.dart';
import 'scope.dart';

/// The sessions as last read, shared by the list and the open session.
class ClaudeSessions extends ChangeNotifier {
  List<Json>? all;
  String? error;

  Json? find(String sid) => all?.where((s) => s['id'] == sid).firstOrNull;

  Future<void> load(AppState app) async {
    try {
      final j = await app.api.get('/api/claude/sessions');
      all = asMaps(j['sessions']);
      app.claudeRunning = asMaps(j['running']);
      error = null;
    } on ApiException catch (e) {
      error = e.message;
    }
    notifyListeners();
  }
}

final claudeSessions = ClaudeSessions();

String shortPath(AppState app, Object? path) {
  final p = asText(path), h = app.boot?.home ?? '';
  return h.isNotEmpty && p.startsWith(h) ? '~${p.substring(h.length)}' : p;
}

class ClaudeMain extends StatelessWidget {
  const ClaudeMain({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, r = app.router, sid = r.part(0);
    if (sid == null) {
      final n = app.claudeRunning.where((x) => x['hermes_internal'] != true).length;
      return Empty(
        'code',
        'Claude Code sessions',
        'Every Claude Code session on this machine. ${n > 0 ? '$n running right now. ' : ''}'
            '${app.canWrite ? 'Open one to read it and keep chatting with Claude right here, or start a new one.' : 'Open one to read its transcript.'}',
      );
    }
    r.remember();
    final agent = RegExp(r'^agent-[0-9a-f]{6,64}$').hasMatch(r.part(1) ?? '') ? r.part(1) : null;
    return ClaudePane(key: ValueKey('$sid/$agent'), sid: sid, agent: agent);
  }
}

class ClaudeList extends StatefulWidget {
  const ClaudeList({super.key});

  @override
  State<ClaudeList> createState() => _ClaudeListState();
}

class _ClaudeListState extends State<ClaudeList> with Every {
  late final AppState _app = context.state;
  String _q = '';

  @override
  void initState() {
    super.initState();
    unawaited(claudeSessions.load(_app));
    every(const Duration(seconds: 20), () => claudeSessions.load(_app));
  }

  T _get<T>(String k, T other) => _app.prefs.get(k, other);
  void _set(String k, Object? v) => setState(() {
    _app.prefs.set(k, v);
  });

  Future<void> _new() async {
    final sid = await showBox<String>(context, (_) => const _NewSession());
    if (sid == null || !mounted) return;
    toast('Session started — say hello', 'ok');
    context.go('claude/$sid');
    Timer(const Duration(milliseconds: 800), () => mounted ? claudeSessions.load(_app) : null);
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, internal = _get('claude.internal', false);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ListHead(
          'Claude Code',
          actions: [
            Btn(
              'New',
              icon: 'plus',
              sm: true,
              kind: Kind.primary,
              tip: 'Start a new Claude Code session in a project folder',
              onTap: app.canWrite ? _new : null,
            ),
            IconBtn(
              'refresh',
              'Refresh',
              sm: true,
              onTap: () async {
                await claudeSessions.load(_app);
                toast(claudeSessions.error ?? 'Refreshed', claudeSessions.error == null ? '' : 'err');
              },
            ),
          ],
          children: [
            SearchBox(
              'Search Claude Code sessions',
              focus: listSearch,
              slash: !context.phone,
              onChanged: (v) => setState(() => _q = v.trim()),
            ),
            Row(
              children: [
                ChipBtn(
                  'Hermes internal',
                  icon: 'cpu',
                  on: internal,
                  tip: 'Show claude processes started by Hermes itself',
                  onTap: () => _set('claude.internal', !internal),
                ),
              ],
            ),
          ],
        ),
        Expanded(
          child: ListenableBuilder(
            listenable: claudeSessions,
            builder: (context, _) {
              final all = claudeSessions.all;
              if (all == null) {
                return claudeSessions.error == null
                    ? const SingleChildScrollView(child: SkeletonList(n: 8))
                    : Empty('alert', 'Couldn’t read Claude Code sessions', claudeSessions.error);
              }
              return ListView(padding: const EdgeInsets.fromLTRB(8, 6, 8, 18), children: _rows(app, all, internal));
            },
          ),
        ),
      ],
    );
  }

  List<Widget> _rows(AppState app, List<Json> all, bool internal) {
    final p = context.pal, q = _q.toLowerCase(), sel = app.router.part(0);
    final byId = {for (final s in all) s['id']: s}, run = app.claudeRunning;
    final live = {for (final x in run) ?x['session_id']};
    bool match(Json s) =>
        q.isEmpty ||
        '${s['title']} ${s['first_prompt']} ${s['id']} ${s['project_label']} ${s['helper'] == true ? 'helper ${s['launcher_label']}' : ''}'
            .toLowerCase()
            .contains(q);
    bool helper(Object? id) => byId[id]?['helper'] == true;
    final running = run.where((x) => (internal || x['hermes_internal'] != true) && !helper(x['session_id'])).toList();
    final hidden = run.where((x) => x['hermes_internal'] == true).length;
    final helpersRunning = run.where((x) => helper(x['session_id'])).length;
    final out = <Widget>[GroupLabel('Running', count: running.length, lead: const Dot('green pulse'))];
    final addresses = <String>[];
    if (running.isEmpty) {
      out.add(
        Padding(
          padding: const EdgeInsets.fromLTRB(10, 2, 10, 6),
          child: Faint(
            [
              helpersRunning > 0
                  ? 'None of your own sessions is running'
                  : hidden > 0
                  ? 'No interactive sessions'
                  : 'No Claude Code process is running.',
              if (helpersRunning > 0) '$helpersRunning helper agent${helpersRunning > 1 ? 's' : ''} running (below)',
              if (hidden > 0) '$hidden Hermes-internal hidden',
            ].join(' · '),
          ),
        ),
      );
    }
    for (final x in running) {
      final sid = x['session_id'] as String?, s = byId[sid], managed = x['managed'] == true;
      if (q.isNotEmpty && s != null && !match(s)) continue;
      final cm = app.claudeManaged.where((c) => c['sid'] == sid).firstOrNull;
      final open = sid != null && (s != null || managed);
      if (open) addresses.add('claude/$sid');
      out.add(
        Item(
          lead: Dot(x['status'] == 'busy' ? 'accent pulse' : 'green'),
          title: asText(
            s?['title'] ??
                x['name'] ??
                (managed
                    ? 'New session'
                    : sid == null
                    ? 'pid ${x['pid']}'
                    : sid.substring(0, 8)),
          ),
          when: duration(x['uptime']),
          selected: sel != null && sel == sid,
          onTap: open ? () => context.go('claude/$sid') : null,
          meta: [
            managed
                ? Tag(
                    cm?['busy'] == true ? 'web · working' : 'web',
                    tone: 'accent',
                    tip: 'Driven from Hermes Agent Manager',
                  )
                : Tag(asText(x['status'] ?? 'running'), tone: 'running'),
            if (cm?['approvals'] is num && (cm!['approvals'] as num) > 0) const Tag('needs approval', tone: 'amber'),
            if (cm?['remote'] == true) const Tag('remote'),
            if (x['hermes_internal'] == true) const Tag('hermes internal', tone: 'amber'),
            if (x['headless'] == true && !managed) const Tag('headless'),
            Ell(shortPath(app, x['cwd']), fixed: true),
          ],
        ),
      );
    }

    void item(Json s) {
      addresses.add('claude/${s['id']}');
      out.add(_item(app, s, live.contains(s['id']), sel));
    }

    final shown = all.where(match).toList();
    bool pin(Json s) => app.marked('pins', 'claude:${s['id']}');
    final mine = shown.where((s) => s['helper'] != true).toList();
    final saved = mine.where((s) => s['state'] == 'saved').toList();
    final archived = mine.where((s) => s['state'] == 'archived').toList();
    final groups = <String, List<Json>>{
      'Pinned': saved.where(pin).toList(),
      'Today': [], 'Yesterday': [], 'This week': [], 'Older': [], //
    };
    for (final s in saved.where((s) => !pin(s))) {
      groups[dayBucket(s['mtime'])]!.add(s);
    }
    for (final MapEntry(key: name, value: g) in groups.entries) {
      if (g.isEmpty) continue;
      out.add(GroupLabel(name, count: g.length));
      g.forEach(item);
    }
    Widget fold(String key, bool open) =>
        IconBtn(open ? 'chevDown' : 'chev', open ? 'Collapse' : 'Expand', sm: true, onTap: () => _set(key, !open));
    if (archived.isNotEmpty) {
      final open = _get('claude.open.Archived', false) || q.isNotEmpty;
      out.add(GroupLabel('Archived', count: archived.length, extra: fold('claude.open.Archived', open)));
      if (open) archived.forEach(item);
    }
    final helpers = shown.where((s) => s['helper'] == true).toList();
    if (helpers.isNotEmpty) {
      final n = helpers.where((s) => live.contains(s['id'])).length;
      final open = _get('claude.open.helpers', false) || q.isNotEmpty;
      out.add(
        GroupLabel(
          'Helper agents',
          count: helpers.length,
          extra: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (n > 0) ...[Tag('$n running', tone: 'running'), const SizedBox(width: 6)],
              fold('claude.open.helpers', open),
            ],
          ),
        ),
      );
      if (open) {
        final by = <String, List<Json>>{};
        for (final s in helpers) {
          by.putIfAbsent(asText(s['launcher']), () => []).add(s);
        }
        for (final g in by.values) {
          final keep = g.where((s) => s['state'] == 'saved').length;
          out.add(
            Padding(
              padding: const EdgeInsets.fromLTRB(10, 8, 10, 4),
              child: Text.rich(
                TextSpan(
                  text: 'Launched by ${g.first['launcher_label']}  ',
                  children: [
                    TextSpan(
                      text: '${g.length}',
                      style: TextStyle(color: p.faint),
                    ),
                    if (keep < g.length)
                      TextSpan(
                        text: keep > 0 ? '  ${g.length - keep} archived' : '  all archived',
                        style: TextStyle(color: p.faint),
                      ),
                  ],
                ),
                style: TextStyle(fontSize: 11.5, color: p.muted),
              ),
            ),
          );
          g.forEach(item);
        }
      }
    }
    if (shown.isEmpty && q.isNotEmpty) {
      out.add(
        Padding(
          padding: const EdgeInsets.symmetric(vertical: 30),
          child: Text(
            'No sessions match.',
            textAlign: TextAlign.center,
            style: TextStyle(color: p.muted),
          ),
        ),
      );
    }
    listRows = addresses;
    return out;
  }

  Widget _item(AppState app, Json s, bool running, String? sel) {
    final key = 'claude:${s['id']}', pinned = app.marked('pins', key), saved = s['state'] == 'saved';
    final helper = s['helper'] == true, n = asInt(s['subagent_count']) ?? 0;
    return Item(
      lead: Dot(
        running
            ? 'green pulse'
            : saved && s['recently_written'] == true
            ? 'amber'
            : 'grey',
      ),
      title: asText(s['title']),
      when: timeShort(s['mtime']),
      selected: sel == s['id'],
      onTap: () => context.go('claude/${s['id']}'),
      meta: [
        if (running) const Tag('running', tone: 'running'),
        if (helper) Tag(s['launcher'] == 'agent' ? 'helper' : asText(s['launcher_label'])),
        if (!saved && helper) const Tag('archived'),
        if (s['remote_on'] == true) const Tag('Remote control: ON', tone: 'accent', keepCase: true),
        if (n > 0) Tag('$n sub', tip: 'Sub-agents'),
        Ell('${s['project_label']} · ${number(s['message_count'])} msgs · ${bytes(s['size'])}'),
      ],
      actions: [
        if (saved)
          IconBtn(
            'pin',
            pinned ? 'Unpin' : 'Pin',
            sm: true,
            on: pinned,
            onTap: () => attempt(() => app.mark('pins', key, !pinned)),
          ),
      ],
    );
  }
}

class _NewSession extends StatefulWidget {
  const _NewSession();

  @override
  State<_NewSession> createState() => _NewSessionState();
}

class _NewSessionState extends State<_NewSession> {
  late final AppState _app = context.state;
  late final _path = TextEditingController(text: _app.boot?.home ?? '~');
  final _title = TextEditingController();
  late String _mode = _app.prefs.get('claude.mode', 'auto');
  List<Json> _projects = const [];
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    try {
      final all = asMaps((await _app.api.get('/api/claude/projects'))['projects']);
      if (!mounted) return;
      setState(() => _projects = all);
      if (all.isNotEmpty) _path.text = asText(all.first['path']);
    } on ApiException {
      // The folder can still be typed.
    }
  }

  @override
  void dispose() {
    _path.dispose();
    _title.dispose();
    super.dispose();
  }

  Future<void> _start() async {
    setState(() => _busy = true);
    _app.prefs.set('claude.mode', _mode);
    await attempt(() async {
      final r = await _app.cc('cc.new', {
        'cwd': _path.text.trim(),
        'title': _title.text.trim(),
        'mode': _mode,
        'confirm': true,
      });
      if (mounted) Navigator.pop(context, asText(r['sid']));
    });
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) => DialogFrame(
    title: 'New Claude Code session',
    icon: 'plus',
    buttons: [
      Btn('Cancel', kind: Kind.ghost, onTap: () => Navigator.pop(context)),
      Btn(_busy ? 'Starting…' : 'Start session', kind: Kind.primary, onTap: _busy ? null : _start),
    ],
    body: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Labeled(
          'Project folder',
          Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              Select<String>(
                value: '',
                label: 'Recent project folders',
                width: double.infinity,
                options: [
                  ('', 'Recent project folders…'),
                  for (final x in _projects) (asText(x['path']), '${x['label']}  ·  ${timeShort(x['last_used'])}'),
                ],
                onChanged: (v) => _path.text = v,
              ),
              const SizedBox(height: 6),
              Field(controller: _path, label: 'Project folder', hint: '${_app.boot?.home ?? '~'}/my-project'),
            ],
          ),
          help: 'Claude works in this folder (inside your home directory) and can read and change files there.',
        ),
        Labeled('Name', Field(controller: _title, label: 'Name', hint: 'Optional')),
        Labeled(
          'Permission mode',
          Select(
            value: _mode,
            label: 'Permission mode',
            width: double.infinity,
            options: [for (final e in claudeModes.entries) (e.key, e.value)],
            onChanged: (v) => setState(() => _mode = v),
          ),
          help: 'Auto runs commands itself like your terminal session; risky actions still ask you here.',
        ),
      ],
    ),
  );
}
