/// Live call mode, the parts without a microphone, speaker or screen: voice activity detection, end-of-turn timing,
/// cutting a streamed reply into speakable sentences, the echo check, and WAV output.
///
/// This is the Dart twin of the web app's `live_core.js`, so both behave the same.
library;

import 'dart:math' as math;
import 'dart:typed_data';

const int kMicRate = 16000;
const int kFrameMs = 20;
const int kFrameSamples = kMicRate * kFrameMs ~/ 1000;

/// Turns arbitrary chunks of 16-bit little-endian PCM into 20 ms frames of samples between -1 and 1.
class PcmFramer {
  int? _odd;
  Float32List _frame = Float32List(kFrameSamples);
  int _n = 0;

  List<Float32List> push(Uint8List bytes) {
    final out = <Float32List>[];
    var i = 0;
    void add(int lo, int hi) {
      var v = (hi << 8) | lo;
      if (v >= 0x8000) v -= 0x10000;
      _frame[_n++] = v / 32768;
      if (_n == kFrameSamples) {
        out.add(_frame);
        _frame = Float32List(kFrameSamples);
        _n = 0;
      }
    }

    if (_odd != null && bytes.isNotEmpty) {
      add(_odd!, bytes[0]);
      _odd = null;
      i = 1;
    }
    for (; i + 1 < bytes.length; i += 2) {
      add(bytes[i], bytes[i + 1]);
    }
    if (i < bytes.length) _odd = bytes[i];
    return out;
  }
}

/// Keeps 16-bit samples whole when a network stream cuts them in half.
class PcmAligner {
  int? _odd;

  Uint8List push(List<int> chunk) {
    final held = _odd;
    final total = chunk.length + (held == null ? 0 : 1);
    final even = total & ~1;
    final all = Uint8List(total);
    var o = 0;
    if (held != null) all[o++] = held;
    all.setRange(o, total, chunk);
    _odd = total.isOdd ? all[total - 1] : null;
    return Uint8List.sublistView(all, 0, even);
  }
}

enum VadEvent {
  /// Might be speech over the reply: turn the reply down.
  maybe,

  /// It was not speech after all.
  cancel,

  /// The person is talking.
  start,
}

class Utterance {
  Utterance(this.frames, {required this.duringPlayback});
  final List<Float32List> frames;
  final bool duringPlayback;
}

/// Voice activity detection on 20 ms frames. Loudness above the rumble band is compared with a noise floor that adapts
/// to the room. While the reply is playing the bar is higher and speech must last longer, because echo cancellation
/// leaves some of the reply in the microphone.
class Vad {
  Vad([int rate = kMicRate]) : _k = math.exp(-2 * math.pi * 180 / rate);

  final double _k;
  double floor = 0.004;
  double _lp = 0;
  double level = 0;

  List<Float32List> _pre = [];
  List<Float32List> _frames = [];
  List<int> _recent = [];
  bool speaking = false;
  bool maybe = false;
  bool duringPlayback = false;
  int silenceMs = 0;

  void reset() {
    _pre = [];
    _frames = [];
    _recent = [];
    speaking = false;
    silenceMs = 0;
    maybe = false;
    duringPlayback = false;
  }

  double _rms(Float32List f) {
    var sum = 0.0, lp = _lp;
    for (final x in f) {
      lp = x + (lp - x) * _k;
      final v = x - lp;
      sum += v * v;
    }
    _lp = lp;
    return math.sqrt(sum / f.length);
  }

  /// Only the loudness, without looking for speech.
  double measure(Float32List f) => level = _rms(f);

  VadEvent? push(Float32List f, {bool playing = false}) {
    final r = measure(f);
    if (r < floor) {
      floor += (r - floor) * 0.2;
    } else if (speaking) {
      floor += (r - floor) * 0.0015;
    } else if (!playing) {
      floor += (r - floor) * 0.01;
    }
    floor = floor.clamp(0.0005, 0.05);
    if (speaking) {
      _frames.add(f);
      silenceMs = r < math.max(0.007, floor * 2) ? silenceMs + kFrameMs : 0;
      return null;
    }
    _pre.add(f);
    if (_pre.length > 35) _pre.removeAt(0); // 0.7 s, so the first syllable is not lost
    final bar = playing ? math.max(0.028, floor * 4) : math.max(0.011, floor * 3);
    _recent.add(r > bar ? 1 : 0);
    final need = playing ? 12 : 7, window = playing ? 15 : 11;
    while (_recent.length > window) {
      _recent.removeAt(0);
    }
    final hits = _recent.fold(0, (a, b) => a + b);
    if (hits >= need) {
      speaking = true;
      silenceMs = 0;
      maybe = false;
      duringPlayback = playing;
      _frames = _pre;
      _pre = [];
      _recent = [];
      return VadEvent.start;
    }
    if (playing && !maybe && hits >= 5) {
      maybe = true;
      return VadEvent.maybe;
    }
    if (maybe && hits <= 1) {
      maybe = false;
      return VadEvent.cancel;
    }
    return null;
  }

