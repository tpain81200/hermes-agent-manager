/// The frame around every page: status strip, rail or bottom bar, list column, command palette, shortcuts.
library;

import 'dart:async';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'agentline_view.dart';
import 'bottom.dart';
import 'caps_view.dart';
import 'cards.dart';
import 'chats_view.dart';
import 'claude_view.dart';
import 'cron_view.dart';
import 'dialogs.dart';
import 'home_view.dart';
import 'kit.dart';
import 'live_call_page.dart';
import 'manage_view.dart';
import 'player.dart';
import 'scope.dart';
import 'settings_view.dart';
import 'updates_view.dart';

class _Nav {
  const _Nav(this.id, this.label, this.icon, this.key, {this.short, this.feature});
  final String id, label, icon;
  final int key;
  final String? short, feature;
}

const _nav = [
  _Nav('home', 'Home', 'home', 1),
  _Nav('live', 'Live call', 'phone', 2, short: 'Live'),
  _Nav('chats', 'Chats', 'chat', 3),
  _Nav('claude', 'Claude Code', 'code', 4, short: 'Claude', feature: 'claude_code'),
  _Nav('cron', 'Cron', 'calendar', 5),
  _Nav('caps', 'Capabilities', 'layers', 6, short: 'Skills'),
  _Nav('manage', 'Manage', 'sliders', 7),
  _Nav('agentline', 'Agent Line', 'swap', 8, short: 'Line', feature: 'agent_line'),
  _Nav('settings', 'Settings', 'gear', 9),
];
const _phoneNav = ['home', 'chats', 'live', 'cron', 'manage']; // the rest is one tap away on Home

class Shell extends StatefulWidget {
  const Shell({super.key});

  @override
  State<Shell> createState() => _ShellState();
}

class _ShellState extends State<Shell> {
  late final AppState _app = context.state;
  late final _Shortcuts _keys = _Shortcuts(this);

  @override
  void initState() {
    super.initState();
    HardwareKeyboard.instance.addHandler(_keys.handle);
  }

  @override
  void dispose() {
    HardwareKeyboard.instance.removeHandler(_keys.handle);
    super.dispose();
  }

  bool _shown(_Nav n) => n.feature == null || (_app.boot?.feature(n.feature!) ?? false);

  void _open(_Nav n) {
    final r = _app.router;
    r.go(r.view == n.id || n.id == 'home' ? n.id : r.lastOf(n.id));
  }

  void palette() {
    final app = _app;
    void go(String a) => app.router.go(a);
    final first = [
      for (final a in app.agents) ...[
        PaletteItem('Agents', 'phone', 'Talk live with ${a.label}', 'call', () => talkTo(context, a.id)),
        PaletteItem('Agents', 'bubble', a.label, 'main conversation', () => go('chats/${enc(a.id)}')),
      ],
      for (final n in _nav.where(_shown)) PaletteItem('Pages', n.icon, n.label, 'Alt+${n.key}', () => go(n.id)),
      for (final (id, label, _) in manageSections)
        PaletteItem('Manage', 'sliders', 'Manage · $label', '', () => go('manage/$id')),
    ];
    Future<List<PaletteItem>> more() async {
      List<Json> claude = const [];
      try {
        await app.loadSessions();
        if (app.boot?.feature('claude_code') ?? false) {
          claude = asMaps((await app.api.get('/api/claude/sessions'))['sessions']);
        }
      } on ApiException {
        // The palette still works for pages.
      }
      return [
        for (final s in app.sessions.take(200))
          PaletteItem(
            'Hermes sessions',
            app.isChatApp(s.source) ? 'bubble' : 'chat',
            s.displayTitle,
            '${s.profile} · ${s.source} · ${ago(s.lastAt)}',
            () => go('chats/${enc(s.profile)}/${enc(s.id)}'),
            keywords: s.id,
          ),
        for (final s in claude.take(300))
          PaletteItem(
            'Claude Code',
            'code',
            asText(s['title']),
            '${s['project_label']} · ${s['state']} · ${ago(s['mtime'])}',
            () => go('claude/${s['id']}'),
            keywords: asText(s['id']),
          ),
      ];
    }

    unawaited(openPalette(context, first, more()));
  }

