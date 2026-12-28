import 'dart:async';

import 'package:material_ui/material_ui.dart';

import 'core/app_state.dart';
import 'core/storage.dart';
import 'live/audio_io.dart';
import 'ui/common.dart';
import 'ui/shell.dart';
import 'ui/sign_in_page.dart';
import 'ui/theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final app = AppState(prefs: await Prefs.load(), tokens: SecureTokenStore());
  unawaited(app.start());
  runApp(ManagerApp(app: app, mic: DeviceMic(), sound: DeviceSound()));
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
  late final _life = AppLifecycleListener(onResume: widget.app.resumed);
  final _nav = GlobalKey<NavigatorState>();
  Phase? _was;

  @override
  void initState() {
    super.initState();
    _life;
    widget.app.addListener(_onApp);
  }

  /// Signed out while a chat or a call was open: close them.
  void _onApp() {
    final now = widget.app.phase;
    if (_was == Phase.signedIn && now == Phase.signedOut) _nav.currentState?.popUntil((r) => r.isFirst);
    _was = now;
  }

  @override
  void dispose() {
    widget.app.removeListener(_onApp);
    _life.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AppScope(
        app: widget.app,
        mic: widget.mic,
        sound: widget.sound,
        child: Builder(builder: (context) {
          final app = AppScope.of(context);
          return MaterialApp(
            title: 'Hermes Agent Manager App',
            debugShowCheckedModeBanner: false,
            navigatorKey: _nav,
            theme: appTheme(Brightness.light),
            darkTheme: appTheme(Brightness.dark),
            themeMode: switch (app.prefs.theme) {
              'light' => ThemeMode.light,
              'system' => ThemeMode.system,
              _ => ThemeMode.dark,
            },
            home: switch (app.phase) {
              Phase.starting => const Scaffold(body: Center(child: CircularProgressIndicator())),
              Phase.signedOut => const SignInPage(),
              Phase.signedIn => const Shell(),
            },
          );
        }),
      );
}
