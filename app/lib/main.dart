import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'core/app_state.dart';
import 'core/gate.dart';
import 'core/models.dart';
import 'core/native.dart';
import 'core/storage.dart';
import 'live/audio_io.dart';
import 'ui/dialogs.dart';
import 'ui/live_call_page.dart';
import 'ui/pal.dart';
import 'ui/player.dart';
import 'ui/scope.dart';
import 'ui/shell.dart';
import 'ui/sign_in_page.dart';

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

  @override
  void initState() {
    super.initState();
    _life = AppLifecycleListener(onResume: widget.app.resumed, onHide: widget.app.away, onDetach: widget.app.away);
    widget.app
      ..addListener(_onApp)
      ..onNotice = _onNotice
      ..onNews = _onNews;
    Native.listen(_fromSystem);
  }

  void _fromSystem(String what, Object? value) {
    if (what == 'open') return _open('$value');
    liveCallFromSystem?.call(what, value);
  }

  /// "The agent is done", after a call.
  Future<void> _onNotice(Json n) async {
    final app = widget.app, profile = asText(n['profile']), sid = asText(n['session_id']);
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
    final picture = widget.app.picture(asText(n['profile']));
    if (!_looking &&
        await Native.notify(asText(n['title']), asText(n['text']), page, tag: asText(n['tag']), picture: picture))
      return;
    final text = [asText(n['title']), asText(n['text'])].where((s) => s.isNotEmpty).join('\n');
    toast(text, 'ok', () {
      _open(page);
    });
  }

  void _open(String page) {
    if (widget.app.phase != Phase.signedIn || page.isEmpty || liveCallOpen) return;
    _nav.currentState?.popUntil((r) => r.isFirst);
    widget.app.router.go(page);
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
    }
    _was = app.phase;
    _gate = app.gate;
  }

  @override
  void dispose() {
    widget.app
      ..removeListener(_onApp)
      ..onNotice = null
      ..onNews = null;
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
