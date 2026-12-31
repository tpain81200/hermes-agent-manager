/// Home: talk to an agent in one tap, see who is busy, jump anywhere. [LiveView] is the same call list on its own.
library;

import 'package:material_ui/material_ui.dart';

import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'kit.dart';
import 'live_call_page.dart';
import 'parts.dart';
import 'scope.dart';
import 'updates_view.dart';

/// "Talk": starts a call with an agent from anywhere, in one tap.
class TalkButton extends StatelessWidget {
  const TalkButton(this.profile, {super.key, this.label = 'Talk', this.small = false, this.soft = false});
  final String profile, label;
  final bool small, soft;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, fg = soft ? p.accentFg : p.onSolid;
    final name = 'Talk live with ${context.app.labelOf(profile)}';
    return Tap(
      onTap: () => talkTo(context, profile),
      label: name,
      tip: name,
      radius: 99,
      builder: (context, hover) => ExcludeSemantics(
        child: Container(
          height: small ? 34 : 44,
          padding: small ? const EdgeInsets.fromLTRB(11, 0, 14, 0) : const EdgeInsets.fromLTRB(15, 0, 18, 0),
          decoration: BoxDecoration(
            color: soft
                ? p.accentSoft
                : hover
                ? Color.lerp(p.accent, Colors.white, .07)
                : p.accent,
            borderRadius: BorderRadius.circular(99),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Ico('phone', size: small ? 14 : 17, color: fg),
              const SizedBox(width: 7),
              Text(
                label,
                style: TextStyle(fontSize: small ? 12.5 : 14, height: 1.2, fontWeight: FontWeight.w700, color: fg),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

(String, String) _agentState(AppState app, Agent a) {
  if (!app.agentUp(a.id)) return ('amber', '${a.server ?? 'Hermes'} is not connected');
  if (app.busy(a)) return ('accent pulse', 'Working');
  final c = app.chatApp(a.id);
  if (c.isNotEmpty && c['state'] != 'connected') {
    final s = asText(c['state']);
    return ('amber', '${app.platformLabel(asText(c['platform']))} ${s.isEmpty ? 'offline' : s}');
  }
  return (
    'green',
    a.chatId == null
        ? 'Ready'
        : '${app.platformLabel(a.chatSource ?? '')} · ${ago(a.chat['last_activity_at'] ?? a.chat['started_at'])}',
  );
}

class TalkPanel extends StatelessWidget {
  const TalkPanel({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, phone = context.phone;
    Widget note(Widget w) => Padding(
      padding: const EdgeInsets.fromLTRB(2, 12, 2, 0),
      child: DefaultTextStyle.merge(
        style: TextStyle(fontSize: 12.5, color: p.text2),
        child: w,
      ),
    );
    final radius = phone ? 16.0 : 20.0;
    return CustomPaint(
      painter: Fade(160, Color.lerp(p.panel, p.accent, .16)!, p.panel, reach: .7, radius: radius),
      child: Container(
        padding: EdgeInsets.all(phone ? 14 : 20),
        decoration: BoxDecoration(
          borderRadius: BorderRadius.circular(radius),
          border: Border.all(color: p.accentLine),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Row(
              children: [
                Container(
                  width: 44,
                  height: 44,
                  alignment: Alignment.center,
                  decoration: BoxDecoration(color: p.accent, shape: BoxShape.circle),
                  child: Ico('phone', color: p.onSolid),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      const Text('Talk live', style: TextStyle(fontSize: 17, fontWeight: FontWeight.w700)),
                      const SizedBox(height: 2),
                      Text(
                        'Hands-free, back and forth. Just start talking.',
                        style: TextStyle(fontSize: 13, color: p.text2),
                      ),
                    ],
                  ),
                ),
              ],
            ),
            const SizedBox(height: 14),
            AutoGrid(
              min: 270,
              gap: 10,
              children: [
                for (final a in app.agents)
                  Container(
                    padding: const EdgeInsets.fromLTRB(12, 10, 10, 10),
                    decoration: BoxDecoration(
                      color: p.bg,
                      borderRadius: BorderRadius.circular(14),
                      border: Border.all(color: p.border),
                    ),
                    child: Row(
                      children: [
                        AgentAvatar(a.id),
                        const SizedBox(width: 12),
                        Expanded(
                          child: Tap(
                            onTap: () => context.go('chats/${enc(a.id)}'),
                            tip: 'Open the chat with ${a.label}',
                            builder: (_, _) => Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  a.label,
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: const TextStyle(fontSize: 14.5, fontWeight: FontWeight.w700),
                                ),
                                Row(
                                  children: [
                                    Dot(_agentState(app, a).$1),
                                    const SizedBox(width: 6),
                                    Ell(_agentState(app, a).$2, style: TextStyle(fontSize: 12, color: p.muted)),
                                  ],
                                ),
                              ],
                            ),
                          ),
                        ),
                        const SizedBox(width: 12),
                        TalkButton(a.id),
                      ],
                    ),
                  ),
              ],
            ),
            if (app.boot != null && app.agents.isEmpty)
              note(const Text('No agents are shown. Turn one on in Settings.'))
            else if (!(app.boot?.voiceReady ?? true))
              note(
                Wrap(
                  children: [
                    const Text('No voice is set up yet, so answers are only shown as text. '),
                    Tap(
                      onTap: () => context.go('settings'),
                      builder: (_, _) => Text('Add a voice in Settings', style: TextStyle(color: p.accentFg)),
                    ),
                    const Text('.'),
                  ],
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class _HomePage extends StatelessWidget {
  const _HomePage({required this.title, required this.lead, required this.children});
  final String title, lead;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => PaneScroll(
    maxWidth: 980,
    padding: context.phone ? const EdgeInsets.fromLTRB(14, 18, 14, 32) : const EdgeInsets.fromLTRB(24, 26, 24, 48),
    children: [
      Text(
        title,
        style: TextStyle(
          fontSize: context.phone ? 21 : 24,
          height: 1.5,
          fontWeight: FontWeight.w700,
          letterSpacing: -.2,
        ),
      ),
      const SizedBox(height: 4),
      Text(lead, style: TextStyle(fontSize: 14, color: context.pal.muted)),
      const SizedBox(height: 20),
      ...children,
    ],
  );
}

class HomeView extends StatelessWidget {
  const HomeView({super.key});

  static const _tiles = [
    ('chats', 'chat', 'Chats', 'Every conversation', ''),
    ('cron', 'calendar', 'Scheduled jobs', 'What runs by itself', ''),
    ('caps', 'layers', 'Capabilities', 'Skills, tools, plugins', ''),
    ('manage', 'sliders', 'Manage', 'Memory, config, logs', ''),
    ('claude', 'code', 'Claude Code', 'Coding sessions', 'claude_code'),
    ('agentline', 'swap', 'Agent Line', 'What agents tell each other', 'agent_line'),
    ('settings', 'gear', 'Settings', 'Names, voice, password', ''),
  ];

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal;
    if (app.boot == null) {
      return app.error == null
          ? const SizedBox()
          : Empty(
              'alert',
              'Can’t reach the server',
              '${app.api.base.authority}: ${app.error}',
              action: Wrap(
                spacing: 8,
                children: [
                  Btn('Try again', onTap: app.refresh),
                  Btn('Use another server', kind: Kind.ghost, onTap: app.signOut),
                ],
              ),
            );
    }
    final hour = DateTime.now().hour;
    final recent = app.sessions.where((s) => !s.machine && !s.pinned && s.source != 'subagent').take(5);
    return _HomePage(
      title: hour < 5
          ? 'Good night'
          : hour < 12
          ? 'Good morning'
          : hour < 18
          ? 'Good afternoon'
          : 'Good evening',
      lead: '${app.boot!.name} is ${app.hermesConnected ? 'ready' : 'offline: the Hermes gateway is not running'}.',
      children: [
        const UpdateCard(),
        const TalkPanel(),
        if (recent.isNotEmpty) const SectionTitle('Recent conversations'),
        for (final s in recent)
          Padding(
            padding: const EdgeInsets.only(bottom: 2),
            child: Item(
              lead: Dot(
                s.running
                    ? 'accent pulse'
                    : s.ended
                    ? 'grey'
                    : 'green',
              ),
              title: s.title.isNotEmpty
                  ? s.title
                  : s.preview.isNotEmpty
                  ? s.preview
                  : 'Untitled',
              when: ago(s.lastAt),
              meta: [Ell('${app.labelOf(s.profile)} · ${app.platformLabel(s.source)}')],
              onTap: () => context.go('chats/${enc(s.profile)}/${enc(s.id)}'),
            ),
          ),
        const SectionTitle('Everything else'),
        AutoGrid(
          min: 210,
          gap: 10,
          children: [
            for (final (id, icon, name, text, feature) in _tiles)
              if (feature.isEmpty || app.boot!.feature(feature))
                Panel(
                  padding: const EdgeInsets.all(14),
                  onTap: () => context.go(id),
                  child: Row(
                    children: [
                      Ico(icon, size: 20, color: p.accentFg),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Text(name, style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700)),
                            Text(text, style: TextStyle(fontSize: 12, color: p.muted)),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
          ],
        ),
      ],
    );
  }
}

class LiveView extends StatelessWidget {
  const LiveView({super.key});

  @override
  Widget build(BuildContext context) => _HomePage(
    title: 'Live',
    lead:
        'Tap Talk and speak normally. Pause to let the agent answer, talk over it to interrupt. '
        'The words also appear in the chat.',
    children: [
      const TalkPanel(),
      const SectionTitle('Good to know'),
      Panel(
        child: DefaultTextStyle.merge(
          style: TextStyle(fontSize: 13, color: context.pal.text2),
          child: const Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text('Approvals and private questions always need a tap. Saying “yes” never approves anything.'),
              SizedBox(height: 8),
              Text('Speech is turned into text on the server by Hermes. The voice is chosen in Settings.'),
              SizedBox(height: 8),
              Text('Use headphones if the agent keeps interrupting itself.'),
            ],
          ),
        ),
      ),
    ],
  );
}
