/// The list of conversations, and which one is open.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'chat_pane.dart';
import 'dialogs.dart';
import 'home_view.dart';
import 'kit.dart';
import 'parts.dart';
import 'scope.dart';

Future<void> startChat(BuildContext context, String profile) async {
  final app = context.state;
  await attempt(() async {
    final id = await app.newChat(profile);
    app.router.go('chats/${enc(profile)}/${enc(id)}');
  }, before: 'Could not start a conversation: ');
}

Future<String?> pickAgent(BuildContext context, String title, List<Agent> agents) => showBox<String>(
  context,
  (context) => DialogFrame(
    title: title,
    buttons: [Btn('Close', kind: Kind.primary, onTap: () => Navigator.pop(context))],
    body: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final a in agents)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Panel(
              radius: 8,
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
              onTap: () => Navigator.pop(context, a.id),
              child: Row(
                children: [
                  AgentAvatar(a.id, sm: true),
                  const SizedBox(width: 8),
                  Text(a.label, style: const TextStyle(fontWeight: FontWeight.w600)),
                ],
              ),
            ),
          ),
      ],
    ),
  ),
);

class ChatsMain extends StatelessWidget {
  const ChatsMain({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, r = app.router, profile = r.part(0), sid = r.part(1);
    if (profile == null) {
      return Empty(
        'chat',
        'Pick a conversation',
        'Each agent’s main conversation is at the top of the list. When it belongs to a chat app, what you send here '
            'goes into that same conversation.',
        action: Wrap(
          spacing: 8,
          runSpacing: 8,
          alignment: WrapAlignment.center,
          children: [
            for (final a in app.agents) Btn(a.label, icon: 'bubble', onTap: () => context.go('chats/${enc(a.id)}')),
          ],
        ),
      );
    }
    r.remember();
    final main = sid == null, id = sid ?? app.agent(profile)?.chatId;
    if (id != null) return ChatPane(key: ValueKey('$profile/$id'), profile: profile, sid: id, main: main);
    if (app.boot == null) return const PaneScroll(children: [SkeletonList(n: 3)]);
    return Empty(
      'bubble',
      'No conversation with ${app.labelOf(profile)} yet',
      'Start one here, or message this agent in its chat app and it appears here by itself.',
      action: Wrap(
        spacing: 8,
        runSpacing: 8,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          Btn('Start a conversation', icon: 'chat', kind: Kind.primary, onTap: () => startChat(context, profile)),
          TalkButton(profile),
        ],
      ),
    );
  }
}

class ChatsList extends StatefulWidget {
  const ChatsList({super.key});

  @override
  State<ChatsList> createState() => _ChatsListState();
}

class _ChatsListState extends State<ChatsList> with Every {
  late final AppState _app = context.state;
  String _q = '';
  bool _hidden = false;
  List<Session>? _all;

  T _get<T>(String k, T other) => _app.prefs.get(k, other);
  void _set(String k, Object? v) => setState(() {
    _app.prefs.set(k, v);
  });

  @override
  void initState() {
    super.initState();
    unawaited(_app.loadSessions());
    every(const Duration(seconds: 30), () => _load());
  }

  Future<void> _load({bool manual = false}) async {
    if (_hidden) {
      try {
        final j = await _app.api.get('/api/hermes/sessions', {'profile': 'all', 'include_hidden': '1'});
        if (mounted && _hidden) setState(() => _all = asMaps(j['sessions']).map(Session.from).toList());
      } on ApiException catch (e) {
        if (manual) toast(e.message, 'err');
      }
    } else {
      await _app.loadSessions();
    }
    if (manual) toast('Sessions refreshed');
  }

  Future<void> _new() async {
    final agents = _app.agents;
    if (agents.length < 2) return startChat(context, agents.firstOrNull?.id ?? 'default');
    final id = await pickAgent(context, 'New conversation with…', agents);
    if (id != null && mounted) await startChat(context, id);
  }

