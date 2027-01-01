import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'core/app_state.dart';
import 'core/gate.dart';
import 'core/models.dart';
import 'core/native.dart';
import 'core/storage.dart';
import 'live/audio_io.dart';
import 'ui/bottom.dart';
import 'ui/chats_view.dart';
import 'ui/dialogs.dart';
import 'ui/kit.dart';
import 'ui/live_call_page.dart';
import 'ui/pal.dart';
import 'ui/player.dart';
import 'ui/scope.dart';
import 'ui/shell.dart';
import 'ui/sign_in_page.dart';
import 'ui/updates_view.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final app = AppState(prefs: await Prefs.load(), tokens: SecureTokenStore());
  unawaited(app.start());
  runApp(
    ManagerApp(
      app: app,
      mic: DeviceMic(phoneRoutes: () => Native.phone && app.prefs.car),
      sound: DeviceSound(),
    ),
  );
}

class ManagerApp extends StatefulWidget {
  const ManagerApp({super.key, required this.app, required this.mic, required this.sound});
  final AppState app;
  final Mic mic;
  final Sound sound;

  @override
  State<ManagerApp> createState() => _ManagerAppState();
}

class _ManagerAppState extends State<ManagerApp> {
  late final AppLifecycleListener _life;
  late final _player = Player(widget.sound);
  final _nav = GlobalKey<NavigatorState>();
  Phase? _was;
  GateRequired? _gate;
  bool _booted = false;

  @override
  void initState() {
    super.initState();
    _life = AppLifecycleListener(onResume: _resumed, onHide: widget.app.away, onDetach: widget.app.away);
    widget.app
      ..addListener(_onApp)
      ..onNotice = _onNotice
      ..onNews = _onNews;
    Native.listen(_fromSystem);
    onCallClosed = () => unawaited(_takeShared());
  }

  void _resumed() {
    widget.app.resumed();
    unawaited(_takeShared());
  }

  // ---- sharing from other apps

  bool _taking = false;

  /// Shows the chat with what was shared in its composer. It waits (with the system) until the app is signed in, and for
  /// the end of a Live call.
  Future<void> _takeShared() async {
    final app = widget.app;
    if (_taking ||
        !Native.phone ||
        app.phase != Phase.signedIn ||
        app.boot == null ||
        app.incoming != null ||
        liveCallOpen)
      return;
    _taking = true;
    try {
      final s = await Native.shared();
      if (s == null || (s.text.isEmpty && s.files.isEmpty && s.lost == 0)) return;
      final all = app.agents, nav = _nav.currentContext;
      if (all.isEmpty || nav == null || !nav.mounted) return s.forget();
      _nav.currentState?.popUntil((r) => r.isFirst);
      final to =
          all.where((a) => a.id == s.agent).firstOrNull?.id ??
          (all.length == 1 ? all.first.id : await pickAgent(nav, 'Share with…', all));
      if (to == null) return s.forget();
      if (app.agent(to)?.chatId == null &&
          !await attempt(() => app.newChat(to), before: 'Could not start a conversation: '))
        return s.forget();
      app.setIncoming((to, s));
      app.router.go('chats/${enc(to)}');
    } finally {
      _taking = false;
    }
  }

  String _offered = '';

  /// The agents in the share sheet: again when one is added, renamed or gets another picture.
  void _offerAgents() {
    final app = widget.app;
    if (!Native.phone || (app.phase == Phase.signedIn && app.boot == null) || app.phase == Phase.starting) return;
    final all = app.phase == Phase.signedIn ? app.agents : const <Agent>[];
    final sig = [for (final a in all) '${a.id}|${a.label}|${a.picture}|${app.picture(a.id) != null}'].join('\n');
    if (sig == _offered) return;
    _offered = sig;
    unawaited(
      Native.agents([
        for (final a in all)
          {
            'id': a.id,
            'label': a.label,
            'page': 'chats/${enc(a.id)}',
            'color': Avatar.colorOf(app.indexOf(a.id)).toARGB32(),
            'picture': app.picture(a.id),
          },
      ]),
    );
  }

  void _fromSystem(String what, Object? value) {
    if (what == 'shared') return unawaited(_takeShared());
    if (what == 'open') return _open('$value');
    if (what == 'pushToken') return widget.app.push.token(value);
    liveCallFromSystem?.call(what, value);
  }