  int get speechMs => _frames.length * kFrameMs;
  List<Float32List> snapshot() => List.of(_frames);

  Utterance finish() {
    final u = Utterance(_frames, duringPlayback: duringPlayback);
    reset();
    return u;
  }
}

Uint8List _wavHeader(int dataBytes, int rate) {
  final b = ByteData(44);
  void tag(int at, String s) {
    for (var i = 0; i < s.length; i++) {
      b.setUint8(at + i, s.codeUnitAt(i));
    }
  }

  tag(0, 'RIFF');
  b.setUint32(4, 36 + dataBytes, Endian.little);
  tag(8, 'WAVEfmt ');
  b.setUint32(16, 16, Endian.little);
  b.setUint16(20, 1, Endian.little);
  b.setUint16(22, 1, Endian.little);
  b.setUint32(24, rate, Endian.little);
  b.setUint32(28, rate * 2, Endian.little);
  b.setUint16(32, 2, Endian.little);
  b.setUint16(34, 16, Endian.little);
  tag(36, 'data');
  b.setUint32(40, dataBytes, Endian.little);
  return b.buffer.asUint8List();
}

/// A mono 16-bit WAV file from raw 16-bit little-endian PCM.
Uint8List wavFromPcm(Uint8List pcm, {int rate = kMicRate}) {
  final n = pcm.length & ~1;
  return (BytesBuilder(copy: false)
        ..add(_wavHeader(n, rate))
        ..add(Uint8List.sublistView(pcm, 0, n)))
      .takeBytes();
}

/// A mono 16-bit WAV file from frames.
Uint8List wavFromFrames(List<Float32List> frames, {int rate = kMicRate}) {
  final n = frames.fold(0, (a, f) => a + f.length);
  final data = ByteData(n * 2);
  var o = 0;
  for (final f in frames) {
    for (final x in f) {
      data.setInt16(o, (x.clamp(-1.0, 1.0) * 32767).toInt(), Endian.little);
      o += 2;
    }
  }
  return wavFromPcm(data.buffer.asUint8List(), rate: rate);
}

// ---------------------------------------------------------------------------------------------- reply -> speech

final _image = RegExp(r'!\[[^\]]*\]\([^)]*\)');
final _link = RegExp(r'\[([^\]]+)\]\([^)]*\)');
final _url = RegExp(r'https?://\S+');
final _mediaLine = RegExp(r'^\s*MEDIA:.*$', multiLine: true);
final _tableRule = RegExp(r'^\s*\|?[\s:|-]*-{3,}[\s:|-]*$');
final _linePrefix = RegExp(r'^\s*(#{1,6}\s+|>\s?|[-*+•]\s+)');
final _tableRow = RegExp(r'^\s*\|(.*)\|\s*$');
final _cell = RegExp(r'\s*\|\s*');
final _inlineCode = RegExp(r'`([^`]*)`');
final _strong = RegExp(r'(\*\*|__|~~)');
final _emOpen = RegExp(r'(^|[\s(])[*_](?=\S)');
final _emClose = RegExp(r'(\S)[*_](?=[\s).,;:!?]|$)');
final _emoji = RegExp(
  '[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{2300}-\u{23FF}\u{2190}-\u{21FF}\u{FE0F}\u{200D}\u{20E3}]',
  unicode: true,
);
final _space = RegExp(r'\s+');
final _wordChar = RegExp(r'[\p{L}\p{N}]', unicode: true);

/// Markdown to words worth saying. Empty when there is nothing to say.
String speakable(String? md) {
  var t = md ?? '';
  t = t.replaceAll(_image, ' ').replaceAllMapped(_link, (m) => m[1]!);
  t = t.replaceAll(_url, 'a link').replaceAll(_mediaLine, ' ');
  t = t
      .split('\n')
      .where((l) => !_tableRule.hasMatch(l))
      .map((l) => l.replaceFirst(_linePrefix, '').replaceFirstMapped(_tableRow, (m) => m[1]!).replaceAll(_cell, ', '))
      .join('\n');
  t = t
      .replaceAllMapped(_inlineCode, (m) => m[1]!)
      .replaceAll(_strong, '')
      .replaceAllMapped(_emOpen, (m) => m[1]!)
      .replaceAllMapped(_emClose, (m) => m[1]!);
  t = t.replaceAll(_emoji, '').replaceAll(_space, ' ').trim();
  return _wordChar.hasMatch(t) ? t : '';
}

final _abbr = RegExp(
  r'(?:\b(?:mr|mrs|ms|dr|st|vs|etc|e\.g|i\.e|no|approx|jr|sr|inc)|\b[a-z]|(?:^|\n)\s*\d{1,2})\.$',
  caseSensitive: false,
);
final _sentenceEnd = RegExp('[.!?…]+["\'”’)\\]*_]*\\s+|\\n+');
final _nextEnd = RegExp('[.!?…]["\'”’)\\]]*\\s|\\n');
final _settledEnd = RegExp('[.!?…]["\'”’)\\]*_]*\\s*\$');