  (Widget?, Widget, bool) _page(BuildContext context) {
    final r = _app.router, p = r.parts, phone = context.phone;
    // Rebuilt from scratch when the address changes, except where a page handles that itself.
    final key = ValueKey('${r.view}/${p.join('/')}');
    return switch (r.view) {
      'live' => (null, const LiveView(), true),
      'chats' => (const ChatsList(), ChatsMain(key: key), p.isNotEmpty),
      'agentline' => (const AgentLineList(), AgentLineMain(key: key), p.isNotEmpty),
      'claude' => (const ClaudeList(), ClaudeMain(key: key), p.isNotEmpty),
      'cron' => (const CronList(), CronMain(key: key), p.isNotEmpty),
      'caps' => (const CapsNav(), p.length < 2 && phone ? const SizedBox() : CapsMain(key: key), p.length > 1),
      'manage' => (const ManageNav(), p.isEmpty && phone ? const SizedBox() : ManageMain(key: key), p.isNotEmpty),
      'settings' => (null, const SettingsView(), true),
      _ => (null, const HomeView(), true),
    };
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, phone = context.phone;
    return ListenableBuilder(
      listenable: app.router,
      builder: (context, _) {
        final (list, main, detail) = _page(context);
        final Widget body;
        if (phone) {
          body = Column(
            children: [
              Expanded(
                child: list != null && !detail
                    ? ColoredBox(
                        color: p.bg2,
                        child: KeyedSubtree(key: ValueKey(app.router.view), child: list),
                      )
                    : main,
              ),
              KeepClear(child: _BottomBar(this)),
            ],
          );
        } else {
          final w = MediaQuery.sizeOf(context).width <= 1180 ? 290.0 : 320.0;
          body = Row(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _Rail(this),
              if (list != null)
                Container(
                  width: w,
                  decoration: BoxDecoration(
                    color: p.bg2,
                    border: Border(right: BorderSide(color: p.border)),
                  ),
                  child: KeyedSubtree(key: ValueKey(app.router.view), child: list),
                ),
              Expanded(child: main),
            ],
          );
        }
        return PopScope(
          canPop: !app.router.canPop,
          onPopInvokedWithResult: (did, _) => did ? null : app.router.pop(),
          child: Scaffold(
            backgroundColor: p.bg,
            body: DefaultTextStyle(
              style: TextStyle(fontSize: phone ? 15 : 14, height: 1.5, color: p.text),
              child: Stack(
                children: [
                  ColoredBox(
                    color: p.bg2,
                    child: SafeArea(
                      child: Column(
                        children: [
                          _TopBar(onPalette: palette),
                          Expanded(
                            child: ColoredBox(color: p.bg, child: body),
                          ),
                        ],
                      ),
                    ),
                  ),
                  const _OwnerBanner(),
                  Positioned(
                    right: phone ? 12 : 18,
                    bottom: phone ? 150 + MediaQuery.paddingOf(context).bottom : 96,
                    child: const KeepClear(child: NowPlaying()),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
  }
}

/// Keyboard shortcuts, the same as in the web app.
class _Shortcuts {
  _Shortcuts(this.shell);
  final _ShellState shell;

  bool handle(KeyEvent e) {
    if (e is! KeyDownEvent || !shell.mounted) return false;
    final k = HardwareKeyboard.instance, key = e.logicalKey;
    // A dialog, a menu or a call lies on top.
    if (!(ModalRoute.of(shell.context)?.isCurrent ?? true)) return false;
    final mod = k.isControlPressed || k.isMetaPressed;
    if (mod && key == LogicalKeyboardKey.keyK) {
      shell.palette();
      return true;
    }
    final digit = key.keyId - LogicalKeyboardKey.digit1.keyId;
    if (k.isAltPressed && !mod && digit >= 0 && digit < _nav.length) {
      if (shell._shown(_nav[digit])) shell._app.router.go(_nav[digit].id);
      return true;
    }
    final typing = FocusManager.instance.primaryFocus?.context?.findAncestorWidgetOfExactType<EditableText>() != null;
    if (typing || mod || k.isAltPressed) return false;
    if (e.character == '/' && listSearch.context != null) {
      listSearch.requestFocus();
      return true;
    }
    if (key == LogicalKeyboardKey.keyJ || key == LogicalKeyboardKey.keyK) {
      if (listRows.isEmpty) return false;
      final r = shell._app.router, now = [r.view, ...r.parts.map(enc)].join('/');
      final i = listRows.indexOf(now) + (key == LogicalKeyboardKey.keyJ ? 1 : -1);
      r.go(listRows[i.clamp(0, listRows.length - 1)]);
      return true;
    }
    return false;
  }
}

class _Pill extends StatelessWidget {
  const _Pill({required this.child, this.onTap, this.tip, this.accent = false});
  final Widget child;
  final VoidCallback? onTap;
  final String? tip;
  final bool accent;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Tap(
      onTap: onTap,
      tip: tip,
      radius: 99,
      builder: (context, hover) => Container(
        height: 24,
        padding: const EdgeInsets.symmetric(horizontal: 9),
        decoration: BoxDecoration(
          color: accent
              ? p.accentSoft
              : hover
              ? p.hover
              : p.panel,
          borderRadius: BorderRadius.circular(99),
          border: Border.all(color: accent ? p.accentLine : p.border),
        ),
        child: DefaultTextStyle.merge(
          style: TextStyle(fontSize: 12, height: 1.2, color: accent ? p.accentFg : p.text2),
          child: child,
        ),
      ),
    );
  }
}

class _TopBar extends StatelessWidget {
  const _TopBar({required this.onPalette});
  final VoidCallback onPalette;

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, phone = context.phone;
    final up = app.gatewayUp, gw = app.gateway, n = app.ownerRequests.length;
    Widget dotted(String dot, String text, [String? sub]) => Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Dot(dot),
        const SizedBox(width: 7),
        Text(text),
        if (sub != null && !phone) ...[const SizedBox(width: 7), Text(sub, style: TextStyle(color: p.faint))],
      ],
    );
    final pills = [
      if (n > 0)
        _Pill(
          accent: true,
          tip: '$n agent request${n > 1 ? 's' : ''} waiting for you',
          onTap: () => showOwnerRequests(context),
          child: Row(
            children: [
              Ico('keyboard', size: 14, color: p.accentFg),
              const SizedBox(width: 7),
              Text('$n'),
            ],
          ),
        ),
      if (updateWaits(app))
        _Pill(
          accent: true,
          tip: 'A newer version is out',
          onTap: () => context.go('home'),
          child: Row(
            children: [
              Ico('refresh', size: 14, color: p.accentFg),
              const SizedBox(width: 7),
              const Text('Update'),
            ],
          ),
        ),
      if (!app.online && app.boot != null) _Pill(tip: app.error, child: dotted('red', 'Reconnecting to the server')),
      for (final a in app.agents)
        () {
          final c = app.chatApp(a.id);
          final online =
              (a.server != null || up) && app.agentUp(a.id) && app.online && (c.isEmpty || c['state'] == 'connected');
          final busy = app.busy(a);
          return _Pill(
            onTap: () => context.go('chats/${enc(a.id)}'),
            tip: '${a.label}: ${online ? 'online' : 'offline'}',
            child: dotted(
              busy
                  ? 'accent pulse'
                  : online
                  ? 'green'
                  : up
                  ? 'amber'
                  : 'red',
              a.label,
              busy
                  ? 'working…'
                  : online
                  ? 'online'
                  : 'offline',
            ),
          );
        }(),
      if (gw.isNotEmpty && !phone)
        _Pill(
          tip: 'Hermes gateway: ${gw['service']}${gw['version'] == null ? '' : ' · v${gw['version']}'}',
          child: dotted(up ? 'green' : 'red', 'Gateway', up ? 'up ${duration(gw['uptime'])}' : asText(gw['service'])),
        ),
      if (app.online && app.boot != null && !app.hermesConnected) _Pill(child: dotted('amber', 'Bridge reconnecting')),
    ];
    return Container(
      height: phone ? 46 : 40,
      padding: const EdgeInsets.only(left: 14, right: 12),
      decoration: BoxDecoration(
        color: p.bg2,
        border: Border(bottom: BorderSide(color: p.border)),
      ),
      child: Row(
        children: [
          Container(
            width: 16,
            height: 16,
            decoration: BoxDecoration(
              shape: BoxShape.circle,
              gradient: RadialGradient(
                stops: const [.18, .3, .62, 1],
                colors: up
                    ? const [Color(0xFFFFF1E8), Color(0xFFF0A98F), Color(0xFFC4553A), Color(0x8CD97757)]
                    : [p.muted, p.grey, p.border2, p.border],
              ),
              boxShadow: up ? const [BoxShadow(color: Color(0x66D97757), blurRadius: 12)] : null,
            ),
          ),
          const SizedBox(width: 9),
          Text(
            app.boot?.name ?? 'Hermes',
            style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700, letterSpacing: .2),
          ),
          const SizedBox(width: 14),
          Expanded(
            child: ClipRect(
              child: SingleChildScrollView(
                scrollDirection: Axis.horizontal,
                child: Row(
                  children: [
                    for (final (i, w) in pills.indexed) ...[if (i > 0) const SizedBox(width: 6), w],
                  ],
                ),
              ),
            ),
          ),
          const SizedBox(width: 14),
          Btn(
            null,
            icon: 'search',
            sm: true,
            kind: Kind.ghost,
            tip: 'Command palette (Ctrl/⌘ K)',
            trailing: phone ? null : Kbd(Theme.of(context).platform == TargetPlatform.macOS ? '⌘K' : 'Ctrl K'),
            onTap: onPalette,
          ),
          const SizedBox(width: 6),
          IconBtn(
            p.dark ? 'sun' : 'moon',
            'Switch theme',
            onTap: () => app.setPref((x) => x.theme = p.dark ? 'light' : 'dark'),
          ),
          if (phone) ...[const SizedBox(width: 6), IconBtn('gear', 'Settings', onTap: () => context.go('settings'))],
        ],
      ),
    );
  }
}

class _Rail extends StatelessWidget {
  const _Rail(this.shell);
  final _ShellState shell;

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal;
    Widget button(_Nav n) {
      final on = app.router.view == n.id, live = n.id == 'live';
      final running = n.id == 'claude' && app.claudeRunning.any((x) => x['hermes_internal'] != true);
      return SizedBox(
        width: 60,
        height: 44,
        child: Stack(
          alignment: Alignment.center,
          children: [
            Tap(
              onTap: () => shell._open(n),
              label: n.label,
              tip: '${n.label}  ·  Alt+${n.key}',
              selected: on,
              radius: 10,
              builder: (context, hover) => Container(
                width: 40,
                height: 40,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                  color: live && on
                      ? p.accent
                      : on || live
                      ? p.accentSoft
                      : hover
                      ? p.hover
                      : null,
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Ico(
                  n.icon,
                  color: live && on
                      ? p.onSolid
                      : on || live
                      ? p.accentFg
                      : hover
                      ? p.text
                      : p.muted,
                ),
              ),
            ),
            if (on)
              Positioned(
                left: 0,
                top: 12,
                bottom: 12,
                child: Container(
                  width: 3,
                  decoration: BoxDecoration(
                    color: p.accent,
                    borderRadius: const BorderRadius.horizontal(right: Radius.circular(3)),
                    boxShadow: [BoxShadow(color: p.accent, blurRadius: 10)],
                  ),
                ),
              ),
            if (running) const Positioned(top: 7, right: 15, child: Dot('green pulse')),
          ],
        ),
      );
    }

    return Container(
      width: 60,
      padding: const EdgeInsets.symmetric(vertical: 8),
      decoration: BoxDecoration(
        color: p.bg2,
        border: Border(right: BorderSide(color: p.border)),
      ),
      child: Column(
        children: [
          for (final n in _nav)
            if (n.id != 'settings' && shell._shown(n)) button(n),
          const Spacer(),
          button(_nav.last),
        ],
      ),
    );
  }
}

class _BottomBar extends StatelessWidget {
  const _BottomBar(this.shell);
  final _ShellState shell;

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal;
    return Container(
      height: 58,
      decoration: BoxDecoration(
        color: p.bg2,
        border: Border(top: BorderSide(color: p.border)),
      ),
      child: Row(
        children: [
          for (final id in _phoneNav)
            () {
              final n = _nav.firstWhere((x) => x.id == id), on = app.router.view == id, live = id == 'live';
              final c = on || live ? p.accentFg : p.muted;
              return Expanded(
                child: Tap(
                  onTap: () => shell._open(n),
                  label: n.label,
                  selected: on,
                  builder: (context, _) => ExcludeSemantics(
                    child: Column(
                      mainAxisAlignment: MainAxisAlignment.center,
                      children: [
                        if (live)
                          Container(
                            width: 34,
                            height: 26,
                            alignment: Alignment.center,
                            decoration: BoxDecoration(color: p.accent, borderRadius: BorderRadius.circular(99)),
                            child: Ico(n.icon, color: p.onSolid),
                          )
                        else
                          Ico(n.icon, size: 21, color: c),
                        SizedBox(height: live ? 1 : 3),
                        Text(
                          n.short ?? n.label,
                          style: TextStyle(fontSize: 10.5, height: 1.5, fontWeight: FontWeight.w600, color: c),
                        ),
                      ],
                    ),
                  ),
                ),
              );
            }(),
        ],
      ),
    );
  }
}

