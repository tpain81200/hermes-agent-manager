import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/models.dart';
import 'chat_page.dart';
import 'common.dart';

/// All conversations. On wide screens the open one is shown beside the list.
class ChatsPage extends StatefulWidget {
  const ChatsPage({super.key});

  @override
  State<ChatsPage> createState() => _ChatsPageState();
}

class _ChatsPageState extends State<ChatsPage> {
  String _query = '', _profile = '';
  (String, String)? _open;

  void _show(BuildContext context, String profile, String id, bool wide) =>
      wide ? setState(() => _open = (profile, id)) : unawaited(openChat(context, profile, id));

  Future<void> _new(BuildContext context, String profile, bool wide) => attempt(context, () async {
        final id = await AppScope.read(context).notifier!.newChat(profile);
        if (context.mounted) _show(context, profile, id, wide);
      });

  @override
  Widget build(BuildContext context) => LayoutBuilder(builder: (context, box) {
        final wide = box.maxWidth >= 860;
        final list = _list(context, wide);
        if (!wide) return list;
        final open = _open;
        return Row(children: [
          SizedBox(width: 340, child: list),
          const VerticalDivider(width: 1),
          Expanded(
            child: open == null
                ? const Hint(Icons.chat_bubble_outline, 'Pick a conversation', 'It opens here.')
                : ChatPage(key: ValueKey(open), profile: open.$1, sessionId: open.$2, embedded: true),
          ),
        ]);
      });

  Widget _list(BuildContext context, bool wide) {
    final app = AppScope.of(context);
    final c = Theme.of(context).colorScheme;
    final q = _query.toLowerCase();
    final rows = app.sessions
        .where((s) =>
            (app.prefs.showRuns || !s.machine) &&
            s.source != 'subagent' &&
            (_profile.isEmpty || s.profile == _profile) &&
            (q.isEmpty || '${s.title} ${s.preview} ${s.lastMessage}'.toLowerCase().contains(q)))
        .toList()
      ..sort((a, b) => a.pinned == b.pinned ? 0 : (a.pinned ? -1 : 1));
    return Column(children: [
      Padding(
        padding: const EdgeInsets.fromLTRB(16, 16, 8, 8),
        child: Row(children: [
          Expanded(
            child: TextField(
              onChanged: (v) => setState(() => _query = v),
              decoration: const InputDecoration(
                  hintText: 'Search conversations', prefixIcon: Icon(Icons.search), isDense: true),
            ),
          ),
          PopupMenuButton<String>(
            tooltip: 'New conversation',
            icon: const Icon(Icons.add_comment_outlined),
            onSelected: (p) => unawaited(_new(context, p, wide)),
            itemBuilder: (_) => [
              for (final a in app.agents) PopupMenuItem(value: a.id, child: Text('New chat with ${a.label}')),
            ],
          ),
        ]),
      ),
      SizedBox(
        height: 44,
        child: ListView(
          scrollDirection: Axis.horizontal,
          padding: const EdgeInsets.symmetric(horizontal: 16),
          children: [
            for (final (id, label) in [('', 'All'), for (final a in app.agents) (a.id, a.label)])
              Padding(
                padding: const EdgeInsets.only(right: 8),
                child: ChoiceChip(
                    label: Text(label),
                    selected: _profile == id,
                    onSelected: (_) => setState(() => _profile = id)),
              ),
            FilterChip(
                label: const Text('Scheduled runs'),
                selected: app.prefs.showRuns,
                onSelected: (v) => app.setPref((p) => p.showRuns = v)),
          ],
        ),
      ),
      Expanded(
        child: !app.sessionsLoaded
            ? const Center(child: CircularProgressIndicator())
            : rows.isEmpty
                ? const Hint(Icons.chat_bubble_outline, 'Nothing here', 'No conversation matches.')
                : RefreshIndicator(
                    onRefresh: app.loadSessions,
                    child: ListView.builder(
                      itemCount: rows.length,
                      itemBuilder: (context, i) => _row(context, rows[i], wide, c),
                    ),
                  ),
      ),
    ]);
  }

  Widget _row(BuildContext context, Session s, bool wide, ColorScheme c) {
    final app = AppScope.of(context);
    return ListTile(
      key: ValueKey('${s.profile}:${s.id}'),
      selected: wide && _open == (s.profile, s.id),
      leading: AgentAvatar(app.agent(s.profile) ?? Agent(id: s.profile, label: s.profile),
          size: 36, dot: s.running ? c.primary : null),
      title: Text(s.pinned ? app.labelOf(s.profile) : s.displayTitle, maxLines: 1, overflow: TextOverflow.ellipsis),
      subtitle: Text(
          s.pinned && s.lastMessage.isNotEmpty
              ? '${s.lastMessageMine ? 'You: ' : ''}${s.lastMessage}'
              : '${app.labelOf(s.profile)} · ${app.platformLabel(s.source)} · ${s.messageCount} messages',
          maxLines: 1,
          overflow: TextOverflow.ellipsis),
      trailing: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
        Text(shortTime(s.lastAt), style: Theme.of(context).textTheme.bodySmall),
        if (s.pinned) Icon(Icons.push_pin, size: 14, color: c.primary),
      ]),
      onTap: () => _show(context, s.profile, s.id, wide),
    );
  }
}
