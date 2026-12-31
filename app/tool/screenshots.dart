/// Pictures of the real app on a running demo server (tests/demo_server.py), at phone and desktop size.
///
///   flutter build linux --release -t tool/screenshots.dart
///   HAM_SHOTS=/some/folder HAM_ADDRESS=http://127.0.0.1:9000 HAM_PASSWORD=... [HAM_PAGES=home,chats/atlas] [HAM_THEME=light] \
///     build/linux/x64/release/bundle/hermes_agent_manager
library;

import 'dart:async';
import 'dart:io';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/rendering.dart';
import 'package:hermes_agent_manager/core/api.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/core/models.dart';
import 'package:hermes_agent_manager/core/storage.dart';
import 'package:hermes_agent_manager/live/audio_io.dart';
import 'package:hermes_agent_manager/main.dart';
import 'package:hermes_agent_manager/ui/bottom.dart';
import 'package:hermes_agent_manager/ui/live_call_page.dart';
import 'package:material_ui/material_ui.dart';
import 'package:shared_preferences/shared_preferences.dart';

const _pages = [
  'home', 'chats', 'chats/atlas', 'live', 'claude', 'claude/11111111-1111-4111-8111-111111111111', 'cron',
  'cron/job/atlas/a1b2c3d4',
  'cron/system',
  'caps',
  'caps/atlas/overview',
  'caps/atlas/skills',
  'caps/atlas/discover',
  'caps/atlas/create',
  'caps/atlas/toolsets',
  'caps/atlas/mcp',
  'caps/atlas/plugins',
  'caps/atlas/platforms',
  'manage',
  'manage/agents',
  'manage/skills/atlas',
  'manage/memory/atlas',
  'manage/config/atlas',
  'manage/system',
  'agentline',
  'agentline/atlas~nova',
  'settings',
  'call',
  'popup', //
];

class _Memory implements TokenStore {
  String? _t;
  @override
  Future<String?> read() async => _t;
  @override
  Future<bool> write(String t) async {
    _t = t;
    return true;
  }

  @override
  Future<void> clear() async => _t = null;
  @override
  Future<String?> readGate() async => null;
  @override
  Future<void> writeGate(String? cookies) async {}
}

/// Says something once: a tone, then silence.
class _Mic implements Mic {
  StreamController<Uint8List>? _c;
  Timer? _t;
  int _n = 0;

  @override
  Future<Stream<Uint8List>> start({required bool call}) async {
    final c = _c = StreamController<Uint8List>();
    _n = 0;
    _t = Timer.periodic(const Duration(milliseconds: 20), (_) {
      _n++;
      final d = ByteData(640), rnd = math.Random();
      for (var i = 0; i < 320; i++) {
        final t = (_n * 320 + i) / 16000;
        final v = _n > 75 && _n < 175 ? math.sin(2 * math.pi * 300 * t) * 7000 : (rnd.nextDouble() - .5) * 20;
        d.setInt16(i * 2, v.round(), Endian.little);
      }
      c.add(d.buffer.asUint8List());
    });
    return c.stream;
  }

  @override
  Future<void> stop() async {
    _t?.cancel();
    unawaited(_c?.close());
  }
}

class _Clip implements Clip {
  _Clip(this.rate);
  final int rate;
  final _done = Completer<void>();
  int _n = 0;
  @override
  void add(Uint8List pcm) => _n += pcm.length;
  @override
  void end() => Timer(Duration(milliseconds: _n * 1000 ~/ (rate * 2)), stop);
  @override
  Future<void> get done => _done.future;
  @override
  set volume(double v) {}
  @override
  void stop() => _done.isCompleted ? null : _done.complete();
}

class _Sound implements Sound {
  @override
  Future<void> open({required bool call}) async {}
  @override
  Clip clip(int rate) => _Clip(rate);
  @override
  Future<Track> openFile(Uint8List bytes) => throw MicException('No sound here.');
}

final _box = GlobalKey();
final _size = ValueNotifier((const Size(1280, 800), 1.0));