/// Cuts streamed text into pieces to speak: at sentence ends and line ends, and for a long opening clause also at a
/// comma. Code blocks are left out.
class SentenceCutter {
  String _buf = '';
  bool _code = false;

  void reset() {
    _buf = '';
    _code = false;
  }

  List<String> feed(String delta) {
    _buf += delta;
    final out = <String>[];
    while (true) {
      if (_code) {
        final e = _buf.indexOf('```');
        if (e < 0) {
          if (_buf.length > 2) _buf = _buf.substring(_buf.length - 2);
          break;
        }
        _buf = _buf.substring(e + 3);
        _code = false;
        continue;
      }
      final cut = _find();
      if (cut == null) break;
      final piece = speakable(_buf.substring(0, cut.at));
      _buf = _buf.substring(cut.at + (cut.fence ? 3 : 0));
      if (cut.fence) _code = true;
      if (piece.isNotEmpty) out.addAll(_split(piece));
    }
    return out;
  }

  ({int at, bool fence})? _find() {
    final b = _buf, fence = b.indexOf('```');
    for (final m in _sentenceEnd.allMatches(b)) {
      if (fence >= 0 && m.start >= fence) break;
      final s = m[0]!, end = m.end, head = b.substring(0, m.start + 1);
      if (!s.startsWith('\n') && _abbr.hasMatch(head)) continue;
      // "Yes. " waits for its neighbour when that is already here.
      if (head.trim().length < 12 && !s.contains('\n') && end < b.length && _nextEnd.hasMatch(b.substring(end)))
        continue;
      return (at: end, fence: false);
    }
    if (fence >= 0) return (at: fence, fence: true);
    if (b.length > 160) {
      final c = b.lastIndexOf(', ', 150);
      if (c > 50) return (at: c + 2, fence: false);
    }
    return null;
  }

  /// Does what is left look like a finished sentence (the stream has just gone quiet)?
  bool get settled => !_code && _settledEnd.hasMatch(_buf) && !_abbr.hasMatch(_buf.trim());

  List<String> flush() {
    final t = _code ? '' : speakable(_buf);
    reset();
    return t.isEmpty ? [] : _split(t);
  }
}

/// The server takes up to 800 characters per piece.
List<String> _split(String t) {
  final out = <String>[];
  while (t.length > 400) {
    var c = t.lastIndexOf(', ', 400);
    if (c < 100) c = t.lastIndexOf(' ', 400);
    if (c < 100) c = 400;
    out.add(t.substring(0, c + 1).trim());
    t = t.substring(c + 1).trim();
  }
  if (t.isNotEmpty) out.add(t);
  return out;
}

// ---------------------------------------------------------------------------------------------- what was said

final _apostrophe = RegExp("['’]");
final _notWord = RegExp(r'[^\p{L}\p{N}]+', unicode: true);

List<String> words(String? t) =>
    (t ?? '').toLowerCase().replaceAll(_apostrophe, '').split(_notWord).where((w) => w.isNotEmpty).toList();

/// Is this transcript just the reply coming back through the microphone? Only asked about speech heard while the reply
/// was playing. One word always counts as the person's own.
bool isEcho(String transcript, String spoken) {
  final a = words(transcript), b = words(spoken);
  if (a.length < 2 || b.isEmpty) return false;
  final pairs = <String>{for (var i = 1; i < b.length; i++) '${b[i - 1]} ${b[i]}'};
  var hit = 0;
  for (var i = 1; i < a.length; i++) {
    if (pairs.contains('${a[i - 1]} ${a[i]}')) hit++;
  }
  return hit / (a.length - 1) >= (a.length < 4 ? 1 : 0.6);
}

const _stop = {
  'stop',
  'stop it',
  'stop talking',
  'ok stop',
  'okay stop',
  'be quiet',
  'quiet',
  'shut up',
  'enough',
  'thats enough',
  'never mind',
  'nevermind',
};
bool isStopPhrase(String t) => _stop.contains(words(t).join(' '));

final Set<String> _openEnd =
    ('a about after an and as at because before but by for from if in into is like my of on or '
            'our so than that the their then to uh um er unless until was when where which while with your')
        .split(' ')
        .toSet();
final _trailing = RegExp(r'[,;:\-–—…]$|\.\.\.$');

/// Does it sound finished? A trailing "and", "the", "um" or comma means the person is still thinking.
bool soundsFinished(String? t) {
  final s = (t ?? '').trim(), w = words(s);
  return w.isNotEmpty && !_openEnd.contains(w.last) && !_trailing.hasMatch(s);
}

/// Silence that ends a turn.
enum TurnPause {
  short(500, 1100, 'Short'),
  normal(750, 1600, 'Normal'),
  long(1300, 2600, 'Long');

  const TurnPause(this.finishedMs, this.unfinishedMs, this.label);

  /// When the words so far sound finished.
  final int finishedMs;

  /// When they do not.
  final int unfinishedMs;
  final String label;
}
