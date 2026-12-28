import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/live/live_core.dart';

Float32List frame(double amp, [int offset = 0]) => Float32List.fromList([
  for (var i = 0; i < kFrameSamples; i++) amp * math.sin(2 * math.pi * 440 * (i + offset) / kMicRate),
]);

List<String> stream(String text, [int step = 3]) {
  final c = SentenceCutter();
  final out = <String>[];
  for (var i = 0; i < text.length; i += step) {
    out.addAll(c.feed(text.substring(i, math.min(i + step, text.length))));
  }
  return out..addAll(c.flush());
}

void main() {
  group('voice activity', () {
    test('silence and a click are not speech', () {
      final v = Vad();
      for (var i = 0; i < 100; i++) {
        expect(v.push(frame(0.0005)), isNull);
      }
      expect(v.push(frame(0.3)), isNull);
      for (var i = 0; i < 20; i++) {
        expect(v.push(frame(0.0005)), isNull);
      }
      expect(v.speaking, isFalse);
    });

    test('speech starts, keeps what came just before, and silence is counted', () {
      final v = Vad();
      for (var i = 0; i < 50; i++) {
        v.push(frame(0.0005));
      }
      final events = [for (var i = 0; i < 20; i++) v.push(frame(0.2))];
      expect(events.nonNulls, [VadEvent.start]);
      expect(v.speechMs, greaterThan(700));
      for (var i = 0; i < 25; i++) {
        v.push(frame(0.0005));
      }
      expect(v.silenceMs, 500);
      final u = v.finish();
      expect(u.duringPlayback, isFalse);
      expect(v.speaking, isFalse);
    });

    test('while the reply plays it takes longer, louder speech, and warns first', () {
      final v = Vad();
      for (var i = 0; i < 100; i++) {
        expect(v.push(frame(0.02), playing: true), isNull); // left-over echo
      }
      final events = [for (var i = 0; i < 20; i++) v.push(frame(0.3), playing: true)].nonNulls.toList();
      expect(events, [VadEvent.maybe, VadEvent.start]);
      expect(v.finish().duringPlayback, isTrue);
    });

    test('a short noise over the reply is cancelled', () {
      final v = Vad();
      final events = [
        for (var i = 0; i < 6; i++) v.push(frame(0.3), playing: true),
        for (var i = 0; i < 20; i++) v.push(frame(0.0005), playing: true),
      ].nonNulls.toList();
      expect(events, [VadEvent.maybe, VadEvent.cancel]);
    });
  });

  group('audio bytes', () {
    test('frames come out the same however the bytes are cut', () {
      final d = ByteData(kFrameSamples * 2 * 3);
      for (var i = 0; i < kFrameSamples * 3; i++) {
        d.setInt16(i * 2, (i * 37 % 65536) - 32768, Endian.little);
      }
      final bytes = d.buffer.asUint8List();
      final whole = PcmFramer().push(bytes);
      expect(whole.length, 3);
      final cut = PcmFramer();
      final parts = <Float32List>[];
      for (var i = 0; i < bytes.length; i += 7) {
        parts.addAll(cut.push(bytes.sublist(i, math.min(i + 7, bytes.length))));
      }
      expect(parts, whole);
    });

    test('halved samples are put back together', () {
      final a = PcmAligner();
      final out = [
        ...a.push([1, 2, 3]),
        ...a.push([4]),
        ...a.push([]),
        ...a.push([5, 6, 7]),
      ];
      expect(out, [1, 2, 3, 4, 5, 6]);
    });

    test('WAV header', () {
      final w = wavFromFrames([frame(0.5), frame(0.5)]);
      final d = ByteData.sublistView(w);
      expect(String.fromCharCodes(w.sublist(0, 4)), 'RIFF');
      expect(String.fromCharCodes(w.sublist(8, 16)), 'WAVEfmt ');
      expect(d.getUint32(24, Endian.little), 16000);
      expect(d.getUint32(40, Endian.little), kFrameSamples * 4);
      expect(w.length, 44 + kFrameSamples * 4);
    });
  });

  group('reply to speech', () {
    test('markdown is taken out', () {
      expect(
        speakable('## **Hello** _there_, see [the page](https://x.y/z) and `code`'),
        'Hello there, see the page and code',
      );
      expect(speakable('Go to https://example.com/a?b=c now'), 'Go to a link now');
      expect(speakable('| a | b |\n|---|---|\n| 1 | 2 |'), 'a, b 1, 2');
      expect(speakable('Done ✅ 🎉'), 'Done');
      expect(speakable('---'), '');
      expect(speakable('Kostet 5 €, größer als 3'), 'Kostet 5 €, größer als 3');
    });

    test('cuts at sentences, not at abbreviations', () {
      expect(stream('I asked Dr. Miller about it. He said yes, e.g. on Monday. Fine!'), [
        'I asked Dr. Miller about it.',
        'He said yes, e.g. on Monday.',
        'Fine!',
      ]);
    });

    test('code blocks are skipped', () {
      expect(stream('Run this command now:\n```sh\nrm -rf x. Really.\n```\nThat is all.'), [
        'Run this command now:',
        'That is all.',
      ]);
    });

    test('nothing longer than the server takes', () {
      final long = List.filled(300, 'word').join(' ');
      final out = stream(long, 11);
      expect(out.every((p) => p.length <= 401), isTrue);
      expect(out.join(' '), long);
    });

    test('knows a finished last sentence', () {
      final c = SentenceCutter()..feed('All good.');
      expect(c.settled, isTrue);
      expect((SentenceCutter()..feed('All good and')).settled, isFalse);
    });
  });

  group('what was said', () {
    test('echo of the reply is recognised, own words are not', () {
      const reply = 'You have two meetings today and the first one starts at nine.';
      expect(isEcho('two meetings today and the first', reply), isTrue);
      expect(isEcho('move the first meeting to ten please', reply), isFalse);
      expect(isEcho('stop', reply), isFalse);
    });

    test('stop phrases and open ends', () {
      expect(isStopPhrase('Okay, stop!'), isTrue);
      expect(isStopPhrase('Stop the server'), isFalse);
      expect(soundsFinished('What is on my list?'), isTrue);
      expect(soundsFinished('I would like to have the'), isFalse);
      expect(soundsFinished('First,'), isFalse);
      expect(soundsFinished(''), isFalse);
    });
  });
}
