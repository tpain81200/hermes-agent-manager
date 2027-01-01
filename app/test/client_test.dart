import 'dart:io';
import 'dart:typed_data';

import 'package:hermes_agent_manager/core/native.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/api.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/core/chat_controller.dart';
import 'package:hermes_agent_manager/core/gate.dart';
import 'package:hermes_agent_manager/core/models.dart';

import 'support/fake_server.dart';
import 'support/fakes.dart';

void main() {
  group('address', () {
    test('what people type', () {
      expect('${parseServerAddress(' my-host.example.com ')}', 'https://my-host.example.com');
      expect('${parseServerAddress('https://my-host.example.com/chats?x=1#y')}', 'https://my-host.example.com');
      expect('${parseServerAddress('localhost:9121')}', 'http://localhost:9121');
      expect('${parseServerAddress('127.0.0.1:9121')}', 'http://127.0.0.1:9121');
      expect('${parseServerAddress('http://192.0.2.7:9121/')}', 'http://192.0.2.7:9121');
      for (final bad in ['', '  ', 'ftp://x', 'https://', 'https://user:pw@host', 'two words']) {
        expect(parseServerAddress(bad), isNull, reason: bad);
      }
    });

    test('only plain http to another device is unprotected', () {
      expect(isUnprotected(Uri.parse('http://192.0.2.7')), isTrue);
      expect(isUnprotected(Uri.parse('http://127.evil.example')), isTrue);
      expect(isUnprotected(Uri.parse('http://127.0.0.1:1')), isFalse);
      expect(isUnprotected(Uri.parse('https://192.0.2.7')), isFalse);
    });
  });

  group('with a server', () {
    late FakeServer server;
    late AppState app;
    late MemoryTokens tokens;

    setUp(() async {
      TestWidgetsFlutterBinding.ensureInitialized();
      HttpOverrides.global = null; // talk to the real server on this machine
      server = await FakeServer.start(speed: const Duration(milliseconds: 2));
      (app, tokens) = await makeApp();
    });
    tearDown(() async {
      await app.signOut();
      await server.close();
    });

    Future<ChatController> open([String sid = 'chat-atlas']) async {
      await app.signIn(parseServerAddress(server.address)!, FakeServer.password);
      await until(() => app.online && app.boot != null, what: 'sign-in');
      final c = app.acquire('atlas', sid);
      await c.ensureLoaded();
      await until(() => c.attached, what: 'watch');
      return c;
    }

    test('wrong password, then the right one; the token is kept, the password is not', () async {
      await expectLater(
        app.signIn(parseServerAddress(server.address)!, 'nope'),
        throwsA(isA<ApiException>().having((e) => e.status, 'status', 403)),
      );
      expect(app.phase, isNot(Phase.signedIn));
      await app.signIn(parseServerAddress(server.address)!, FakeServer.password);
      expect(tokens.token, FakeServer.token);
      expect(app.prefs.address, server.address);
      await until(() => app.agents.length == 2 && app.sessionsLoaded);
      expect(app.agents.first.label, 'Atlas');
      expect(app.sessions.where((s) => s.pinned).length, 2);
    });

    test('a device without secure storage still signs in', () async {
      tokens.works = false;
      await app.signIn(parseServerAddress(server.address)!, FakeServer.password);
      expect(app.phase, Phase.signedIn);
      expect(app.notice, contains('sign in again'));
    });

    test('history loads, a sent message streams and becomes stored rows exactly once', () async {
      final c = await open();
      expect(c.rows.map((r) => r.kind), ['user', 'assistant', 'tool_result']);
      var streamed = false, toolSeen = false;
      c.addListener(() {
        streamed |= c.reply != null && !c.reply!.complete && c.reply!.text.isNotEmpty;
        toolSeen |= c.reply?.tools.any((t) => t.name == 'notes.search') ?? false;
      });
      await c.send('What is up?');
      await until(() => c.rows.last.text.startsWith('You have two things') && c.reply == null && !c.running);
      expect(streamed, isTrue);
      expect(toolSeen, isTrue);
      expect(c.outgoing, isEmpty);
      expect(c.rows.where((r) => r.text == 'What is up?').length, 1);
      expect(c.rows.where((r) => r.text.startsWith('You have two things')).length, 1);
    });

    test('an approval waits for an answer; live speech cannot give it', () async {
      final c = await open();
      await c.send('Please check the backup');
      await until(() => c.prompts.isNotEmpty);
      expect(c.prompts.single.command, 'backup --check');
      await expectLater(c.sendLive('yes do it', interrupted: false), throwsA(isA<ApiException>()));
      expect(c.outgoing, isEmpty);
      await c.respond(c.prompts.single, 'once');
      await until(() => c.prompts.isEmpty && c.rows.last.text.startsWith('Done.'));
      expect(server.ops.lastWhere((o) => o['op'] == 'respond')['answer'], 'once');
    });

    test('attachments: images by handle, documents by note, bad files refused', () async {
      final c = await open();
      await c.attach('photo.PNG', Uint8List.fromList([1, 2, 3]));
      await c.attach('plan.pdf', Uint8List.fromList([1, 2, 3]));
      await expectLater(c.attach('tool.exe', Uint8List(3)), throwsA(isA<ApiException>()));
      await expectLater(c.attach('big.png', Uint8List(11 * 1024 * 1024)), throwsA(isA<ApiException>()));
      expect(c.attachments.length, 2);
      await c.send('Look');
      final op = server.ops.lastWhere((o) => o['op'] == 'send');
      expect(op['attachments'], hasLength(1));
      expect(op['text'], startsWith('Look\n\n[The user sent a document: \'plan.pdf\''));
      expect(c.attachments, isEmpty);
    });

    test('a voice note is uploaded as WAV and settles into its row', () async {
      final c = await open();
      await c.sendVoice(Uint8List.fromList(List.filled(100, 0)), 1.25);
      final body = server.posts['/api/chat/voice']!.single;
      expect(body['mime'], 'audio/wav');
      await until(() => c.outgoing.isEmpty && c.rows.any((r) => r.voice != null));
    });

    group('sub-agents', () {
      const kid = {'session_id': 'k1', 'subagent_id': 's1', 'status': 'running'};
      setUp(() {
        ChatController.subagentPause = const Duration(milliseconds: 40);
        server.helpers = [kid];
      });
      void done() => server.helpers = [
        {...kid, 'status': 'finished'},
      ];

      test('a failed request in between does not leave "working" on the screen', () async {
        final c = await open();
        await until(() => c.subagentsRunning == 1, what: 'the helper');
        server.helpersFail = true;
        final asked = server.helpersAsked;
        await until(() => server.helpersAsked > asked + 1, what: 'asking on');
        done();
        server.helpersFail = false;
        await until(() => c.subagentsRunning == 0, what: 'its end');
        final after = server.helpersAsked;
        await Future<void>.delayed(const Duration(milliseconds: 200));
        expect(server.helpersAsked, after); // nothing left to ask about
      });

      test('its end counts at once, although another one keeps talking', () async {
        ChatController.subagentPause = const Duration(seconds: 30);
        final c = await open();
        await until(() => c.subagentsRunning == 1);
        done();
        void tell(String type) => server.push({
          'type': 'event',
          'profile': 'atlas',
          'session_id': 'chat-atlas',
          'event': {'type': type, 'payload': <String, Object>{}},
        });
        tell('subagent.complete');
        tell('subagent.tool');
        await until(() => c.subagentsRunning == 0, what: 'its end');
      });

      for (final how in ['a new connection', 'coming back to the app']) {
        test('$how asks again', () async {
          ChatController.subagentPause = const Duration(seconds: 30);
          final c = await open();
          await until(() => c.subagentsRunning == 1);
          done();
          how == 'a new connection' ? await server.sockets.single.close() : app.resumed();
          await until(() => c.subagentsRunning == 0, what: 'its end');
        });
      }
    });

    test('read state: kept by the server, told to every device, also with an older server', () async {
      await open();
      Session main() => app.sessions.firstWhere((s) => s.profile == 'atlas' && s.pinned);
      expect(app.unread(main()), isFalse);
      Future<void> news(num at, {String role = 'assistant'}) async {
        server.rows['chat-atlas']!.add({
          'id': 60 + at.toInt() % 100,
          'role': role,
          'kind': role,
          'text': 'At $at',
          'ts': at,
        });
        await app.loadSessions();
      }

      await news(1767250010.0);
      expect(app.unread(main()), isTrue);
      server.push({'type': 'read', 'profile': 'atlas', 'at': 1767250010.0}); // read on another device
      await until(() => !app.unread(main()), what: 'the other device');
      await news(1767250020.0, role: 'user');
      expect(app.unread(main()), isFalse); // own words
      await news(1767250030.0);
      app.markRead('atlas', 'other', 1767250030.0);
      expect(app.unread(main()), isTrue); // that is not the main conversation
      app.markRead('atlas', 'chat-atlas', 1767250030.0);
      expect(app.unread(main()), isFalse);
      await until(() => server.readAt['atlas'] == 1767250030.0, what: 'the server');
      server.keepsRead = false;
      await news(1767250040.0);
      expect(app.unread(main()), isTrue);
      app.markRead('atlas', 'chat-atlas', 1767250040.0);
      await until(() => server.posts['/api/chat/read']!.length == 2);
      expect(app.unread(main()), isFalse);
    });

    test('after a lost connection it reconnects, watches again and catches up', () async {
      final c = await open();
      await server.sockets.single.close();
      await until(() => !app.online, what: 'the loss');
      expect(c.blocked, isNotNull);
      server.rows['chat-atlas']!.add({
        'id': 50,
        'role': 'assistant',
        'kind': 'assistant',
        'text': 'While you were away',
      });
      await until(() => c.attached && c.rows.last.id == 50, what: 'catching up');
      expect(c.blocked, isNull);
    });

    test('when the server ends the sign-in, the app forgets the token', () async {
      await open();
      server.tokenValid = false;
      await app.loadBoot();
      await until(() => app.phase == Phase.signedOut);
      expect(tokens.token, isNull);
      expect(app.notice, contains('sign in again'));
    });

    test('a login page in front of the server: code in the app, cookie kept and sent everywhere', () async {
      server.gateCode = '123456';
      final base = parseServerAddress(server.address)!;
      late GateRequired gate;
      try {
        await app.signIn(base, FakeServer.password);
        fail('the gate was not noticed');
      } on GateRequired catch (g) {
        gate = g;
      }
      expect(server.posts['/api/token'], isNull);
      final form = await app.gateForm(base, gate);
      expect((form.label, form.digits), ('Authenticator code', 6));
      expect(await app.gateAnswer(base, form, '000000'), 'Wrong code.');
      expect(await app.gateAnswer(base, form, '123456'), isNull);
      expect(tokens.cookies, contains('open1'));

      final stops = server.gateStops;
      final c = await open(); // requests and the WebSocket
      await c.send('Hello');
      final speech = await app.api.speak('atlas', 'Hello.'); // a stream
      await speech.bytes.drain<void>();
      expect(server.gateStops, stops);

      // The next start of the app needs no code.
      final (again, _) = await makeApp({'address': server.address});
      (again.tokens as MemoryTokens)
        ..token = tokens.token
        ..cookies = tokens.cookies;
      await again.start();
      await until(() => again.online && again.boot != null, what: 'the second start');
      await again.signOut();
    });

    test('when the gate closes again, the app asks for a code and stays signed in', () async {
      server.gateCode = '123456';
      final base = parseServerAddress(server.address)!;
      Future<void> code(GateRequired g) async =>
          expect(await app.gateAnswer(base, await app.gateForm(base, g), '123456'), isNull);
      try {
        await app.signIn(base, FakeServer.password);
      } on GateRequired catch (g) {
        await code(g);
      }
      final c = await open();
      server.gateRound = 2;
      await server.sockets.single.close();
      await until(() => app.gate != null, what: 'the gate', ms: 15000);
      expect(app.phase, Phase.signedIn);
      expect(tokens.token, FakeServer.token);
      await code(app.gate!);
      expect(app.gate, isNull);
      await until(() => c.attached, what: 'going on', ms: 15000);
    });

    test('gate cookies stay with their server', () {
      final jar = CookieJar('https://a.example.com')..take('x=1; Path=/; Secure; Max-Age=60');
      expect(jar.header(Uri.parse('https://a.example.com/api')), 'x=1');
      expect(jar.header(Uri.parse('wss://a.example.com/ws')), 'x=1');
      for (final other in ['http://a.example.com', 'https://b.example.com', 'https://a.example.com:444']) {
        expect(jar.header(Uri.parse(other)), isNull, reason: other);
      }
      expect(CookieJar.decode('https://b.example.com', jar.encode()).isEmpty, isTrue);
      expect(CookieJar.decode('https://a.example.com', jar.encode()).isEmpty, isFalse);
      jar.take('x=; Max-Age=0');
      expect(jar.isEmpty, isTrue);
      const evil = '<form method="post" action="https://evil.example/x"><input name="code"></form>';
      expect(GateForm.read(Uri.parse('https://a.example.com/login'), evil), isNull);
    });

    test('a password change keeps this device signed in with the new token', () async {
      final c = await open();
      await expectLater(app.changePassword('nope', 'x'), throwsA(isA<ApiException>()));
      expect(app.phase, Phase.signedIn);
      final old = server.sockets.single;
      await app.changePassword(FakeServer.password, 'another-password');
      expect(tokens.token, 'hamt_new');
      await until(
        () => server.sockets.length == 1 && !identical(server.sockets.single, old) && c.attached,
        what: 'reconnecting',
      );
      expect(app.phase, Phase.signedIn);
      await c.send('Still here?');
    });

    test('an iPhone: the server learns its token, each change, and that it is gone', () async {
      List<Object?> last() => [
        for (final k in const ['token', 'news', 'calls']) server.pushDevices.lastOrNull?[k],
      ];
      app.push.token({'token': 'aa', 'app': 'com.example.app', 'sandbox': false}); // before the sign-in: kept
      await app.signIn(parseServerAddress(server.address)!, FakeServer.password);
      await until(() => server.pushDevices.isNotEmpty, what: 'the token');
      expect(server.pushDevices.first, {
        'token': 'aa',
        'app': 'com.example.app',
        'sandbox': false,
        'news': true,
        'calls': true,
      });
      expect(app.push.on, isFalse); // the server has no key
      await until(() => app.online && server.sockets.isNotEmpty, what: 'the connection');

      server.pushKeys.add({});
      server.push({'type': 'settings'}); // a key was stored
      await until(() => app.push.on, what: 'push');

      app.push.token({'token': 'bb', 'app': 'com.example.app', 'sandbox': false});
      await until(() => '${last()}' == '[bb, true, true]', what: 'the new token');
      app.prefs.news = false;
      app.applyNews();
      app.prefs.notify = false;
      app.applyNews();
      await until(() => server.pushDevices.last.isEmpty && !app.push.on, what: 'the end');
      app.prefs.notify = true;
      app.applyNews();
      await until(() => '${last()}' == '[bb, false, true]' && app.push.on, what: 'calls only');

      // While the server cannot answer, the app tells what it can itself, and asks again later.
      server.pushAnswers = false;
      await app.push.tell();
      expect(app.push.on, isFalse);
      server.pushAnswers = true;
      await app.push.tell();
      expect(app.push.on, isTrue);

      // A new password means a new sign-in, which the server has to know for this phone.
      final before = server.pushDevices.length;
      await app.changePassword(FakeServer.password, 'another-password');
      await until(() => server.pushDevices.length > before, what: 'the phone under the new sign-in');

      await app.signOut();
      expect(server.pushDevices.last, isEmpty);
      expect(app.push.on, isFalse);
    });

    test('an iPhone signs out without a connection', () async {
      await app.signIn(parseServerAddress(server.address)!, FakeServer.password);
      server.pushKeys.add({});
      app.push.token({'token': 'aa', 'app': 'com.example.app', 'sandbox': true});
      await until(() => app.push.on, what: 'push');
      final calls = <Object?>[];
      const channel = MethodChannel('hermes_agent_manager/native');
      final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
      messenger.setMockMethodCallHandler(channel, (c) async {
        if (c.method == 'push') calls.add((c.arguments as Map)['on']);
        return null;
      });
      Native.likePhone = true;
      addTearDown(() {
        Native.likePhone = false;
        messenger.setMockMethodCallHandler(channel, null);
      });
      await server.close();
      await app.signOut();
      expect((app.phase, tokens.token, app.push.on), (Phase.signedOut, null, false));
      expect(calls, [false]); // iOS gives the token up, so Apple refuses it from now on
    });

    test('an ended conversation is read-only', () async {
      final c = await open('old-1');
      expect(c.canSend, isFalse);
      await expectLater(c.send('hi'), throwsA(isA<ApiException>()));
    });

    test('a server that is not there gives a readable error', () async {
      final other = await FakeServer.start();
      final gone = other.address;
      await other.close();
      await expectLater(app.signIn(parseServerAddress(gone)!, 'x'), throwsA(isA<ApiException>()));
    });
  });
}