  /// "The agent is done", after a call.
  Future<void> _onNotice(Json n) async {
    final app = widget.app, profile = asText(n['profile']), sid = asText(n['session_id']);
    if (_looking && sid.isNotEmpty && app.isOpen(profile, sid)) return; // it is on the screen
    final main = app.agent(profile)?.chatId == sid;
    await _show(n, 'chats/${enc(profile)}${main || sid.isEmpty ? '' : '/${enc(sid)}'}');
  }

  /// A new message, a question or a finished job.
  Future<void> _onNews(Json n) async {
    final app = widget.app, profile = asText(n['profile']), sid = asText(n['session_id']);
    if (_looking && sid.isNotEmpty && app.isOpen(profile, sid)) return; // it is on the screen
    final main = sid.isNotEmpty && app.agent(profile)?.chatId == sid;
    await _show(n, main ? 'chats/${enc(profile)}' : asText(n['page']));
  }

  bool get _looking =>
      (WidgetsBinding.instance.lifecycleState ?? AppLifecycleState.resumed) == AppLifecycleState.resumed;

  Future<void> _show(Json n, String page) async {
    if (!_looking && widget.app.push.on) return; // the server tells this iPhone through Apple
    final picture = widget.app.picture(asText(n['profile']));
    if (!_looking &&
        await Native.notify(asText(n['title']), asText(n['text']), page, tag: asText(n['tag']), picture: picture))
      return;
    showNews((
      title: asText(n['title']),
      text: asText(n['text']),
      profile: asText(n['profile']),
      onTap: () => _open(page),
    ));
  }

  void _open(String page) {
    if (widget.app.phase != Phase.signedIn || page.isEmpty || liveCallOpen) return;
    _nav.currentState?.popUntil((r) => r.isFirst);
    // A server names the conversation; the agent's main one has a shorter address.
    final p = page.split('/');
    final main =
        p.length == 3 && p[0] == 'chats' && enc(widget.app.agent(Uri.decodeComponent(p[1]))?.chatId ?? '') == p[2];
    widget.app.router.go(main ? 'chats/${p[1]}' : page);
  }

  Future<void> _opened() async => _open(await Native.opened() ?? '');

  /// Signed out, or the login page in front of the server is back: close what lies on top.
  void _onApp() {
    final app = widget.app, out = _was == Phase.signedIn && app.phase == Phase.signedOut;
    if (_was != Phase.signedIn && app.phase == Phase.signedIn) unawaited(_opened());
    if (out || (app.gate != null && _gate == null)) _nav.currentState?.popUntil((r) => r.isFirst);
    if (out) {
      _player.stop();
      clearToasts();
      clearUpdate();
    }
    if (_was != app.phase && out) app.incoming = null;
    _offerAgents();
    if (!_booted && app.boot != null) unawaited(_takeShared());
    _booted = app.boot != null;
    _was = app.phase;
    _gate = app.gate;
  }

  @override
  void dispose() {
    widget.app
      ..removeListener(_onApp)
      ..onNotice = null
      ..onNews = null;
    onCallClosed = null;
    _life.dispose();
    _player.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AppScope(
    app: widget.app,
    mic: widget.mic,
    sound: widget.sound,
    child: PlayerScope(
      player: _player,
      child: Builder(
        builder: (context) {
          final app = context.app, gate = app.gate;
          return MaterialApp(
            title: 'Hermes Agent Manager App',
            debugShowCheckedModeBanner: false,
            navigatorKey: _nav,
            theme: appTheme(Brightness.light),
            darkTheme: appTheme(Brightness.dark),
            themeMode: app.prefs.theme == 'light' ? ThemeMode.light : ThemeMode.dark,
            builder: (context, child) => Stack(
              children: [
                child!,
                const Positioned.fill(child: ToastLayer()),
              ],
            ),
            home: switch (app.phase) {
              Phase.starting => const Scaffold(body: Center(child: CircularProgressIndicator())),
              Phase.signedOut => const SignInPage(),
              Phase.signedIn when gate != null => GatePage(
                key: ValueKey(gate),
                base: app.api.base,
                gate: gate,
                onBack: app.signOut,
              ),
              Phase.signedIn => const Shell(),
            },
          );
        },
      ),
    ),
  );
}
