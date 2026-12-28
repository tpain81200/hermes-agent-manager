/// Speaks sentences one after the other; each starts playing while it is still being made.
library;

import 'dart:async';
import 'dart:typed_data';

import '../core/api.dart';
import 'audio_io.dart';
import 'live_core.dart';

typedef Speak = Future<SpeechStream> Function(String text);

class _Piece {
  _Piece(this.text);
  final String text;
  Clip? clip;
  StreamSubscription<List<int>>? sub;
  bool started = false, dropped = false;

  /// Loudness of each 40 ms, and when it began to play.
  final loud = <double>[];
  final clock = Stopwatch();

  /// All sound of this piece has arrived.
  bool complete = false;
}

class Speaker {
  Speaker(this._sound, this._speak, {required this.onChange, required this.onProblem});

  final Sound _sound;
  final Speak _speak;
  final void Function() onChange;
  final void Function(String message) onProblem;

  final List<String> _queue = [];
  _Piece? _playing;

  /// The next sentence, fetched while the current one plays so there is no gap.
  _Piece? _next;
  bool paused = false;
  int _failures = 0;

  /// Sound is coming out right now.
  bool get audible => _playing?.started ?? false;
  bool get busy => _queue.isNotEmpty || _playing != null || _next != null;
  String get nowSaying => audible ? _playing!.text : '';

  /// How loud the voice is right now, 0 to 1.
  double get loudness {
    final p = _playing;
    if (p == null || !p.started) return 0;
    final i = p.clock.elapsedMilliseconds ~/ 40;
    return i < p.loud.length ? p.loud[i] : 0;
  }

  void _measure(_Piece p, Uint8List pcm) {
    final step = (_rate[p] ?? 24000) * 40 ~/ 1000;
    final d = ByteData.sublistView(pcm);
    for (var i = 0; i < pcm.length ~/ 2; i += step) {
      var top = 0;
      for (var k = i; k < i + step && k * 2 + 1 < pcm.length; k += 8) {
        final v = d.getInt16(k * 2, Endian.little).abs();
        if (v > top) top = v;
      }
      p.loud.add((top / 23000).clamp(0, 1));
    }
  }

  void say(String text) {
    _queue.add(text);
    _pump();
  }

  void _pump() {
    if (paused) return;
    if (_playing == null) {
      final n = _next;
      if (n != null) {
        _next = null;
        _playing = n;
        // It could not be heard before its turn: play what has arrived and go on.
        _flushHeld(n);
      } else if (_queue.isNotEmpty) {
        unawaited(_fetch(_playing = _Piece(_queue.removeAt(0))));
      }
    }
    final p = _playing;
    if (p != null && p.complete && _next == null && _queue.isNotEmpty) {
      unawaited(_fetch(_next = _Piece(_queue.removeAt(0))));
    }
    onChange();
  }

  final _held = <_Piece, List<({List<int> data, bool end})>>{};
  final _rate = <_Piece, int>{};

  Future<void> _fetch(_Piece p) async {
    try {
      final s = await _speak(p.text);
      if (p.dropped) {
        unawaited(s.bytes.listen(null).cancel());
        return;
      }
      _rate[p] = s.rate;
      final align = PcmAligner();
      p.sub = s.bytes.listen(
        (d) => _data(p, align.push(d)),
        onDone: () => _end(p),
        onError: (Object _) => _end(p),
        cancelOnError: true,
      );
    } on ApiException catch (e) {
      if (p.dropped) return;
      if (++_failures == 1) {
        onProblem(
          e.status == 503
              ? 'No voice is available. The answer is in the chat.'
              : 'Could not speak that part. It is in the chat.',
        );
      }
      _end(p);
    }
  }

  void _data(_Piece p, List<int> pcm) {
    if (p.dropped || pcm.isEmpty) return;
    if (!identical(p, _playing)) {
      (_held[p] ??= []).add((data: pcm, end: false));
      return;
    }
    _failures = 0;
    final clip = p.clip ??= _sound.clip(_rate[p] ?? 24000)..done.then((_) => _finished(p));
    final data = pcm is Uint8List ? pcm : Uint8List.fromList(pcm);
    clip.add(data);
    _measure(p, data);
    if (!p.started) {
      p.started = true;
      p.clock.start();
      onChange();
    }
  }

  void _end(_Piece p) {
    if (p.dropped) return;
    p.complete = true;
    if (!identical(p, _playing)) {
      (_held[p] ??= []).add((data: const [], end: true));
      return;
    }
    final clip = p.clip;
    if (clip == null) {
      _finished(p); // nothing to hear
    } else {
      clip.end();
      _pump();
    }
  }

  void _flushHeld(_Piece p) {
    for (final h in _held.remove(p) ?? const <({List<int> data, bool end})>[]) {
      h.end ? _end(p) : _data(p, h.data);
    }
  }

  void _finished(_Piece p) {
    _rate.remove(p);
    if (!identical(p, _playing) || p.dropped) return;
    _playing = null;
    _pump();
  }

  void _drop(_Piece? p) {
    if (p == null) return;
    p.dropped = true;
    unawaited(p.sub?.cancel());
    p.clip?.stop();
    _held.remove(p);
    _rate.remove(p);
  }

  void duck(bool yes) => _playing?.clip?.volume = yes ? 0.15 : 1;

  /// Silence now. What was not heard to the end stays queued, so a cough does not lose the reply.
  void pause() {
    if (paused) return;
    paused = true;
    final again = [_playing?.text, _next?.text].nonNulls;
    _queue.insertAll(0, again);
    _drop(_playing);
    _drop(_next);
    _playing = _next = null;
    onChange();
  }

  void resume() {
    paused = false;
    _pump();
  }

  void clear() {
    pause();
    _queue.clear();
    paused = false;
    onChange();
  }
}
