import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/api.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/core/chat_controller.dart';
import 'package:hermes_agent_manager/live/live_call.dart';
import 'package:hermes_agent_manager/live/live_core.dart';

import 'support/fake_server.dart';
import 'support/fakes.dart';

/// The whole call against a real HTTP and WebSocket server, with a fake microphone and speaker.
void main() {
  late FakeServer server;
  late AppState app;
  late ChatController chat;
  late FakeMic mic;
  late FakeSound sound;
  late LiveCall call;
  final states = <CallState>[];
  final handed = <String>[];

  Future<void> begin({int faster = 20, bool talkOver = true, bool ptt = false}) async {
    handed.clear();
    mic = FakeMic();
    sound = FakeSound(faster: faster);
    call = LiveCall(
      chat: chat,
      mic: mic,
      sound: sound,
      transcribe: (w) => app.api.transcribe('atlas', w),
      speak: (t) => app.api.speak('atlas', t),
      pause: TurnPause.short,
      talkOver: talkOver,
      ptt: ptt,
      hangUp: (text, {required interrupted}) async {
        handed.add(text);
        return true;
      },
    );
    states.clear();
    call.addListener(() {
      if (states.isEmpty || states.last != call.state) states.add(call.state);
    });
    await call.start();
    await until(() => call.state == CallState.listening, what: 'listening');
  }

  setUp(() async {
    TestWidgetsFlutterBinding.ensureInitialized();
    HttpOverrides.global = null; // talk to the real server on this machine
    server = await FakeServer.start(speed: const Duration(milliseconds: 3));
    (app, _) = await makeApp();
    await app.signIn(parseServerAddress(server.address)!, FakeServer.password);
    await until(() => app.online && app.boot != null);
    chat = app.acquire('atlas', await app.liveSession('atlas'));
    await chat.ensureLoaded();
    await until(() => chat.attached);
  });
  tearDown(() async {
    call.dispose();
    await app.signOut();
    await server.close();
  });

  void talk() => mic
    ..feed(300, voice: false)
    ..feed(900)
    ..feed(1200, voice: false);

  Iterable<Map<String, dynamic>> liveOps() => server.ops.where((o) => o['op'] == 'live_send');

  test('talk, get an answer aloud sentence by sentence, listen again', () async {
    await begin();
    expect(mic.forCall, isTrue);
    talk();
    await until(() => server.spoken.length == 3 && call.state == CallState.listening, what: 'the answer');
    expect(liveOps().single['text'], 'What is on my list today?');
    expect(liveOps().single['interrupted'], isFalse);
    expect(server.spoken, ['You have two things today.', 'First the weekly report.', 'Then the backup check at five.']);
    expect(call.captionYou, 'What is on my list today?');
    expect(
      states,
      containsAllInOrder([CallState.hearing, CallState.transcribing, CallState.speaking, CallState.listening]),
    );
  });

  test('talking over the answer stops it and is sent as an interruption', () async {
    server.transcripts = ['What is on my list today?', 'Skip that and tell me about tomorrow'];
    await begin(faster: 1);
    talk();
    await until(() => call.state == CallState.speaking && !chat.running && sound.clips.isNotEmpty, what: 'speaking');
    talk();
    await until(() => liveOps().length == 2, what: 'the second turn');
    expect(sound.clips.first.stopped, isTrue);
    expect(liveOps().last['interrupted'], isTrue);
  });

  test('its own voice in the microphone is not taken for an answer', () async {
    server.transcripts = ['What is on my list today?', 'you have two things today'];
    await begin(faster: 1);
    talk();
    await until(() => call.state == CallState.speaking && !chat.running, what: 'speaking');
    talk();
    await until(() => server.transcribed >= 2 && call.state == CallState.speaking, what: 'speaking on');
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(liveOps().length, 1);
  });

  test('"stop" only stops the voice', () async {
    server.transcripts = ['What is on my list today?', 'Stop.'];
    await begin(faster: 1);
    talk();
    await until(() => call.state == CallState.speaking && !chat.running, what: 'speaking');
    talk();
    await until(() => call.state == CallState.listening, what: 'quiet');
    expect(liveOps().length, 1);
  });

  test('a tap on the circle stops the voice', () async {
    await begin(faster: 1, talkOver: false);
    talk();
    await until(() => call.state == CallState.speaking && !chat.running, what: 'speaking');
    talk(); // with this setting, talking does not interrupt
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(call.state, CallState.speaking);
    call.interruptSpeech();
    expect(call.speaker.busy, isFalse);
    expect(call.state, CallState.listening);
  });

  test('an approval holds the call until it is tapped', () async {
    server.transcripts = ['Check the backup please', 'yes approve it'];
    await begin();
    talk();
    await until(() => call.state == CallState.waiting, what: 'the card');
    await until(() => server.spoken.contains('I need your answer on the screen. Please tap it.'));
    talk();
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(server.transcribed, 1, reason: 'speech is not even transcribed while a card is open');
    expect(server.ops.where((o) => o['op'] == 'respond'), isEmpty);
    await chat.respond(chat.prompts.single, 'once');
    await until(
      () => server.spoken.contains('Done.') || server.spoken.any((s) => s.startsWith('Done')),
      what: 'going on',
    );
  });

  test('muting right after speaking sends what was said', () async {
    await begin();
    mic
      ..feed(300, voice: false)
      ..feed(900)
      ..feed(100, voice: false); // much shorter than the pause that ends a turn
    await until(() => call.state == CallState.hearing, what: 'hearing');
    expect(liveOps(), isEmpty);
    call.setMuted(true);
    await until(() => liveOps().length == 1, what: 'the words');
    expect(liveOps().single['text'], 'What is on my list today?');
    expect(call.muted, isTrue);
    await until(() => server.spoken.length == 3, what: 'the answer, still aloud');
    talk();
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(liveOps().length, 1, reason: 'muted hears nothing');
  });

  test('push to talk only hears while the button is held', () async {
    await begin(ptt: true);
    talk();
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(server.transcribed, 0);
    call.press();
    mic.feed(2500); // noise without any pause does not matter
    await Future<void>.delayed(const Duration(milliseconds: 350));
    expect(server.transcribed, 0);
    call.release();
    mic.feed(400, voice: false);
    await until(() => liveOps().length == 1, what: 'the turn');
    expect(call.holding, isFalse);
  });

  test('push to talk: a short tap keeps listening until the next tap', () async {
    await begin(ptt: true);
    call
      ..press()
      ..release();
    expect(call.latched, isTrue);
    mic.feed(1000);
    await Future<void>.delayed(const Duration(milliseconds: 20));
    call
      ..press()
      ..release();
    mic.feed(400, voice: false);
    await until(() => liveOps().length == 1, what: 'the turn');
  });

  test('hanging up hands over the last words, and the agent works on', () async {
    await begin();
    String? told;
    call.onHungUp = (m, {required failed}) => told = '$failed$m';
    mic
      ..feed(300, voice: false)
      ..feed(900);
    await until(() => call.state == CallState.hearing, what: 'hearing');
    call.end();
    await until(() => handed.isNotEmpty && told != null, what: 'handing over');
    expect(handed.single, 'What is on my list today?');
    expect(told, 'false');
    expect(server.ops.where((o) => o['op'] == 'interrupt'), isEmpty);
  });

  test('muted hears nothing', () async {
    await begin();
    call.setMuted(true);
    expect(call.state, CallState.muted);
    talk();
    await Future<void>.delayed(const Duration(milliseconds: 100));
    expect(server.transcribed, 0);
    call.setMuted(false);
    talk();
    await until(() => liveOps().length == 1);
  });

  test('ending the call releases the microphone; no permission ends it with a reason', () async {
    await begin();
    call.end();
    expect(mic.on, isFalse);
    call = LiveCall(
      chat: chat,
      mic: FakeMic()..refuse = 'not allowed',
      sound: FakeSound(),
      transcribe: (_) async => '',
      speak: (_) => throw StateError('no'),
    );
    await call.start();
    expect(call.ended, isTrue);
    expect(call.endMessage, 'not allowed');
  });
}
