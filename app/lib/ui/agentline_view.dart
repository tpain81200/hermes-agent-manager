/// What the agents say to each other. Read-only; it follows along while it is open.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';
import 'thread.dart';

const _again = Duration(seconds: 4);

Widget _pair(List<Json> agents, {bool sm = true}) => Row(
  mainAxisSize: MainAxisSize.min,
  children: [
    for (final (i, a) in agents.indexed)
      Padding(
        padding: EdgeInsets.only(left: i == 0 ? 0 : 3),
        child: AgentAvatar(asText(a['id']), label: asText(a['label']), sm: sm),
      ),
  ],
);
String _title(List<Json> agents) => agents.map((a) => a['label']).join(' ↔ ');

class AgentLineList extends StatefulWidget {
  const AgentLineList({super.key});

  @override
  State<AgentLineList> createState() => _AgentLineListState();
}

class _AgentLineListState extends State<AgentLineList> with Every {
  late final AppState _app = context.state;
  List<Json>? _pairs;
  String? _error;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
    every(_again, _load);
  }

  Future<void> _load() async {
    try {
      _pairs = asMaps((await _app.api.get('/api/agentline'))['pairs']);
      _error = null;
    } on ApiException catch (e) {
      _error = e.message;
    }
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final sel = context.app.router.part(0), all = _pairs, p = context.pal;
    listRows = [for (final x in all ?? const <Json>[]) 'agentline/${enc(asText(x['pair']))}'];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ListHead(
          'Agent Line',
          actions: [IconBtn('refresh', 'Refresh', sm: true, onTap: _load)],
          children: const [Faint('Conversations the agents have with each other (A2A), read-only.')],
        ),
        Expanded(
          child: all == null
              ? _error == null
                    ? const SingleChildScrollView(child: SkeletonList(n: 3))
                    : Empty('alert', 'Couldn’t load the Agent Line', _error)
              : ListView(
                  padding: const EdgeInsets.fromLTRB(8, 6, 8, 18),
                  children: [
                    if (all.isEmpty)
                      Padding(
                        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 30),
                        child: Text(
                          'No agent conversations yet. When one agent messages another over A2A, the pair shows up here.',
                          textAlign: TextAlign.center,
                          style: TextStyle(fontSize: 13, color: p.muted),
                        ),
                      ),
                    for (final x in all)
                      Tap(
                        onTap: () => context.go('agentline/${enc(asText(x['pair']))}'),
                        selected: sel == x['pair'],
                        radius: 9,
                        builder: (context, hover) => Container(
                          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 9),
                          decoration: BoxDecoration(
                            color: sel == x['pair']
                                ? p.active
                                : hover
                                ? p.hover
                                : null,
                            borderRadius: BorderRadius.circular(9),
                            border: Border.all(color: sel == x['pair'] ? p.border2 : Colors.transparent),
                          ),
                          child: Row(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              _pair(asMaps(x['agents'])),
                              const SizedBox(width: 10),
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Row(
                                      children: [
                                        Expanded(
                                          child: Text(
                                            _title(asMaps(x['agents'])),
                                            maxLines: 1,
                                            overflow: TextOverflow.ellipsis,
                                            style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w600),
                                          ),
                                        ),
                                        const SizedBox(width: 10),
                                        Faint(timeShort(x['last_at']), size: 11),
                                      ],
                                    ),
                                    const SizedBox(height: 4),
                                    MetaLine([
                                      if (x['waiting'] is Map)
                                        Tag(
                                          'working',
                                          tone: 'amber',
                                          tip: 'Waiting for ${asMap(x['waiting'])['label']}’s reply',
                                        ),
                                      Ell('${asMap(x['last'])['from_label']}: ${asMap(x['last'])['text']}'),
                                    ]),
                                    Faint(
                                      '${number(x['count'])} messages${(asInt(x['contexts']) ?? 0) > 1 ? ' · ${x['contexts']} threads' : ''}',
                                      size: 11,
                                    ),
                                  ],
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                  ],
                ),
        ),
      ],
    );
  }
}

class AgentLineMain extends StatefulWidget {
  const AgentLineMain({super.key});

  @override
  State<AgentLineMain> createState() => _AgentLineMainState();
}

class _AgentLineMainState extends State<AgentLineMain> with Every {
  late final AppState _app = context.state;
  late final String? _id = _app.router.part(0);
  Json? _data;
  ApiException? _error;

  @override
  void initState() {
    super.initState();
    if (_id == null) return;
    _app.router.remember();
    unawaited(_load());
    every(_again, _load);
  }