Future<void> _shot(String file) async {
  await WidgetsBinding.instance.endOfFrame;
  final b = _box.currentContext!.findRenderObject()! as RenderRepaintBoundary;
  final img = await b.toImage(pixelRatio: _size.value.$2);
  final png = await img.toByteData(format: ui.ImageByteFormat.png);
  await File(file).writeAsBytes(png!.buffer.asUint8List());
}

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final env = Platform.environment, out = env['HAM_SHOTS']!;
  // ignore: invalid_use_of_visible_for_testing_member
  SharedPreferences.setMockInitialValues({});
  final app = AppState(prefs: await Prefs.load(), tokens: _Memory());
  app.prefs.theme = env['HAM_THEME'] ?? 'dark';
  FlutterError.onError = (d) => stdout.writeln(
    'ERROR ${d.exceptionAsString()}\n${d.stack.toString().split('\n').where((l) => l.contains('hermes_agent')).take(4).join('\n')}',
  );
  runApp(
    Directionality(
      textDirection: TextDirection.ltr,
      child: ValueListenableBuilder(
        valueListenable: _size,
        builder: (context, s, child) => OverflowBox(
          alignment: Alignment.topLeft,
          minWidth: s.$1.width,
          maxWidth: s.$1.width,
          minHeight: s.$1.height,
          maxHeight: s.$1.height, //
          child: MediaQuery(
            data: MediaQueryData(size: s.$1, devicePixelRatio: s.$2),
            child: RepaintBoundary(key: _box, child: child),
          ),
        ),
        child: ManagerApp(app: app, mic: _Mic(), sound: _Sound()),
      ),
    ),
  );
  await app.start();
  final only = env['HAM_PAGES']?.split(',') ?? _pages;
  for (final (tag, size, ratio) in [('desktop', const Size(1280, 800), 1.0), ('phone', const Size(390, 844), 2.0)]) {
    _size.value = (size, ratio);
    if (app.phase != Phase.signedIn) {
      await Future<void>.delayed(const Duration(seconds: 1));
      await _shot('$out/app-$tag-signin.png');
      await app.signIn(parseServerAddress(env['HAM_ADDRESS']!)!, env['HAM_PASSWORD']!);
      await Future<void>.delayed(const Duration(seconds: 2));
    }
    for (final p in only) {
      stdout.writeln('$tag $p');
      if (p == 'call') {
        app.router.go('home');
        await Future<void>.delayed(const Duration(milliseconds: 500));
        final nav = _find<NavigatorState>()!;
        // ignore: use_build_context_synchronously
        unawaited(talkTo(nav.overlay!.context, 'atlas'));
        await Future<void>.delayed(const Duration(milliseconds: 1400));
        await _shot('$out/app-$tag-call-listening.png');
        await Future<void>.delayed(const Duration(milliseconds: 5000));
        await _shot('$out/app-$tag-call.png');
        nav.pop();
        await Future<void>.delayed(const Duration(milliseconds: 600));
        continue;
      }
      if (p == 'popup') {
        for (final at in ['chats/atlas', 'home']) {
          app.router.go(at);
          await Future<void>.delayed(const Duration(milliseconds: 1200));
          showNews((
            title: 'Nova',
            text: 'The weekly plan is ready. Monday starts with greetings, then ten minutes of food words, and more.',
            profile: 'nova',
            onTap: () {},
          ));
          await Future<void>.delayed(const Duration(milliseconds: 500));
          await _shot('$out/app-$tag-popup-${at.split('/').first}.png');
          clearNews();
        }
        app.router.go('chats/atlas');
        await Future<void>.delayed(const Duration(milliseconds: 800));
        app.ownerRequests = [
          OwnerRequest.from({'id': 'x', 'profile': 'nova', 'label_profile': 'Nova', 'label': 'Send a message'}),
        ];
        app.setPref((_) {}); // draws it
        showNews((title: 'Nova', text: 'And a message', profile: 'nova', onTap: () {}));
        await Future<void>.delayed(const Duration(milliseconds: 500));
        await _shot('$out/app-$tag-popup-request.png');
        app.ownerRequests = [];
        clearNews();
        continue;
      }
      app.router.go(p);
      await Future<void>.delayed(const Duration(milliseconds: 1500));
      await _shot('$out/app-$tag-${p.replaceAll('/', '_')}.png');
    }
  }
  exit(0);
}

T? _find<T extends State>() {
  T? got;
  void visit(Element e) {
    if (got != null) return;
    if (e is StatefulElement && e.state is T) {
      got = e.state as T;
    } else {
      e.visitChildren(visit);
    }
  }

  _box.currentContext!.visitChildElements(visit);
  return got;
}