  String _key(Session s) => '${s.profile}:${s.id}';
  String? _parent(Session s) => s.raw['parent_session_id'] as String?;
  bool _archived(Session s) =>
      _app.marked('archived', 'hermes:${_key(s)}') || s.raw['archived'] == 1 || s.raw['archived'] == true;

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal;
    final profile = _get('chats.profile', 'all'), runs = _get('chats.showRuns', false);
    final all = _hidden ? _all ?? app.sessions : app.sessions;
    final byKey = {for (final s in all) _key(s): s};
    bool machine(Session s, [int depth = 0]) {
      if (s.machine || s.source == 'cron' || s.source == 'oneshot') return true;
      final up = byKey['${s.profile}:${_parent(s)}'];
      return up != null && depth < 8 && machine(up, depth + 1);
    }

    final visible = runs ? all : all.where((s) => !machine(s)).toList();
    final sources = {for (final s in visible) s.source}.toList()..sort();
    final plat = sources.contains(_get('chats.platform', 'all')) ? _get('chats.platform', 'all') : 'all';
    final q = _q.toLowerCase(), sel = _selected(app);
    var rows = visible
        .where(
          (s) =>
              (profile == 'all' || s.profile == profile) &&
              (plat == 'all' || s.source == plat) &&
              (q.isEmpty || '${s.title} ${s.preview} ${s.id} ${s.source}'.toLowerCase().contains(q)),
        )
        .toList();
    final present = {for (final s in rows) _key(s)};
    final kids = <String, List<Session>>{};
    rows = rows.where((s) {
      final up = '${s.profile}:${_parent(s)}';
      if (s.source != 'subagent' || _archived(s) || _parent(s) == null || !present.contains(up)) return true;
      kids.putIfAbsent(up, () => []).add(s);
      return false;
    }).toList();
    final live = {
      for (final s in all)
        if (s.pinned) s.profile: s,
    };
    rows = rows.where((s) => !s.pinned).toList();
    bool pin(Session s) => app.marked('pins', 'hermes:${_key(s)}');
    final archived = rows.where(_archived).toList(), normal = rows.where((s) => !_archived(s)).toList();
    final groups = <String, List<Session>>{
      'Pinned': normal.where(pin).toList(),
      'Today': [], 'Yesterday': [], 'This week': [], 'Older': [], //
    };
    for (final s in normal.where((s) => !pin(s))) {
      groups[dayBucket(s.lastAt)]!.add(s);
    }

    final list = <Widget>[], addresses = <String>[];
    void item(Session s) {
      addresses.add('chats/${enc(s.profile)}/${enc(s.id)}');
      list.add(_item(app, s, sel, profile == 'all', byKey));
      final k = kids[_key(s)];
      if (k != null) list.add(_subs(app, s, k, sel));
    }