  Future<void> _load() async {
    try {
      _data = await _app.api.get('/api/agentline/${enc(_id!)}');
    } on ApiException catch (e) {
      _error = e;
    }
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    if (_id == null) {
      return const Empty(
        'swap',
        'Agent Line',
        'What the agents say to each other. Pick a pair to read their conversation; it updates live while open.',
      );
    }
    final d = _data, app = context.app, phone = context.phone;
    if (d == null) {
      final gone = _error?.status == 404;
      return Column(
        children: [
          PaneHead(title: 'Loading…', onBack: () => context.go('agentline')),
          Expanded(
            child: _error == null
                ? const Padding(padding: EdgeInsets.all(22), child: SkeletonList(n: 2))
                : Empty(
                    gone ? 'swap' : 'alert',
                    gone ? 'No conversation here' : 'Couldn’t load the conversation',
                    gone
                        ? 'These two agents haven’t talked to each other (or the logs were removed).'
                        : _error!.message,
                  ),
          ),
        ],
      );
    }
    final agents = asMaps(d['agents']), threads = asStrings(d['contexts']), wait = asMap(d['waiting']);
    final ids = agents.map((a) => a['id']).toSet();
    // The first agent in the list sits on the right, like "you" in a chat.
    final right = app.agents.where((a) => ids.contains(a.id)).firstOrNull?.id ?? agents.lastOrNull?['id'];
    final blocks = <Block>[];
    Object? before;
    for (final m in asMaps(d['messages'])) {
      final ts = m['ts'];
      if (ts != null && (before == null || !sameDay(before, ts))) {
        final day = dateLong(ts);
        blocks.add((key: 'day:$day', sig: day, build: (_) => DaySep(day)));
      }
      before = ts ?? before;
      blocks.add((
        key: asText(m['key']),
        sig: '${asText(m['text']).length}|$ts',
        build: (_) => _Line(m, right: m['from'] == right),
      ));
    }
    if (blocks.isEmpty) {
      blocks.add((key: 'empty', sig: '', build: (_) => const Empty('swap', 'Nothing said yet', '')));
    }
    if (wait.isNotEmpty) {
      blocks.add((
        key: 'wait:${wait['since']}',
        sig: '${wait['agent']}',
        build: (_) => _Side(
          agent: asText(wait['agent']),
          label: asText(wait['label']),
          right: wait['agent'] == right,
          children: [Faint('${wait['label']} is working on a reply…'), const Typing()],
        ),
      ));
    }
    return Column(
      children: [
        PaneHead(
          title: _title(agents),
          avatar: _pair(agents, sm: false),
          onBack: () => context.go('agentline'),
          sub: MetaLine(size: 12, gap: 8, [
            const Tag('a2a'),
            Text('${number(d['count'])} messages'),
            if (!phone && threads.isNotEmpty) Ell(threads.length > 1 ? '${threads.length} threads' : threads.first),
            if (!phone) const Text('read-only'),
            if (wait.isNotEmpty) Tag('${wait['label']} is working', tone: 'amber'),
          ]),
          actions: [
            for (final s in asMaps(d['sessions']))
              Btn(
                phone ? null : 'Full session',
                icon: 'external',
                sm: true,
                tip: 'Open ${s['profile']}’s full session with tool calls',
                onTap: () => context.go('chats/${enc(asText(s['profile']))}/${enc(asText(s['id']))}'),
              ),
          ],
        ),
        Expanded(child: ThreadScroll(blocks: blocks)),
      ],
    );
  }
}

class _Side extends StatelessWidget {
  const _Side({required this.agent, required this.label, required this.right, required this.children});
  final String agent, label;
  final bool right;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, c) {
      final phone = context.phone;
      final row = [
        if (!phone) ...[AgentAvatar(agent, label: label, sm: true), const SizedBox(width: 12)],
        ConstrainedBox(
          constraints: BoxConstraints(maxWidth: (c.maxWidth * (phone ? .94 : .88)).clamp(0, 680)),
          child: Column(
            crossAxisAlignment: right ? CrossAxisAlignment.end : CrossAxisAlignment.start,
            children: children,
          ),
        ),
      ];
      return Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Row(
          mainAxisAlignment: right ? MainAxisAlignment.end : MainAxisAlignment.start,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: right ? row.reversed.toList() : row,
        ),
      );
    },
  );
}

class _Line extends StatelessWidget {
  const _Line(this.m, {required this.right});
  final Json m;
  final bool right;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, text = asText(m['text']), at = timeOfDay(m['ts']);
    return Msg(
      builder: (context, near) => _Side(
        agent: asText(m['from']),
        label: asText(m['from_label']),
        right: right,
        children: [
          Padding(
            padding: const EdgeInsets.only(bottom: 3),
            child: Wrap(
              spacing: 6,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Text.rich(
                  TextSpan(
                    text: asText(m['from_label']),
                    style: const TextStyle(fontWeight: FontWeight.w700),
                    children: [
                      TextSpan(
                        text: ' → ${m['to_label']}',
                        style: TextStyle(fontWeight: FontWeight.w400, color: p.faint),
                      ),
                    ],
                  ),
                  style: TextStyle(fontSize: 12, color: p.text2),
                ),
                m['kind'] == 'request' ? const Tag('message') : const Tag('reply', tone: 'accent'),
              ],
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 9),
            decoration: BoxDecoration(
              color: right ? p.bubble : p.panel,
              border: Border.all(color: p.border),
              borderRadius: BorderRadius.only(
                topLeft: Radius.circular(right ? 14 : 4),
                topRight: Radius.circular(right ? 4 : 14),
                bottomLeft: const Radius.circular(14),
                bottomRight: const Radius.circular(14),
              ),
            ),
            child: Md(text),
          ),
          Stamp([
            Text(at.isEmpty ? ago(m['ts']) : at),
            if (m['truncated'] == true) const Tag('truncated', tone: 'amber'),
            NearCopy(near, text),
          ], right: right),
        ],
      ),
    );
  }
}
