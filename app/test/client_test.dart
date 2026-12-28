import 'dart:io';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/api.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/core/chat_controller.dart';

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
      await expectLater(app.signIn(parseServerAddress(server.address)!, 'nope'),
          throwsA(isA<ApiException>().having((e) => e.status, 'status', 403)));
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

    test('after a lost connection it reconnects, watches again and catches up', () async {
      final c = await open();
      await server.sockets.single.close();
      await until(() => !app.online, what: 'the loss');
      expect(c.blocked, isNotNull);
      server.rows['chat-atlas']!.add({'id': 50, 'role': 'assistant', 'kind': 'assistant', 'text': 'While you were away'});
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

    test('a password change keeps this device signed in with the new token', () async {
      final c = await open();
      await expectLater(app.changePassword('nope', 'x'), throwsA(isA<ApiException>()));
      expect(app.phase, Phase.signedIn);
      final old = server.sockets.single;
      await app.changePassword(FakeServer.password, 'another-password');
      expect(tokens.token, 'hamt_new');
      await until(() => server.sockets.length == 1 && !identical(server.sockets.single, old) && c.attached,
          what: 'reconnecting');
      expect(app.phase, Phase.signedIn);
      await c.send('Still here?');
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