    _agents(app, list, addresses, profile, q, sel, live, kids);
    for (final MapEntry(key: name, value: g) in groups.entries) {
      if (g.isEmpty) continue;
      list.add(GroupLabel(name, count: g.length));
      g.forEach(item);
    }
    if (archived.isNotEmpty) {
      final open = _get('chats.open.Archived', false);
      list.add(
        GroupLabel(
          'Archived',
          count: archived.length,
          extra: IconBtn(
            open ? 'chevDown' : 'chev',
            open ? 'Collapse' : 'Expand',
            sm: true,
            onTap: () => _set('chats.open.Archived', !open),
          ),
        ),
      );
      if (open) archived.forEach(item);
    }
    if (rows.isEmpty && live.isEmpty && app.sessionsLoaded) {
      list.add(
        Padding(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 30),
          child: Text(
            q.isEmpty ? 'No sessions for this filter.' : 'No sessions match your search.',
            textAlign: TextAlign.center,
            style: TextStyle(fontSize: 13, color: p.muted),
          ),
        ),
      );
    }
    listRows = addresses;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ListHead(
          'Chats',
          actions: [
            IconBtn('plus', 'New conversation', sm: true, onTap: app.canWrite ? _new : null),
            IconBtn('refresh', 'Refresh', sm: true, onTap: () => _load(manual: true)),
          ],
          children: [
            SearchBox(
              'Search sessions',
              focus: listSearch,
              slash: !context.phone,
              onChanged: (v) => setState(() => _q = v.trim()),
            ),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: [
                ChipBtn('All', on: profile == 'all', onTap: () => _set('chats.profile', 'all')),
                for (final a in app.profiles)
                  ChipBtn(a.label, on: profile == a.id, onTap: () => _set('chats.profile', a.id)),
                Select(
                  chip: true,
                  label: 'Platform filter',
                  value: plat,
                  options: [('all', 'All platforms'), for (final s in sources) (s, app.platformLabel(s))],
                  onChanged: (v) => _set('chats.platform', v),
                ),
                ChipBtn(
                  'Show scheduled runs',
                  icon: 'calendar',
                  on: runs,
                  tip: 'Scheduled (cron) and one-shot runs normally live under Cron. Show them in this list too.',
                  onTap: () => _set('chats.showRuns', !runs),
                ),
              ],
            ),
          ],
        ),
        Expanded(
          child: !app.sessionsLoaded
              ? const SingleChildScrollView(child: SkeletonList(n: 8))
              : ListView(
                  padding: const EdgeInsets.fromLTRB(8, 6, 8, 18),
                  children: [
                    ...list,
                    const SizedBox(height: 14),
                    Center(
                      child: Btn(
                        _hidden ? 'Hide hidden sessions' : 'Show hidden sessions',
                        icon: 'eye',
                        kind: Kind.ghost,
                        sm: true,
                        onTap: () {
                          setState(() => _hidden = !_hidden);
                          unawaited(_load());
                        },
                      ),
                    ),
                  ],
                ),
        ),
      ],
    );
  }

  String? _selected(AppState app) {
    final p = app.router.part(0);
    return p == null ? null : '$p:${app.router.part(1) ?? app.agent(p)?.chatId ?? ''}';
  }

  void _agents(
    AppState app,
    List<Widget> list,
    List<String> addresses,
    String profile,
    String q,
    String? sel,
    Map<String, Session> live,
    Map<String, List<Session>> kids,
  ) {
    final p = context.pal;
    final agents = app.agents.where((a) {
      if (profile != 'all' && profile != a.id) return false;
      final r = live[a.id];
      return q.isEmpty || '${a.label} ${r?.title} ${r?.lastMessage} ${r?.preview} live'.toLowerCase().contains(q);
    }).toList();
    if (agents.isEmpty) return;
    final open = _get('chats.liveOpen', true) || q.isNotEmpty;
    final busy = agents.where(app.busy).length;
    list.add(
      Tap(
        onTap: () => _set('chats.liveOpen', !open),
        builder: (context, hover) {
          final c = hover ? p.text2 : p.faint;
          return Padding(
            padding: const EdgeInsets.fromLTRB(8, 12, 8, 6),
            child: Row(
              children: [
                Ico(open ? 'chevDown' : 'chev', size: 14, color: c),
                const SizedBox(width: 8),
                Text(
                  'LIVE AGENT SESSIONS',
                  style: TextStyle(fontSize: 11, letterSpacing: .88, fontWeight: FontWeight.w600, color: c),
                ),
                const SizedBox(width: 8),
                Text(
                  '${agents.length}',
                  style: TextStyle(fontSize: 11, fontWeight: FontWeight.w500, color: c),
                ),
                if (busy > 0) ...[const SizedBox(width: 8), Tag('$busy working', tone: 'running')],
              ],
            ),
          );
        },
      ),
    );
    if (open) {
      for (final a in agents) {
        final r = live[a.id];
        addresses.add('chats/${enc(a.id)}');
        list.add(_card(app, a, r, sel));
        final k = r == null ? null : kids[_key(r)];
        if (k != null) list.add(_subs(app, r!, k, sel));
      }
    }
    list.add(
      Container(
        margin: const EdgeInsets.only(top: 6, bottom: 4),
        decoration: BoxDecoration(
          border: Border(bottom: BorderSide(color: p.border)),
        ),
      ),
    );
  }

  Widget _card(AppState app, Agent a, Session? r, String? sel) {
    final p = context.pal, busy = app.busy(a), selected = sel == '${a.id}:${a.chatId ?? ''}';
    final gw = app.chatApp(a.id);
    final online = app.agentUp(a.id) && (gw.isEmpty || gw['state'] == 'connected');
    final last = toDate(r?.lastAt ?? a.chat['last_activity_at'] ?? a.chat['started_at']);
    final unread = !selected && app.unread(r);
    final n = a.chat['message_count'];
    final text = r != null && r.lastMessage.isNotEmpty
        ? '${r.lastMessageMine ? 'You: ' : ''}${r.lastMessage}'
        : r != null && r.title.isNotEmpty
        ? r.title
        : a.chatId == null
        ? 'No conversation yet. Say hello.'
        : a.chatTitle ?? (n is num && n > 0 ? '$n messages' : 'New conversation');
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 2),
      child: Tap(
        onTap: () => context.go('chats/${enc(a.id)}'),
        selected: selected,
        radius: 11,
        builder: (context, hover) => Container(
          padding: const EdgeInsets.all(10),
          decoration: BoxDecoration(
            color: selected
                ? p.active
                : hover
                ? p.hover
                : null,
            borderRadius: BorderRadius.circular(11),
            border: Border.all(color: selected ? p.border2 : Colors.transparent),
          ),
          child: Row(
            children: [
              AgentAvatar(
                a.id,
                dot: busy
                    ? 'accent pulse'
                    : online
                    ? 'green'
                    : 'amber',
              ),
              const SizedBox(width: 11),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: Row(
                            children: [
                              Flexible(
                                child: Text(
                                  a.label,
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600),
                                ),
                              ),
                              if (a.chatId != null) ...[
                                const SizedBox(width: 7),
                                Ico('bubble', size: 13, color: p.chatapp),
                              ],
                              if (unread) ...[const SizedBox(width: 9), const Dot('accent')],
                            ],
                          ),
                        ),
                        const SizedBox(width: 8),
                        ConstrainedBox(
                          constraints: const BoxConstraints(
                            maxWidth: 80,
                          ), // "Dec 31, 2026" must leave room for the rest
                          child: FittedBox(fit: BoxFit.scaleDown, child: Faint(timeShort(last), size: 11.5)),
                        ),
                      ],
                    ),
                    const SizedBox(height: 2),
                    Text(
                      text,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 12,
                        color: unread ? p.text2 : p.muted,
                        fontWeight: unread ? FontWeight.w600 : null,
                      ),
                    ),
                  ],
                ),
              ),
              const SizedBox(width: 11),
              TalkButton(a.id, small: true, soft: true, label: 'Live'),
            ],
          ),
        ),
      ),
    );
  }

  Widget _item(AppState app, Session s, String? sel, bool showProfile, Map<String, Session> byKey) {
    final key = 'hermes:${_key(s)}', pinned = app.marked('pins', key), arch = _archived(s);
    final job = asMap(s.raw['cron_job']), model = asText(s.raw['model']);
    final up = byKey['${s.profile}:${_parent(s)}'];
    return Item(
      lead: Dot(
        s.running
            ? 'accent pulse'
            : _archived(s) || s.ended
            ? 'grey'
            : s.raw['live'] == true
            ? 'green'
            : 'amber',
      ),
      title: s.title.isNotEmpty
          ? s.title
          : s.preview.isNotEmpty
          ? s.preview
          : s.messageCount > 0
          ? 'Untitled session'
          : 'Empty session',
      when: timeShort(s.lastAt),
      selected: sel == _key(s),
      onTap: () => context.go('chats/${enc(s.profile)}/${enc(s.id)}'),
      meta: [
        Tag(
          app.platformLabel(s.source),
          tone: s.raw['chat_platform'] == true
              ? 'chatapp'
              : s.source == 'cron'
              ? 'cron'
              : null,
        ),
        if (showProfile) Tag(app.labelOf(s.profile)),
        if (job.isNotEmpty) Ell('run of ${job['name']}'),
        if (s.source == 'subagent' && _parent(s) != null)
          Ell('↳ of ${up == null || up.title.isEmpty ? 'parent conversation' : up.title}'),
        Ell('${number(s.messageCount)} msgs${model.isEmpty ? '' : ' · $model'}'),
      ],
      actions: [
        IconBtn(
          'pin',
          pinned ? 'Unpin' : 'Pin',
          sm: true,
          on: pinned,
          onTap: () => attempt(() => app.mark('pins', key, !pinned)),
        ),
        IconBtn(
          arch ? 'restore' : 'archive',
          arch ? 'Unarchive' : 'Archive',
          sm: true,
          onTap: () => attempt(
            () => s.raw['archived'] == 1 || s.raw['archived'] == true
                ? app.unarchive(s.profile, s.id)
                : app.mark('archived', key, !arch),
          ),
        ),
      ],
    );
  }

  Widget _subs(AppState app, Session parent, List<Session> kids, String? sel) {
    final key = 'chats.subs.${_key(parent)}', showHidden = _get('$key.hidden', false);
    bool hid(Session s) => app.marked('hidden', 'hermes:${_key(s)}');
    final n = kids.where(hid).length, live = kids.where((s) => !s.ended).length;
    final open = _get(key, false) || kids.any((s) => sel == _key(s));
    final show = kids.where((s) => showHidden || !hid(s)).toList()
      ..sort((a, b) => (b.lastAt ?? DateTime(0)).compareTo(a.lastAt ?? DateTime(0)));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(30, 0, 0, 4),
          child: Btn(
            '${kids.length} sub-agent${kids.length > 1 ? 's' : ''}',
            icon: open ? 'chevDown' : 'chev',
            kind: Kind.ghost,
            sm: true,
            onTap: () => _set(key, !open),
            trailing: live > 0
                ? Tag('$live running', tone: 'running')
                : n > 0
                ? Faint('· $n hidden')
                : null,
          ),
        ),
        if (open)
          Container(
            margin: const EdgeInsets.fromLTRB(22, 0, 0, 4),
            padding: const EdgeInsets.only(left: 8),
            decoration: BoxDecoration(
              border: Border(left: BorderSide(color: context.pal.border)),
            ),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                for (final s in show)
                  Item(
                    dense: true,
                    lead: Dot(s.ended ? 'grey' : 'green pulse'),
                    title: (s.title.isEmpty ? 'Sub-agent' : s.title)
                        .replaceFirst(RegExp(r'^Subagent:\s*'), '')
                        .replaceFirst(RegExp(r'^NAME:\s*', caseSensitive: false), ''),
                    when: timeShort(s.lastAt),
                    selected: sel == _key(s),
                    onTap: () => context.go('chats/${enc(s.profile)}/${enc(s.id)}'),
                    meta: [
                      Tag(!s.ended ? 'running' : asText(s.raw['end_reason'] ?? 'ended').replaceAll('_', ' ')),
                      Ell('${number(s.messageCount)} msgs'),
                    ],
                    actions: [
                      if (s.ended)
                        IconBtn(
                          hid(s) ? 'eye' : 'archive',
                          hid(s) ? 'Unhide' : 'Hide',
                          sm: true,
                          onTap: () => attempt(() => app.mark('hidden', 'hermes:${_key(s)}', !hid(s))),
                        ),
                    ],
                  ),
                if (n > 0)
                  Btn(
                    showHidden ? 'Hide hidden' : 'Show $n hidden',
                    kind: Kind.ghost,
                    sm: true,
                    onTap: () => _set('$key.hidden', !showHidden),
                  ),
              ],
            ),
          ),
      ],
    );
  }
}
