import 'dart:convert';
import 'dart:io';
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:desktop_drop/desktop_drop.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/app_state.dart';
import 'package:hermes_agent_manager/core/native.dart';
import 'package:hermes_agent_manager/core/updates.dart';
import 'package:hermes_agent_manager/main.dart';
import 'package:hermes_agent_manager/ui/apple_push_row.dart';
import 'package:hermes_agent_manager/ui/bottom.dart';
import 'package:hermes_agent_manager/ui/dialogs.dart';
import 'package:hermes_agent_manager/ui/kit.dart';
import 'package:hermes_agent_manager/ui/parts.dart';
import 'package:hermes_agent_manager/ui/picture.dart';
import 'package:hermes_agent_manager/ui/settings_view.dart';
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

  /// Scrolls there first; messages at the top would cover it.
  Future<void> press(WidgetTester t, Finder f) async {
    clearToasts();
    FocusManager.instance.primaryFocus?.unfocus();
    await t.pump(const Duration(milliseconds: 400));
    await Scrollable.ensureVisible(t.element(f), alignment: 0.5);
    await t.pump(const Duration(milliseconds: 100));
    await t.tap(f);
    await t.pump();
  }

  Future<void> finish(WidgetTester t) async {
    clearToasts();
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
    app.router.go('home'); // in the chat itself no card is needed
    await settle(t, () => !app.isOpen('atlas', 'chat-atlas'), 'home');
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

  for (final (source, line) in [
    ('ham', null),
    ('telegram', 'Part of your Telegram chat · replies arrive here and in Telegram'),
  ]) {
    testWidgets('under the composer of a $source conversation: ${line ?? 'nothing'}', (t) async {
      await launch(t);
      server.chatSource = source;
      app.router.go('chats/atlas');
      await settle(t, () => find.byKey(const Key('message')).evaluate().isNotEmpty, 'the composer');
      await t.pump(const Duration(milliseconds: 200));
      expect(find.textContaining('arrive'), line == null ? findsNothing : findsOneWidget);
      if (line != null) expect(find.text(line), findsOneWidget);
      expect(find.text('Sends into this Hermes session'), findsNothing);
      expect(find.textContaining('App chat'), findsNothing);
      expect(find.textContaining('App conversation'), findsNothing);
      await finish(t);
    });
  }

  testWidgets('a file dropped anywhere on the open chat is attached', (t) async {
    await launch(t, size: const Size(1280, 800));
    app.router.go('chats/atlas');
    await settle(t, () => find.byKey(const Key('message')).evaluate().isNotEmpty, 'the composer');

    final area = find.byType(DropTarget);
    expect(area, findsOneWidget);
    final rect = t.getRect(area);
    // the whole pane below the app's top bar: head, messages and composer
    expect(rect.height, greaterThan(700));
    expect(rect.bottom, 800);

    final target = t.widget<DropTarget>(area);
    target.onDragEntered!(DropEventDetails(localPosition: Offset.zero, globalPosition: Offset.zero));
    await t.pump();
    expect(find.text('Drop to attach'), findsOneWidget);
    expect(find.text('Images and documents'), findsOneWidget);
    target.onDragDone!(
      DropDoneDetails(
        files: [
          DropItemFile.fromData(Uint8List.fromList([1, 2, 3]), path: 'shot.png', name: 'shot.png'),
        ],
        localPosition: Offset.zero,
        globalPosition: Offset.zero,
      ),
    );
    await settle(t, () => find.textContaining('shot.png').evaluate().isNotEmpty, 'the attachment');
    expect(find.text('Drop to attach'), findsNothing);
    await finish(t);
  });

  testWidgets('phone: a chat that was read is not bold in the list, whatever arrived while it was open', (t) async {
    await launch(t);
    app.router.go('chats');
    bool bold() => t
        .widgetList<Text>(find.byType(Text))
        .any((x) => (x.data ?? '').startsWith('News') && x.style?.fontWeight == FontWeight.w600);
    void news(int id) {
      final row = {'id': id, 'role': 'assistant', 'kind': 'assistant', 'text': 'News $id', 'ts': 1767250000.0 + id};
      server.rows['chat-atlas']!.add(row);
      server.push({
        'type': 'rows',
        'profile': 'atlas',
        'session_id': 'chat-atlas',
        'rows': [row],
      });
      server.push({'type': 'sessions_changed'});
    }

    await settle(t, () => find.text('LIVE AGENT SESSIONS').evaluate().isNotEmpty && app.sessionsLoaded, 'the list');
    news(50);
    await settle(t, bold, 'the news in the list');
    app.router.go('chats/atlas');
    await settle(t, () => find.textContaining('News 50').evaluate().isNotEmpty, 'the chat');
    news(51);
    await settle(t, () => find.textContaining('News 51').evaluate().isNotEmpty, 'the next message');
    app.router.go('chats');
    await settle(t, () => app.sessions.any((s) => s.lastMessage == 'News 51'), 'the new list');
    await t.pump(const Duration(seconds: 1));
    expect(find.text('News 51'), findsOneWidget);
    expect(bold(), isFalse);
    await settle(t, () => server.readAt['atlas'] == 1767250051.0, 'that the server knows');
    // In the background nothing is read.
    app.router.go('chats/atlas');
    await settle(t, () => find.textContaining('News 51').evaluate().isNotEmpty, 'the chat');
    app.away();
    news(52);
    await settle(t, () => find.textContaining('News 52').evaluate().isNotEmpty, 'a message in the background');
    expect(server.readAt['atlas'], 1767250051.0);
    await t.runAsync(() async => app.resumed());
    await settle(t, () => server.readAt['atlas'] == 1767250052.0, 'that it is read now');
    await finish(t);
  });

  /// The phone's side of lib/core/native.dart. Returns what it was asked; [answer] gives its answers.
  List<MethodCall> phoneSide(WidgetTester t, [Object? Function(MethodCall c)? answer]) {
    const channel = MethodChannel('hermes_agent_manager/native');
    final calls = <MethodCall>[];
    Native.likePhone = true;
    Native.route.value = '';
    t.binding.defaultBinaryMessenger.setMockMethodCallHandler(channel, (c) async {
      calls.add(c);
      return answer?.call(c);
    });
    addTearDown(() {
      Native.likePhone = false;
      t.binding.defaultBinaryMessenger.setMockMethodCallHandler(channel, null);
    });
    return calls;
  }

  Future<void> fromPhone(WidgetTester t, String method, [Object? value]) =>
      t.binding.defaultBinaryMessenger.handlePlatformMessage(
        'hermes_agent_manager/native',
        const StandardMethodCodec().encodeMethodCall(MethodCall(method, value)),
        (_) {},
      );

  testWidgets('an iPhone: no second notification when the server tells it, and a tap opens the conversation', (
    t,
  ) async {
    String? page = 'chats/atlas/old-1';
    final calls = phoneSide(t, (c) {
      if (c.method == 'notify') return true;
      if (c.method != 'opened') return null;
      final p = page;
      page = null;
      return p;
    });
    await launch(t);
    await settle(t, () => app.router.part(1) == 'old-1', 'the page of the notification that started the app');
    expect(calls.where((c) => c.method == 'push').map((c) => (c.arguments as Map)['on']), everyElement(isTrue));
    await settle(t, () => app.online && server.sockets.isNotEmpty && app.boot != null, 'the connection');

    var at = DateTime.now().millisecondsSinceEpoch / 1000;
    Future<void> news(String text) async {
      server.push({
        'type': 'news',
        'notice': {
          'id': text,
          'at': ++at,
          'kind': 'reply',
          'profile': 'boreas',
          'session_id': 'x',
          'title': 'Boreas',
          'text': text,
          'page': 'chats/boreas/x',
          'tag': 'b',
        },
      });
      await settle(t, () => app.prefs.get<num>('news.last', 0) == at, text);
    }

    int shown() => calls.where((c) => c.method == 'notify').length;
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
    await news('One');
    await settle(t, () => shown() == 1, 'the notification of the app'); // the server has no key
    server.pushKeys.add({});
    await fromPhone(t, 'pushToken', {'token': 'aa', 'app': 'com.example.app', 'sandbox': false});
    await settle(t, () => app.push.on, 'push');
    expect(server.pushDevices.last['token'], 'aa');
    await news('Two');
    await t.pump(const Duration(seconds: 1));
    expect(shown(), 1); // now Apple does
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
    t.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    expect(find.text('Two'), findsNothing);
    await news('Three');
    await settle(t, () => find.textContaining('Three').evaluate().isNotEmpty, 'the card in the open app');

    await fromPhone(t, 'open', 'chats/atlas/chat-atlas');
    await settle(t, () => app.router.part(0) == 'atlas' && app.router.part(1) == null, 'the main conversation');
    await finish(t);
  });

  testWidgets('a call on a phone: the loudspeaker is on, goes off and on, and headphones are shown', (t) async {
    final calls = phoneSide(t);
    List<Object?> asked() => [for (final c in calls.where((c) => c.method == 'speaker')) (c.arguments as Map)['on']];
    for (final size in const [Size(390, 844), Size(320, 568)]) {
      calls.clear();
      await launch(t, size: size);
      await t.tap(find.text('Talk').first);
      await settle(
        t,
        () => find.text('Speaker').evaluate().isNotEmpty && find.text('End').evaluate().isNotEmpty,
        'the call',
      );
      await fromPhone(t, 'route', 'speaker');
      await t.pump();
      expect(asked(), isEmpty);
      await t.tap(find.text('Speaker'));
      expect(asked(), [false]);
      await fromPhone(t, 'route', 'earpiece');
      await t.pump();
      await t.tap(find.text('Earpiece'));
      expect(asked(), [false, true]);
      await fromPhone(t, 'route', 'bluetooth'); // put on in the middle of the call
      await t.pump();
      expect(find.text('Bluetooth'), findsOneWidget);
      expect(find.text('Speaker'), findsNothing);
      await t.tap(find.text('Hands-free'));
      await t.pump();
      expect(find.text('Hold to talk'), findsOneWidget);
      await t.tap(find.text('Push to talk'));
      await t.pump();
      expect(t.takeException(), isNull, reason: 'at $size');
      await t.tap(find.text('End'));
      await settle(t, () => find.text('End').evaluate().isEmpty, 'hanging up');
      await finish(t);
    }
  });

  group('shared from another app', () {
    late Directory dir;
    late Map<String, Object?>? waiting;
    late List<MethodCall> calls;
    Map<String, Object?> share({String? agent}) {
      final f = File('${dir.path}/0/plan.pdf')..createSync(recursive: true);
      f.writeAsBytesSync([1, 2, 3]);
      return {
        'agent': agent,
        'text': 'https://example.com/herbs',
        'files': [
          {'path': f.path, 'name': 'plan.pdf'},
        ],
        'lost': 0,
      };
    }

    void begin(WidgetTester t, {String? agent}) {
      dir = Directory.systemTemp.createTempSync('ham-share-');
      waiting = share(agent: agent);
      calls = phoneSide(t, (c) {
        if (c.method != 'shared') return null;
        final s = waiting;
        waiting = null;
        return s;
      });
    }

    Future<void> inComposer(WidgetTester t, String agent) async {
      await settle(t, () => find.text('plan.pdf').evaluate().isNotEmpty, 'the attachment');
      expect(app.router.part(0), agent);
      expect(find.widgetWithText(TextField, 'https://example.com/herbs'), findsOneWidget);
      await settle(t, () => server.posts['/api/chat/document'] != null, 'the upload');
      expect(server.posts['/api/chat/document']!.single['profile'], agent);
      expect(server.ops.where((o) => o['op'] == 'send'), isEmpty); // never by itself
      expect(app.incoming, isNull);
      await settle(t, () => !File('${dir.path}/0/plan.pdf').existsSync(), 'that the copy is gone');
    }

    testWidgets('to an agent: its chat opens with everything ready, and nothing is sent', (t) async {
      begin(t, agent: 'nova');
      await launch(t);
      await inComposer(t, 'nova');
      final list = (calls.lastWhere((c) => c.method == 'agents').arguments as Map)['list'] as List;
      expect([for (final a in list) (a as Map)['label']], ['Atlas', 'Nova']);
      await t.tap(find.byWidgetPredicate((w) => w is Tap && (w.label ?? '').startsWith('Send')).last);
      await settle(t, () => server.ops.any((o) => o['op'] == 'send'), 'sending it by hand');
      final sent = server.ops.lastWhere((o) => o['op'] == 'send');
      expect(sent['text'], startsWith('https://example.com/herbs\n\n[The user sent a document'));
      await settle(t, () => calls.any((c) => c.method == 'used'), 'telling the share sheet');
      await t.runAsync(() => app.signOut());
      await t.pump();
      expect((calls.lastWhere((c) => c.method == 'agents').arguments as Map)['list'], isEmpty); // signed out
      await finish(t);
    });

    testWidgets('to the app: it asks for the agent; while the app runs; and "Close" drops it', (t) async {
      begin(t);
      waiting = null;
      await launch(t);
      app.router.go('settings');
      await t.pump();
      waiting = share();
      await fromPhone(t, 'shared');
      await settle(t, () => find.text('Share with…').evaluate().isNotEmpty, 'the question');
      await t.tap(find.descendant(of: find.byType(DialogFrame), matching: find.text('Atlas')));
      await inComposer(t, 'atlas');
      waiting = share();
      await fromPhone(t, 'shared');
      await settle(t, () => find.text('Share with…').evaluate().isNotEmpty, 'the question');
      await t.tap(find.text('Close'));
      await settle(t, () => !File('${dir.path}/0/plan.pdf').existsSync(), 'that it is dropped');
      expect(server.posts['/api/chat/document'], hasLength(1));
      await finish(t);
    });

    testWidgets('before signing in it waits', (t) async {
      begin(t, agent: 'atlas');
      await launch(t, signedIn: false);
      await t.pump(const Duration(seconds: 1));
      expect(waiting, isNotNull);
      await t.enterText(find.byType(TextField).first, server.address);
      await t.enterText(find.byType(TextField).last, FakeServer.password);
      await t.tap(find.text('Sign in'));
      await inComposer(t, 'atlas');
      await finish(t);
    });
  });

  Finder button(String label) => find.byWidgetPredicate((w) => w is IconBtn && w.label == label);

  testWidgets('old sub-agent chats: the setting is on, and an archived one is brought back', (t) async {
    await launch(t, size: const Size(1280, 800));
    app.router.go('settings');
    final toggle = find.byWidgetPredicate((w) => w is Toggle && w.label == 'Archive sub-agent chats after a day');
    await settle(t, () => toggle.evaluate().isNotEmpty, 'the setting');
    expect(t.widget<Toggle>(toggle).on, isTrue);
    await press(t, toggle);
    await settle(t, () => !server.archiveHelpers, 'it is off');

    app.router.go('chats');
    await settle(t, () => find.text('ARCHIVED').evaluate().isNotEmpty, 'the archived ones');
    await press(t, button('Expand'));
    await settle(t, () => find.text('Old helper').evaluate().isNotEmpty, 'the archived helper');
    await press(t, find.text('Old helper'));
    await settle(t, () => find.text('This chat is archived.').evaluate().isNotEmpty, 'the notice in the chat');
    await press(t, find.text('Unarchive'));
    await settle(t, () => !server.helperArchived && find.text('ARCHIVED').evaluate().isEmpty, 'it is back');
    await finish(t);
  });

  testWidgets('settings: a move is shown first and only starts after a yes', (t) async {
    await launch(t, size: const Size(1280, 800));
    app.router.go('settings');
    await settle(t, () => find.text('Show what would change').evaluate().isNotEmpty, 'the move section');
    await press(t, find.byType(CheckRow).first);
    await press(t, find.text('Show what would change'));
    await settle(t, () => find.text('Move now').evaluate().isNotEmpty, 'the plan');
    expect(find.textContaining('still mention Signal'), findsOneWidget);
    expect(server.moveStarts, isEmpty);
    await press(t, find.text('Move now'));
    await settle(t, () => find.text('Move').evaluate().isNotEmpty, 'the question');
    await t.tap(find.text('Move'));
    await settle(t, () => find.text('Move done.').evaluate().isNotEmpty, 'the end');
    expect(server.moveStarts.single, {
      'action': 'move',
      'source': 'signal',
      'agents': ['atlas'],
      'confirm': true,
    });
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

  testWidgets('settings: the key for iPhone notifications, as a file or straight from Apple', (t) async {
    await launch(t);
    void give(String name, String text) =>
        ApplePushRow.pick = () async => (name: name, bytes: Uint8List.fromList(utf8.encode(text)));
    app.router.go('settings');
    final choose = find.text('Choose the key file'), save = find.text('Save').last;
    await settle(t, () => choose.evaluate().isNotEmpty, 'settings');
    bool says(String s) => find.textContaining(s).evaluate().isNotEmpty;

    give('photo.jpg', 'no key');
    await press(t, choose);
    await settle(t, () => says('This is not a key file.'), 'the refusal');

    give('family.json', '{"key": "canary"}');
    await press(t, choose);
    await settle(t, () => says('family.json: now save it.'), 'the file');
    await press(t, find.descendant(of: find.byType(ApplePushRow), matching: save));
    await settle(t, () => says('A key is installed for the app com.example.app.'), 'the key');
    expect(server.pushKeys.single, {'file': '{"key": "canary"}'});
    expect(find.textContaining('canary'), findsNothing);

    await press(t, find.descendant(of: find.byType(ApplePushRow), matching: find.text('Remove')));
    await settle(t, () => find.text('Remove').evaluate().length > 1, 'the question');
    await t.tap(find.text('Remove').last);
    await settle(t, () => choose.evaluate().isNotEmpty, 'the removal');
    expect(server.pushKeys, isEmpty);

    const apple = '-----BEGIN PRIVATE KEY-----\ncanary\n-----END PRIVATE KEY-----\n';
    give('AuthKey_ABCDE12345.p8', apple);
    await press(t, choose);
    await settle(t, () => says('straight from Apple'), 'the three fields');
    Finder field(String hint) => find.byWidgetPredicate((w) => w is TextField && w.decoration?.hintText == hint);
    await t.enterText(field('Team ID (10 characters)'), 'TEAM123456');
    await t.enterText(field('Bundle ID, like com.example.app'), 'com.example.app');
    await press(t, find.descendant(of: find.byType(ApplePushRow), matching: save));
    await settle(t, () => says('A key is installed'), 'the key');
    expect(server.pushKeys.single, {
      'file': apple,
      'key_id': 'ABCDE12345', // from the name of the file
      'team_id': 'TEAM123456',
      'app': 'com.example.app',
    });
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
    final search = find
        .byWidgetPredicate((w) => w is TextField && w.decoration?.hintText == 'Search voices or paste an id')
        .last;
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

  testWidgets('a second server is added with its code and password, and removed', (t) async {
    await launch(t);
    app.router.go('settings');
    final address = find.byKey(const Key('server-address'));
    await settle(t, () => address.evaluate().isNotEmpty, 'settings');
    await t.ensureVisible(address);
    await t.enterText(address, 'cabin.example');
    await press(t, find.text('Connect'));
    final code = find.byKey(const Key('server-code')), password = find.byKey(const Key('server-password'));
    await settle(t, () => code.evaluate().isNotEmpty, 'the code');
    await t.enterText(code, '1');
    await press(t, find.text('Continue'));
    await settle(t, () => find.text('Wrong code.').evaluate().isNotEmpty, 'the refusal');
    await t.enterText(code, '246810');
    await press(t, find.text('Continue'));
    await settle(t, () => password.evaluate().isNotEmpty, 'the password');
    await t.enterText(password, FakeServer.password);
    await press(t, find.text('Add'));
    await settle(t, () => find.textContaining('connected · 1 agent').evaluate().isNotEmpty, 'the server');
    expect(server.posts['/api/servers/check']!.last, {'url': 'cabin.example'});
    app.router.go('home');
    await settle(t, () => find.text('Atlas (Cabin)').evaluate().isNotEmpty, 'its agent');
    server.farUp = false;
    server.push({'type': 'settings'});
    await settle(t, () => find.text('Cabin is not connected').evaluate().isNotEmpty, 'that it is away');
    expect(app.agentUp('atlas'), isTrue);
    await finish(t);
  });

  testWidgets('an approval from anywhere: on every page, in full, one tap', (t) async {
    await launch(t);
    await settle(t, () => app.online && server.sockets.isNotEmpty, 'the connection');
    final long = 'POST /messages\n${'To 555-0100: ready\n' * 80}LAST LINE';
    server.push({
      'type': 'owner_input',
      'now': DateTime.now().millisecondsSinceEpoch / 1000,
      'pending': [
        {
          'id': 'ap-1',
          'profile': 'atlas',
          'label_profile': 'Atlas',
          'kind': 'confirm',
          'approval': true,
          'label': 'Send a message to one person',
          'purpose': long,
          'expires': DateTime.now().millisecondsSinceEpoch / 1000 + 200,
        },
      ],
    });
    await settle(t, () => find.textContaining('Atlas needs you: Send a message').evaluate().isNotEmpty, 'the banner');
    await t.pump(const Duration(milliseconds: 500)); // until it stands still
    await t.tap(find.textContaining('Atlas needs you: Send a message'));
    await settle(t, () => find.text('Approve').evaluate().isNotEmpty, 'the card');
    expect(find.text(long), findsOneWidget);
    expect(find.text('Deny').hitTestable(), findsOneWidget);
    await t.tap(find.text('Approve').hitTestable());
    await settle(t, () => server.posts['/api/owner-input/respond']?.isNotEmpty ?? false, 'the answer');
    expect(server.posts['/api/owner-input/respond'], [
      {'id': 'ap-1', 'profile': 'atlas', 'action': 'confirm', 'answer': true},
    ]);
    await settle(t, () => app.ownerRequests.isEmpty, 'the empty list');
    await finish(t);
  });

  testWidgets('news: told once, not for the open conversation, and a tap opens the page', (t) async {
    await launch(t);
    await settle(
      t,
      () => app.prefs.get<num>('news.last', 0) > 0 || (app.online && server.sockets.isNotEmpty),
      'the connection',
    );
    final now = DateTime.now().millisecondsSinceEpoch / 1000 + 5;
    void tell(num at, String sid, String text) => server.push({
      'type': 'news',
      'notice': {
        'id': 'x$at',
        'at': at,
        'kind': 'reply',
        'profile': 'atlas',
        'session_id': sid,
        'title': 'Atlas', //
        'text': text, 'page': 'chats/atlas/$sid', 'tag': 'atlas:$sid',
      },
    });
    tell(now, 'chat-atlas', 'The first message');
    await settle(t, () => find.textContaining('The first message').evaluate().isNotEmpty, 'the news');
    tell(now, 'chat-atlas', 'The same again');
    await t.tap(find.textContaining('The first message'));
    await settle(t, () => app.router.view == 'chats' && app.router.part(0) == 'atlas', 'the conversation');
    await settle(t, () => app.isOpen('atlas', 'chat-atlas'), 'the conversation');
    tell(now + 1, 'chat-atlas', 'Already on the screen');
    app.prefs.news = false;
    tell(now + 2, 'old-1', 'Switched off');
    await settle(t, () => app.prefs.get<num>('news.last', 0) == now + 2, 'all of them');
    app.prefs.news = true;
    tell(now + 3, 'old-1', 'The last message');
    await settle(t, () => find.textContaining('The last message').evaluate().isNotEmpty, 'the next one');
    for (final x in ['The same again', 'Already on the screen', 'Switched off']) {
      expect(find.textContaining(x), findsNothing);
    }
    await finish(t);
  });

  Map<String, dynamic> message(num at, String text) => {
    'type': 'news',
    'notice': {
      'id': 'm$at',
      'at': at,
      'kind': 'reply',
      'profile': 'nova',
      'session_id': 'chat-nova',
      'title': 'Nova', //
      'text': text, 'page': 'chats/nova', 'tag': 'nova:chat-nova',
    },
  };

  for (final size in const [Size(390, 844), Size(1280, 800)]) {
    final phone = size.width < 600;
    testWidgets('a new message on ${phone ? 'a phone' : 'a computer'}: one small card that covers no control', (
      t,
    ) async {
      await launch(t, size: size);
      await settle(t, () => app.online && server.sockets.isNotEmpty, 'the connection');
      app.router.go('chats/atlas');
      await settle(t, () => find.byType(TextField).evaluate().isNotEmpty, 'the chat');
      final now = DateTime.now().millisecondsSinceEpoch / 1000 + 5;
      server.push(message(now, 'The first one'));
      await settle(t, () => find.text('The first one').evaluate().isNotEmpty, 'the card');
      server.push(message(now + 1, 'The newest one. ${'Words and more words. ' * 20}'));
      await settle(t, () => find.textContaining('The newest one').evaluate().isNotEmpty, 'the newest');
      expect(find.text('The first one'), findsNothing);
      await t.pump(const Duration(milliseconds: 100));
      final card = t.getRect(find.byType(NewsCard));
      expect(card.height, lessThan(90));
      expect(card.top, greaterThan(size.height / 2));
      final send = find.byWidgetPredicate((w) => w is Tap && w.tip != null && '${w.tip}'.startsWith('Send'));
      for (final f in [
        if (phone) find.byWidgetPredicate((w) => w is Tap && w.label == 'Home'),
        find.byType(TextField).last,
        if (send.evaluate().isNotEmpty) send.first,
      ]) {
        expect(card.overlaps(t.getRect(f)), isFalse, reason: '$f');
      }

      // away: with its button, down, to the side, by itself
      await t.tap(
        find.descendant(
          of: find.byType(NewsCard),
          matching: find.byWidgetPredicate((w) => w is Tap && w.label == 'Close'),
        ),
      );
      await t.pump();
      expect(find.textContaining('The newest one'), findsNothing);
      for (final (i, by) in const [Offset(0, 120), Offset(-300, 0), Offset(300, 0), null].indexed) {
        server.push(message(now + 2 + i, 'Number $i'));
        await settle(t, () => find.text('Number $i').evaluate().isNotEmpty, 'the card');
        if (by != null) {
          await t.drag(find.text('Number $i'), by);
          await t.pump(const Duration(milliseconds: 100));
          await t.pump(const Duration(milliseconds: 400));
          await t.pump(const Duration(milliseconds: 400));
        } else {
          // a real timer: it was started by a message over a real connection
          await t.runAsync(() => Future<void>.delayed(const Duration(milliseconds: 5300)));
          await t.pump();
        }
        expect(find.text('Number $i'), findsNothing, reason: '$by');
        expect(app.router.part(0), 'atlas');
      }

      // a request that waits stays, and the way back is free
      server.push({
        'type': 'owner_input',
        'now': now,
        'pending': [
          {
            'id': 'ap-1',
            'profile': 'nova',
            'label_profile': 'Nova',
            'kind': 'confirm',
            'approval': true,
            'label': 'Send it',
            'purpose': 'x',
            'expires': now + 200,
          },
        ],
      });
      await settle(t, () => find.textContaining('Nova needs you').evaluate().isNotEmpty, 'the request');
      server.push(message(now + 9, 'And a message'));
      await settle(t, () => find.text('And a message').evaluate().isNotEmpty, 'the card');
      await t.pump(const Duration(milliseconds: 100));
      await t.pump(const Duration(milliseconds: 100));
      expect(t.getRect(find.byType(NewsCard)).overlaps(t.getRect(find.textContaining('Nova needs you'))), isFalse);
      if (phone) {
        await t.tap(find.byWidgetPredicate((w) => w is IconBtn && w.icon == 'back').hitTestable());
        await settle(t, () => app.router.parts.isEmpty, 'the way back');
      }
      await t.tap(find.text('And a message'));
      await settle(t, () => app.router.part(0) == 'nova', 'the chat of the message');
      await finish(t);
    });
  }

  testWidgets('an update: what is behind, the server while it is away, going back, and a refusal', (t) async {
    Updates.system = 'android';
    addTearDown(() => Updates.system = Platform.operatingSystem);
    await launch(t);
    Map<String, dynamic> info(bool behind, [Map<String, dynamic>? job]) => {
      'check': true,
      'checked_at': 1767250000.0,
      'server': {'version': '9.0.0', 'latest': '9.1.0', 'behind': behind},
      'apps': {
        'android': {'version': '9.1.0', 'url': 'https://github.com/o/r/a.apk'},
      },
      'app_latest': '9.1.0',
      'changelog': 'https://github.com/o/r/blob/main/CHANGELOG.md',
      'job': job, //
    };
    expect(find.text('Update the server and this app'), findsNothing);
    server.update = info(true);
    await t.runAsync(app.loadBoot);
    await settle(t, () => find.text('Update the server and this app').evaluate().isNotEmpty, 'the notice');
    expect(find.text('Download the app'), findsOneWidget);
    expect(find.text('See changelog on GitHub'), findsOneWidget);

    Future<void> start() async {
      await press(t, find.text('Update server'));
      await settle(t, () => find.text('Update server').evaluate().length == 2, 'the question');
      await t.pump(const Duration(milliseconds: 400));
      await t.tap(find.text('Update server').last);
      await t.pump();
    }

    server.refuse = 'Files of the app were changed on the server';
    await start();
    await settle(t, () => find.text(server.refuse).evaluate().isNotEmpty, 'the refusal');
    server.refuse = '';

    Map<String, dynamic> job(String state, [String error = '']) => {
      'state': state,
      'step': state == 'starting' ? 'Starting the new version' : '',
      'from': '9.0.0',
      'to': '9.1.0',
      'error': error,
      'at': 1767250000.0,
    };
    server.updating = [info(true, job('starting')), null, info(true, job('failed', 'It went back.'))];
    await start();
    await settle(
      t,
      () => find.text('The server is starting again…').evaluate().isNotEmpty,
      'the time without a server',
    );
    await settle(t, () => find.text('It went back.').evaluate().isNotEmpty, 'the reason');

    server.updating = [info(true, job('starting')), info(false, job('done'))];
    await start();
    await settle(t, () => find.textContaining('The server now runs 9.1.0').evaluate().isNotEmpty, 'the end');
    await settle(t, () => find.text('Update this app').evaluate().isNotEmpty, 'only the app is left');
    expect(server.posts['/api/updates/server'], hasLength(3));
    await press(t, find.text('Later'));
    await settle(t, () => find.text('Update this app').evaluate().isEmpty, 'it is put away');

    app.router.go('settings');
    await settle(t, () => find.text('Look for updates').evaluate().isNotEmpty, 'the setting');
    final row = find.ancestor(of: find.text('Look for updates'), matching: find.byType(SetRow)).first;
    await press(t, find.descendant(of: row, matching: find.text('Off')));
    await settle(t, () => !server.updateCheck, 'it is off');
    await finish(t);
  });

  testWidgets('an older server: updated by hand, no button', (t) async {
    await launch(t);
    server.version = '0.3.1';
    await t.runAsync(app.loadBoot);
    await settle(t, () => find.textContaining('git pull && ./install.sh').evaluate().isNotEmpty, 'the notice');
    expect(find.text('Update server'), findsNothing);
    await finish(t);
  });

  testWidgets('an agent gets a picture, cut square, and loses it again', (t) async {
    await launch(t);
    final photo = await t.runAsync(() async {
      final rec = ui.PictureRecorder();
      Canvas(rec).drawColor(const Color(0xFF22AA77), BlendMode.src);
      final img = await rec.endRecording().toImage(900, 600);
      return (await img.toByteData(format: ui.ImageByteFormat.png))!.buffer.asUint8List();
    });
    PictureRow.pick = () async => photo;
    app.prefs.set('settings.agent.atlas', true);
    app.router.go('settings');
    final choose = find.text('Choose a picture');
    await settle(t, () => choose.evaluate().isNotEmpty, 'the agent');
    await press(t, choose);
    await settle(t, () => app.picture('atlas') != null, 'the picture');
    final size = await t.runAsync(() async {
      final f = await (await ui.instantiateImageCodec(app.picture('atlas')!)).getNextFrame();
      return (f.image.width, f.image.height);
    });
    expect(size, (512, 512));
    expect(find.byType(Image), findsWidgets);
    await press(t, find.text('Remove').last);
    await settle(t, () => choose.evaluate().isNotEmpty, 'its removal');
    expect(app.picture('atlas'), isNull);
    PictureRow.pick = () async => Uint8List.fromList([1, 2, 3]);
    await press(t, choose);
    await settle(t, () => find.textContaining('not a picture').evaluate().isNotEmpty, 'the refusal');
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
