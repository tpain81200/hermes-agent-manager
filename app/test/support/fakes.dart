import 'dart:async';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/core/storage.dart';
import 'package:hermes_agent_manager/live/audio_io.dart';
import 'package:hermes_agent_manager/live/live_core.dart';
import 'package:shared_preferences/shared_preferences.dart';

class FakeMic implements Mic {
  StreamController<Uint8List>? _c;
  bool? forCall;
  bool get on => _c != null;
  String? refuse;

  @override
  Future<Stream<Uint8List>> start({required bool call}) async {
    if (refuse != null) throw MicException(refuse!);
    forCall = call;
    return (_c = StreamController<Uint8List>()).stream;
  }

  @override
  Future<void> stop() async {
    final c = _c;
    _c = null;
    unawaited(c?.close());
  }

  /// [ms] of a voice-like tone, or of near silence.
  void feed(int ms, {bool voice = true}) {
    final n = kMicRate * ms ~/ 1000, d = ByteData(n * 2);
    final rnd = math.Random(1);
    for (var i = 0; i < n; i++) {
      final v = voice ? math.sin(2 * math.pi * 440 * i / kMicRate) * 6000 : (rnd.nextDouble() - .5) * 20;
      d.setInt16(i * 2, v.round(), Endian.little);
    }
    _c?.add(d.buffer.asUint8List());
  }
}

class FakeClip implements Clip {
  FakeClip(this.rate, this.faster);
  final int rate, faster;
  final _done = Completer<void>();
  int bytes = 0;
  bool stopped = false;
  final volumes = <double>[];

  @override
  void add(Uint8List pcm) {
    if (pcm.length.isOdd) throw StateError('half a sample');
    bytes += pcm.length;
  }

  @override
  void end() => Timer(Duration(milliseconds: bytes * 1000 ~/ (rate * 2) ~/ faster), _finish);

  void _finish() {
    if (!_done.isCompleted) _done.complete();
  }

  @override
  Future<void> get done => _done.future;
  @override
  set volume(double v) => volumes.add(v);
  @override
  void stop() {
    if (!_done.isCompleted) stopped = true;
    _finish();
  }
}

class FakeTrack implements Track {
  final _done = Completer<void>();
  @override
  Duration get length => const Duration(seconds: 2);
  @override
  Duration position = Duration.zero;
  @override
  bool paused = true;
  @override
  set speed(double v) {}
  @override
  void seek(Duration to) => position = to;
  @override
  Future<void> get done => _done.future;
  @override
  void stop() => _done.isCompleted ? null : _done.complete();
}

class FakeSound implements Sound {
  FakeSound({this.faster = 20});

  /// Playback speed-up.
  final int faster;
  final clips = <FakeClip>[];
  int files = 0;

  @override
  Future<void> open({required bool call}) async {}
  @override
  Clip clip(int rate) {
    final c = FakeClip(rate, faster);
    clips.add(c);
    return c;
  }

  @override
  Future<Track> openFile(Uint8List bytes) async {
    files++;
    return FakeTrack();
  }
}

class MemoryTokens implements TokenStore {
  String? token;
  bool works = true;
  @override
  Future<String?> read() async => token;
  @override
  Future<bool> write(String t) async {
    if (works) token = t;
    return works;
  }

  @override
  Future<void> clear() async => token = null;

  String? cookies;
  @override
  Future<String?> readGate() async => cookies;
  @override
  Future<void> writeGate(String? c) async => cookies = c;
}

Future<(AppState, MemoryTokens)> makeApp([Map<String, Object> prefs = const {}]) async {
  SharedPreferences.setMockInitialValues(prefs);
  final tokens = MemoryTokens();
  return (AppState(prefs: await Prefs.load(), tokens: tokens), tokens);
}

/// Waits in real time until [ok].
Future<void> until(bool Function() ok, {String what = 'condition', int ms = 5000}) async {
  final end = DateTime.now().add(Duration(milliseconds: ms));
  while (!ok()) {
    if (DateTime.now().isAfter(end)) throw TimeoutException('waiting for $what');
    await Future<void>.delayed(const Duration(milliseconds: 5));
  }
}
