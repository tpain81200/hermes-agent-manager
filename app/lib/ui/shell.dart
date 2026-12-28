import 'package:material_ui/material_ui.dart';

import '../core/app_state.dart';
import '../core/chat_controller.dart';
import '../core/models.dart';
import 'cards.dart';
import 'chat_page.dart';
import 'chats_page.dart';
import 'common.dart';
import 'settings_page.dart';

/// Agents, Live, Chats, Settings: a bar at the bottom on phones, a rail at the side on wide screens.
class Shell extends StatefulWidget {
  const Shell({super.key});

  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  int _tab = 0;
  static const _tabs = [
    (Icons.smart_toy_outlined, Icons.smart_toy, 'Agents'),
    (Icons.graphic_eq, Icons.graphic_eq, 'Live'),
    (Icons.chat_bubble_outline, Icons.chat_bubble, 'Chats'),
    (Icons.settings_outlined, Icons.settings, 'Settings'),
  ];

  @override
  Widget build(BuildContext context) {
    final wide = MediaQuery.sizeOf(context).width >= 760;
    final c = Theme.of(context).colorScheme;
    void go(int i) => setState(() => _tab = i);
    Widget icon((IconData, IconData, String) t, bool on) =>
        Icon(on ? t.$2 : t.$1, color: t.$3 == 'Live' && !on ? c.primary : null);
    final page = SafeArea(
      bottom: false,
      child: Column(children: [
        const ConnectionBanner(),
        Expanded(
          child: IndexedStack(index: _tab, children: [
            const AgentsPage(),
            const LivePage(),
            const ChatsPage(),
            _tab == 3 ? const SettingsPage() : const SizedBox(), // asks the server each time it is opened
          ]),
        ),
      ]),
    );
    if (!wide) {
      return Scaffold(
        body: page,
        bottomNavigationBar: NavigationBar(
          selectedIndex: _tab,
          onDestinationSelected: go,
          destinations: [
            for (final t in _tabs)
              NavigationDestination(icon: icon(t, false), selectedIcon: icon(t, true), label: t.$3),
          ],
        ),
      );
    }
    return Scaffold(
      body: Row(children: [
        SafeArea(
          child: NavigationRail(
            selectedIndex: _tab,
            onDestinationSelected: go,
            labelType: NavigationRailLabelType.all,
            destinations: [
              for (final t in _tabs)
                NavigationRailDestination(icon: icon(t, false), selectedIcon: icon(t, true), label: Text(t.$3)),
            ],
          ),
        ),
        const VerticalDivider(width: 1),
        Expanded(child: page),
      ]),
    );
  }
}

class _Title extends StatelessWidget {
  const _Title(this.title, this.subtitle);
  final String title, subtitle;

  @override
  Widget build(BuildContext context) => Padding(
        padding: const EdgeInsets.only(top: 8, bottom: 16),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(title, style: Theme.of(context).textTheme.headlineSmall),
          const SizedBox(height: 2),
          Text(subtitle, style: TextStyle(color: Theme.of(context).colorScheme.onSurfaceVariant)),
        ]),
      );
}

Widget _noAgents(AppState app) => app.boot == null
    ? (app.error == null
        ? const Center(child: CircularProgressIndicator())
        : Hint(Icons.cloud_off, 'No connection', app.error!,
            action: FilledButton.tonal(onPressed: app.refresh, child: const Text('Try again'))))
    : const Hint(Icons.smart_toy_outlined, 'No agents yet', 'Agents that you set up in Hermes appear here.');

/// Home: every agent with its last message, whether it works or waits, and a Live button.
class AgentsPage extends StatelessWidget {
  const AgentsPage({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (app.agents.isEmpty) return _noAgents(app);
    return RefreshIndicator(
      onRefresh: app.refresh,
      child: ListView(padding: const EdgeInsets.all(16), children: [
        _Title(app.boot!.name, 'Tap an agent to chat, or Live to talk.'),
        for (final r in app.ownerRequests) OwnerCard(key: ValueKey(r.id), request: r),
        for (final a in app.agents)
          if (app.homeChat(a.id) case final ChatController chat?)
            for (final p in chat.prompts) ...[
              if (p == chat.prompts.first)
                Padding(
                  padding: const EdgeInsets.only(top: 8),
                  child: Text(a.label, style: const TextStyle(fontWeight: FontWeight.w600)),
                ),
              PromptCard(key: ValueKey('${a.id}:${p.id}'), chat: chat, prompt: p),
            ],
        const SizedBox(height: 4),
        for (final a in app.agents) Padding(padding: const EdgeInsets.only(bottom: 12), child: _AgentCard(a)),
      ]),
    );
  }
}

class _AgentCard extends StatelessWidget {
  const _AgentCard(this.agent);
  final Agent agent;

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final c = Theme.of(context).colorScheme;
    final chat = app.homeChat(agent.id);
    final row = app.sessions.where((s) => s.profile == agent.id && s.id == agent.chatId).firstOrNull;
    final working = chat?.running ?? row?.running ?? false;
    final waiting = chat?.prompts.isNotEmpty ?? false;
    final last = row == null || row.lastMessage.isEmpty
        ? 'No messages yet'
        : '${row.lastMessageMine ? 'You: ' : ''}${row.lastMessage}';
    return Card(
      clipBehavior: Clip.antiAlias,
      child: InkWell(
        onTap: () => openAgentChat(context, agent),
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Row(children: [
            AgentAvatar(agent,
                dot: waiting
                    ? const Color(0xFFD9A441)
                    : working
                        ? c.primary
                        : app.hermesConnected
                            ? const Color(0xFF6FA287)
                            : c.outline),
            const SizedBox(width: 14),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(agent.label, style: Theme.of(context).textTheme.titleMedium),
                const SizedBox(height: 2),
                Text(waiting ? 'Needs your tap' : working ? 'Working…' : last,
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(color: waiting || working ? c.primary : c.onSurfaceVariant)),
              ]),
            ),
            const SizedBox(width: 10),
            LiveButton(agent: agent),
          ]),
        ),
      ),
    );
  }
}

/// One big button per agent. A tap starts the call.
class LivePage extends StatelessWidget {
  const LivePage({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    if (app.agents.isEmpty) return _noAgents(app);
    final voiceMissing = !(app.boot?.voiceReady ?? true);
    return ListView(padding: const EdgeInsets.all(16), children: [
      const _Title('Live', 'Tap an agent and talk. It answers aloud, and you can interrupt it.'),
      if (voiceMissing)
        const Padding(
          padding: EdgeInsets.only(bottom: 12),
          child: Text('No voice is set up yet, so answers will only be shown. Add one under Settings.'),
        ),
      for (final a in app.agents)
        Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: Card(
            clipBehavior: Clip.antiAlias,
            child: InkWell(
              onTap: () => startLiveCall(context, a.id),
              child: Padding(
                padding: const EdgeInsets.all(18),
                child: Row(children: [
                  AgentAvatar(a, size: 56),
                  const SizedBox(width: 16),
                  Expanded(child: Text(a.label, style: Theme.of(context).textTheme.titleLarge)),
                  LiveButton(agent: a, large: true),
                ]),
              ),
            ),
          ),
        ),
    ]);
  }
}
