import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/main.dart';
import 'package:hermes_agent_manager/ui/kit.dart';
import 'package:material_ui/material_ui.dart';

import 'support/fake_server.dart';
import 'support/fakes.dart';

void main() {
  late FakeServer server;
  late AppState app;
  late FakeMic mic;

  Future<void> settle(WidgetTester t, bool Function() ok, String what) async {
    for (var i = 0; i < 400; i++) {
      await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 10)));
      await t.pump(const Duration(milliseconds: 50));
      if (ok()) return;
    }
    fail('waiting for $what');
  }

  Future<void> launch(WidgetTester t, {Size size = const Size(400, 800), bool signedIn = true}) async {
    HttpOverrides.global = null; // the tests talk to a real server on this machine
    t.view.physicalSize = size;
    t.view.devicePixelRatio = 1;
    addTearDown(t.view.reset);
    await t.runAsync(() async {
      server = await FakeServer.start(speed: const Duration(milliseconds: 2));
      final (a, tokens) = await makeApp({if (signedIn) 'address': server.address});
      app = a;
      if (signedIn) tokens.token = FakeServer.token;
      await app.start();
    });
    mic = FakeMic();
    await t.pumpWidget(ManagerApp(app: app, mic: mic, sound: FakeSound()));
    if (signedIn) await settle(t, () => find.text('Atlas').evaluate().isNotEmpty, 'agents');
  }

  Future<void> finish(WidgetTester t) async {
    await t.pumpWidget(const SizedBox());
    await t.runAsync(() async {
      await app.signOut();
      await server.close();
    });
    await t.pump(const Duration(minutes: 6)); // time limits of finished requests
  }

  testWidgets('sign in with an address and a password', (t) async {
    await launch(t, signedIn: false);
    await t.tap(find.text('Sign in'));
    await t.pump();
    expect(find.text('Enter the address of your server.'), findsOneWidget);

    await t.enterText(find.byKey(const Key('address')), server.address);
    await t.enterText(find.byKey(const Key('password')), 'wrong');
    await t.tap(find.text('Sign in'));
    await settle(t, () => find.text('Wrong password.').evaluate().isNotEmpty, 'the refusal');

    await t.enterText(find.byKey(const Key('password')), FakeServer.password);
    await t.tap(find.text('Sign in'));
    await settle(t, () => find.text('Nova').evaluate().isNotEmpty, 'the agents');
    await finish(t);
  });

  testWidgets('warns before a password goes over plain http', (t) async {
    await launch(t, signedIn: false);
    await t.enterText(find.byKey(const Key('address')), 'http://192.0.2.7');
    await t.enterText(find.byKey(const Key('password')), 'x');
    await t.tap(find.text('Sign in'));
    await t.pumpAndSettle();
    expect(find.text('This connection is not encrypted'), findsOneWidget);
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    await finish(t);
  });

  testWidgets('a login page in front of the server asks for its code in the app', (t) async {
    await launch(t, signedIn: false);
    server.gateCode = '123456';
    await t.enterText(find.byKey(const Key('address')), server.address);
    await t.enterText(find.byKey(const Key('password')), FakeServer.password);
    await t.tap(find.text('Sign in'));
    await settle(t, () => find.byKey(const Key('gate-code')).evaluate().isNotEmpty, 'the code field');
    expect(find.text('Authenticator code'), findsOneWidget);
    await t.enterText(find.byKey(const Key('gate-code')), '000000');
    await t.tap(find.text('Continue'));
    await settle(t, () => find.text('Wrong code.').evaluate().isNotEmpty, 'the refusal');
    await t.enterText(find.byKey(const Key('gate-code')), '123456');
    await t.tap(find.text('Continue'));
    await settle(t, () => find.text('Nova').evaluate().isNotEmpty, 'the agents');
    await finish(t);
  });

  testWidgets('one tap on Talk starts the call; push to talk, mute and end work', (t) async {
    await launch(t);
    await t.tap(find.text('Talk').first);
    await settle(t, () => mic.on && find.text('Listening').evaluate().isNotEmpty, 'the call');
    await t.tap(find.text('Hands-free'));
    await t.pump();
    expect(find.text('Push to talk'), findsWidgets);
    await t.tap(find.text('Push to talk').first);
    await t.pump();
    await t.tap(find.text('Mute'));
    await t.pump();
    expect(find.text('Muted'), findsOneWidget);
    await t.tap(find.text('End'));
    await settle(t, () => !mic.on && find.text('End').evaluate().isEmpty, 'hanging up');
    await settle(t, () => server.posts['/api/live/hangup'] != null, 'telling the server');
    await settle(t, () => find.textContaining('keeps working').evaluate().isNotEmpty, 'the promise');
    server.push({
      'type': 'notice',
      'notice': {
        'id': 'n1',
        'at': DateTime.now().millisecondsSinceEpoch / 1000 + 5,
        'kind': 'done',
        'profile': 'atlas',
        'session_id': 'chat-atlas',
        'title': 'Atlas is done',
        'text': 'The report is ready.',
      },
    });
    await settle(t, () => find.textContaining('The report is ready.').evaluate().isNotEmpty, 'the notice');
    await finish(t);
  });

  testWidgets('chat: send, answer, approval by tap with a second question', (t) async {
    await launch(t);
    app.router.go('chats/atlas');
    await settle(t, () => find.textContaining('things are waiting').evaluate().isNotEmpty, 'the history');
    expect(find.text('Continue here anyway'), findsNothing);
    await t.enterText(find.byType(TextField).last, 'Run the backup check');
    await t.pump();
    await t.tap(find.byWidgetPredicate((w) => w is Ico && w.name == 'send').last);
    await settle(t, () => find.textContaining('backup --check').evaluate().isNotEmpty, 'the card');
    await t.tap(find.text('Allow once').last);
    await t.pump();
    await t.pump(const Duration(milliseconds: 400));
    expect(server.ops.where((o) => o['op'] == 'respond'), isEmpty);
    await t.tap(find.text('Allow'));
    await settle(t, () => find.textContaining('The check has finished').evaluate().isNotEmpty, 'the result');
    await finish(t);
  });

  testWidgets('settings: store a Fish Audio key; it is not shown again', (t) async {
    await launch(t);
    app.router.go('settings');
    final field = find.byWidgetPredicate((w) => w is TextField && w.decoration?.hintText == 'Paste the key');
    await settle(t, () => field.evaluate().isNotEmpty, 'settings');
    await t.ensureVisible(field);
    await t.enterText(field, 'good-key');
    await t.ensureVisible(find.text('Save and test'));
    await t.tap(find.text('Save and test'));
    await settle(t, () => find.textContaining('Works (').evaluate().isNotEmpty, 'the test');
    expect(server.fishKey, 'good-key');
    expect(find.text('good-key'), findsNothing);
    await finish(t);
  });

  testWidgets('settings: a voice counts everywhere, and an agent can have its own', (t) async {
    await launch(t);
    server.fishKey = 'good-key';
    app.router.go('settings');
    final now = find.text('Use it everywhere now');
    await settle(t, () => now.evaluate().isNotEmpty, 'settings');
    await t.ensureVisible(now);
    await t.tap(now);
    await settle(t, () => now.evaluate().isEmpty, 'the answer');
    expect(server.everywhere, isTrue);
    expect(find.textContaining('voice notes in every chat app'), findsOneWidget);
    await settle(t, () => find.text('Saved').evaluate().isEmpty, 'the message to go'); // it covers what is at the top
    await t.ensureVisible(find.text('Change').first);
    await t.tap(find.text('Change').first);
    await settle(t, () => find.text('Own Fish Audio voice').evaluate().isNotEmpty, 'the agent');
    final search = find.byWidgetPredicate((w) => w is TextField && w.decoration?.hintText == 'Search voices or paste an id').last;
    await t.ensureVisible(search);
    await t.tap(search);
    await settle(t, () => find.text('Calm narrator').evaluate().isNotEmpty, 'the voices');
    await t.ensureVisible(find.text('Calm narrator'));
    await t.tap(find.text('Calm narrator'));
    await settle(t, () => find.text('own voice').evaluate().isNotEmpty, 'the choice');
    expect(server.ownVoice.values, ['0' * 32]);
    expect(server.fishVoice, isEmpty);
    await finish(t);
  });

  testWidgets('every page opens on a phone and on a desktop', (t) async {
    for (final size in const [Size(390, 844), Size(1280, 800)]) {
      await launch(t, size: size);
      for (final page in ['home', 'live', 'chats', 'cron', 'caps', 'manage', 'claude', 'agentline', 'settings']) {
        app.router.go(page);
        await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 30)));
        await t.pump(const Duration(milliseconds: 300));
        expect(t.takeException(), isNull, reason: '$page at $size');
      }
      await finish(t);
    }
  });

  testWidgets('wide screens show the conversation beside the list', (t) async {
    await launch(t, size: const Size(1280, 800));
    app.router.go('chats');
    await settle(t, () => find.text('Trip planning').evaluate().isNotEmpty, 'the list');
    expect(find.text('Nightly check'), findsNothing); // scheduled runs are hidden
    await t.tap(find.text('Trip planning'));
    await settle(t, () => find.textContaining('ended').evaluate().isNotEmpty, 'the old conversation');
    expect(find.text('Trip planning'), findsWidgets);
    await finish(t);
  });
}
