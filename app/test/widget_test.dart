import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/main.dart';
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
    await t.tap(find.text('Connect'));
    await t.pump();
    expect(find.text('Enter the address of your server.'), findsOneWidget);

    await t.enterText(find.byKey(const Key('address')), server.address);
    await t.enterText(find.byKey(const Key('password')), 'wrong');
    await t.tap(find.text('Connect'));
    await settle(t, () => find.text('Wrong password.').evaluate().isNotEmpty, 'the refusal');

    await t.enterText(find.byKey(const Key('password')), FakeServer.password);
    await t.tap(find.text('Connect'));
    await settle(t, () => find.text('Nova').evaluate().isNotEmpty, 'the agents');
    await finish(t);
  });

  testWidgets('warns before a password goes over plain http', (t) async {
    await launch(t, signedIn: false);
    await t.enterText(find.byKey(const Key('address')), 'http://192.0.2.7');
    await t.enterText(find.byKey(const Key('password')), 'x');
    await t.tap(find.text('Connect'));
    await t.pumpAndSettle();
    expect(find.text('This connection is not encrypted'), findsOneWidget);
    await t.tap(find.text('Cancel'));
    await t.pumpAndSettle();
    await finish(t);
  });

  testWidgets('one tap on Live at an agent starts the call; mute and end work', (t) async {
    await launch(t);
    expect(find.text('Live'), findsNWidgets(3)); // one per agent, and the tab
    await t.tap(find.widgetWithText(FilledButton, 'Live').first);
    await settle(t, () => mic.on && find.text('Listening').evaluate().isNotEmpty, 'the call');
    await t.tap(find.byTooltip('Mute'));
    await t.pump();
    expect(find.text('Muted'), findsOneWidget);
    await t.tap(find.byTooltip('End'));
    await settle(t, () => find.byTooltip('End').evaluate().isEmpty, 'hanging up');
    expect(mic.on, isFalse);
    await finish(t);
  });

  testWidgets('chat: send, answer, approval by tap with a second question', (t) async {
    await launch(t);
    await t.tap(find.text('Atlas'));
    await settle(t, () => find.textContaining('Good morning').evaluate().isNotEmpty, 'the history');
    await t.enterText(find.byType(TextField).last, 'Run the backup check');
    await t.pump();
    await t.tap(find.byTooltip('Send'));
    await settle(t, () => find.text('Approval needed').evaluate().isNotEmpty, 'the card');
    await t.tap(find.text('Allow once').last);
    await t.pump();
    await t.pump(const Duration(milliseconds: 400));
    expect(find.text('Approve this action?'), findsOneWidget);
    expect(server.ops.where((o) => o['op'] == 'respond'), isEmpty);
    await t.tap(find.text('Allow'));
    await settle(t, () => find.textContaining('The check has finished').evaluate().isNotEmpty, 'the result');
    expect(find.text('Approval needed'), findsNothing);
    await finish(t);
  });

  testWidgets('settings: paste a Fish Audio key and choose a voice', (t) async {
    await launch(t);
    await t.tap(find.text('Settings'));
    await settle(t, () => find.byKey(const Key('fish-key')).evaluate().isNotEmpty, 'settings');
    await t.enterText(find.byKey(const Key('fish-key')), 'good-key');
    await t.tap(find.text('Save'));
    await settle(t, () => find.text('Key saved. Fish Audio works.').evaluate().isNotEmpty, 'the test');
    expect(server.fishKey, 'good-key');
    expect(find.text('good-key'), findsNothing);
    await t.tap(find.text('Fish Audio voice'));
    await settle(t, () => find.text('Calm narrator').evaluate().isNotEmpty, 'voices');
    await t.tap(find.text('Calm narrator'));
    await settle(t, () => server.fishVoice.isNotEmpty, 'saving');
    expect(server.fishVoice, '0' * 32);
    await finish(t);
  });

  testWidgets('wide screens show the conversation beside the list', (t) async {
    await launch(t, size: const Size(1280, 800));
    expect(find.byType(NavigationRail), findsOneWidget);
    await t.tap(find.text('Chats'));
    await t.pump();
    expect(find.text('Nightly check'), findsNothing); // scheduled runs are hidden
    await t.tap(find.text('Trip planning'));
    await settle(t, () => find.textContaining('has ended').evaluate().isNotEmpty, 'the old conversation');
    expect(find.text('Trip planning'), findsOneWidget);
    await finish(t);
  });
}