/// An agent needs something private, and its chat is not the one on the screen.
class _OwnerBanner extends StatelessWidget {
  const _OwnerBanner();

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, phone = context.phone, r = app.router;
    final here = r.view == 'chats' ? r.part(0) : null;
    final all = app.ownerRequests.where((x) => x.profile != here).toList();
    if (all.isEmpty) return const SizedBox.shrink();
    // On a phone at the bottom: at the top it would lie over the way back.
    final banner = SafeArea(
      child: Align(
        alignment: phone ? Alignment.bottomCenter : Alignment.topCenter,
        child: Padding(
          padding: phone ? const EdgeInsets.fromLTRB(10, 0, 10, 8) : const EdgeInsets.fromLTRB(10, 48, 10, 0),
          child: KeepClear(
            level: phone ? 1 : 99,
            child: Tap(
              onTap: () => showOwnerRequests(context),
              radius: 99,
              builder: (context, _) => Container(
                constraints: const BoxConstraints(maxWidth: 640),
                padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
                decoration: BoxDecoration(
                  color: p.panel2,
                  borderRadius: BorderRadius.circular(phone ? 14 : 99),
                  border: Border.all(color: p.accentLine),
                  boxShadow: [BoxShadow(color: p.shadow, blurRadius: 30, offset: const Offset(0, 10))],
                ),
                child: DefaultTextStyle.merge(
                  style: const TextStyle(fontSize: 13),
                  child: Row(
                    mainAxisSize: phone ? MainAxisSize.max : MainAxisSize.min,
                    children: [
                      Ico('keyboard', color: p.accentFg),
                      const SizedBox(width: 10),
                      Flexible(
                        fit: phone ? FlexFit.tight : FlexFit.loose,
                        child: Text(
                          all.length == 1
                              ? '${all.first.agentLabel} needs you: ${all.first.label}'
                              : '${all.length} agent requests need you',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                      const SizedBox(width: 10),
                      Text(
                        'Open',
                        style: TextStyle(fontWeight: FontWeight.w700, color: p.accentFg),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
    return phone ? Positioned.fill(child: AboveControls(child: banner)) : banner;
  }
}
