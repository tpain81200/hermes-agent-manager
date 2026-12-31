/// The full-screen call: the circle shows who is talking and stops the agent when tapped.
library;

import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/scheduler.dart';
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';
import 'package:wakelock_plus/wakelock_plus.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/chat_controller.dart';
import '../core/models.dart';
import '../core/native.dart';
import '../live/live_call.dart';
import '../live/live_core.dart';
import 'cards.dart';
import 'bottom.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'player.dart';
import 'scope.dart';

bool _open = false;

/// Starts a Live call with an agent: one tap, no questions. The chat it goes into opens underneath.
/// With [sessionId] the call uses that conversation, otherwise the agent's main one.
Future<void> talkTo(BuildContext context, String profile, {String? sessionId}) async {
  if (_open) return;
  _open = true;
  PlayerScope.read(context).stop();
  try {
    await Navigator.of(context, rootNavigator: true).push(
      PageRouteBuilder<void>(
        transitionDuration: const Duration(milliseconds: 120),
        transitionsBuilder: (_, a, _, child) => FadeTransition(opacity: a, child: child),
        pageBuilder: (_, _, _) => LiveCallPage(profile: profile, sessionId: sessionId),
      ),
    );
  } finally {
    _open = false;
    onCallClosed?.call();
  }
}

/// Something may have waited for the end of the call.
VoidCallback? onCallClosed;

bool get liveCallOpen => _open;

/// Buttons of a car, a headset or the phone's own call screen.
void Function(String what, Object? value)? liveCallFromSystem;

class LiveCallPage extends StatefulWidget {
  const LiveCallPage({super.key, required this.profile, this.sessionId});
  final String profile;
  final String? sessionId;

  @override
  State<LiveCallPage> createState() => _LiveCallPageState();
}

class _LiveCallPageState extends State<LiveCallPage> with SingleTickerProviderStateMixin {
  late final AppScope _scope = AppScope.read(context);
  late final AppState _app = _scope.notifier!;
  late final Ticker _ticker = createTicker((_) => _animate());
  LiveCall? _call;
  ChatController? _chat;
  bool _gone = false;

  /// Smoothed: loudness for the circle, opening of the mouth, and a slow breath while the agent thinks.
  final _look = ValueNotifier<({double level, double mouth, double time})>((level: 0, mouth: 0, time: 0));

  @override
  void initState() {
    super.initState();
    Native.route.value = ''; // not where the last call was
    unawaited(_wake(true));
    unawaited(_begin());
    unawaited(_ticker.start());
  }

  Future<void> _wake(bool on) async {
    try {
      await WakelockPlus.toggle(enable: on);
    } on Exception {
      // The screen may go dark; the call still works.
    }
  }

  Future<void> _begin() async {
    try {
      final sid = widget.sessionId ?? await _app.liveSession(widget.profile);
      if (_gone) return;
      if (_app.agent(widget.profile)?.chatId != sid && widget.sessionId == null) await _app.loadBoot();
      if (_gone) return;
      final main = _app.agent(widget.profile)?.chatId == sid;
      _app.router.go('chats/${enc(widget.profile)}${main ? '' : '/${enc(sid)}'}');
      final chat = _chat = _app.acquire(widget.profile, sid);
      final app = _app, profile = widget.profile;
      final api = _app.api, label = _app.labelOf(widget.profile), prefs = _app.prefs;
      final call =
          LiveCall(
              chat: chat,
              mic: _scope.mic,
              sound: _scope.sound,
              transcribe: (wav) => api.transcribe(widget.profile, wav),
              speak: (text) => api.speak(widget.profile, text),
              warm: () => api.post('/api/live/warm', {'profile': widget.profile}),
              privateRequestOpen: () => _requests.isNotEmpty,
              pause: TurnPause.values.asNameMap()[prefs.pause] ?? TurnPause.normal,
              talkOver: prefs.talkOver,
              ptt: prefs.ptt,
              hangUp: (text, {required interrupted}) async {
                final j = await api.post('/api/live/hangup', {
                  'profile': widget.profile, 'session_id': sid, //
                  if (text.isNotEmpty) ...{'text': text, 'interrupted': interrupted},
                });
                return j['waiting'] == true;
              },
            )
            ..onHungUp = (message, {required failed}) {
              if (failed) {
                toast(message, 'err');
              } else if (prefs.notify) {
                app.waitFor(profile);
                toast('$label keeps working. You will be told when it is done.');
              }
            };
      call.addListener(_onCall);
      setState(() => _call = call);
      await call.start();
      if (prefs.car && !call.ended && !_gone) {
        liveCallFromSystem = (what, value) {
          if (what == 'hangUp') _leave();
          if (what == 'mute' && value is bool && value != call.muted) call.setMuted(value);
          if (what == 'callFailed') {
            call.say('The phone did not accept the call, so the car cannot show it.');
            unawaited(Native.audio('call')); // then the app decides where it sounds
          }
        };
        await Native.call(label);
        if (_gone) unawaited(Native.callEnd());
      }
      if (!(_app.boot?.voiceReady ?? true)) {
        call.say('No voice is set up, so replies are only shown. Add one in Settings.');
      }
    } on ApiException catch (e) {
      _leave('Could not start the call: ${e.message}');
    }
  }

  List<OwnerRequest> get _requests => _app.ownerRequests.where((r) => r.profile == widget.profile).toList();

  void _onCall() {
    if (_call?.ended ?? false) _leave(_call!.endMessage);
  }

  void _leave([String? message]) {
    if (_gone || !mounted) return;
    _gone = true;
    if (message != null) toast(message, 'err');
    Navigator.of(context).pop();
  }

  @override
  void dispose() {
    _gone = true;
    if (liveCallFromSystem != null) {
      liveCallFromSystem = null;
      unawaited(Native.callEnd());
    }
    _ticker.dispose();
    _look.dispose();
    _call?.removeListener(_onCall);
    _call?.dispose();
    if (_chat != null) _app.release(_chat!);
    unawaited(_wake(false));
    super.dispose();
  }

  void _animate() {
    final v = _call?.level ?? 0, was = _look.value;
    final open = _call?.state == CallState.speaking ? math.min(1.0, v * 1.25) : 0.0;
    _look.value = (
      level: math.max(v, was.level * .86),
      mouth: was.mouth + (open - was.mouth) * .45,
      time: DateTime.now().millisecondsSinceEpoch / 1000,
    );
  }

  String _detail(LiveCall c) {
    final secs = DateTime.now().difference(c.busySince ?? DateTime.now()).inSeconds;
    String tool() => (c.tool ?? 'a tool').replaceFirst(RegExp('^mcp_+'), '').replaceAll(RegExp('_+'), ' ');
    return switch (c.state) {
      CallState.working => 'Using ${tool()} · ${clock(secs)}',
      CallState.thinking => secs > 3 ? clock(secs) : '',
      CallState.speaking =>
        c.ptt
            ? 'Hold to talk, or tap the circle to stop it'
            : c.talkOver
            ? 'Talk or tap the circle to interrupt'
            : 'Tap the circle to interrupt',
      CallState.waiting => 'Voice cannot answer this. Tap below.',
      CallState.listening => c.ptt ? 'Hold the button while you talk' : 'Just talk',
      CallState.hearing =>
        !c.ptt
            ? ''
            : c.latched
            ? 'Tap again to send'
            : 'Let go to send',
      CallState.muted => 'It cannot hear you',
      _ => '',
    };
  }

  KeyEventResult _key(FocusNode node, KeyEvent e) {
    final call = _call, k = e.logicalKey;
    if (call == null || !node.hasPrimaryFocus) return KeyEventResult.ignored;
    if (call.ptt && k == LogicalKeyboardKey.space) {
      if (e is KeyDownEvent) call.press();
      if (e is KeyUpEvent) call.release();
      return KeyEventResult.handled;
    }
    if (!call.ptt && k == LogicalKeyboardKey.keyM && e is KeyDownEvent) {
      call.setMuted(!call.muted);
      return KeyEventResult.handled;
    }
    return KeyEventResult.ignored;
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app; // private requests arrive here
    final p = context.pal, call = _call;
    return PopScope(
      canPop: true,
      child: Focus(
        autofocus: true,
        onKeyEvent: _key,
        child: Scaffold(
          backgroundColor: p.bg,
          body: DefaultTextStyle(
            style: TextStyle(fontSize: context.phone ? 15 : 14, height: 1.5, color: p.text),
            child: SafeArea(
              child: ListenableBuilder(
                listenable: Listenable.merge([call, _chat]),
                builder: (context, _) {
                  final state = call?.state ?? CallState.connecting, ptt = call?.ptt ?? app.prefs.ptt;
                  final prompts = _chat?.prompts ?? const <Prompt>[];
                  final muted = call?.muted ?? false;
                  final small = MediaQuery.sizeOf(context).height <= 560;
                  return Stack(
                    children: [
                      Column(
                        children: [
                          Padding(
                            padding: const EdgeInsets.fromLTRB(16, 18, 16, 4),
                            child: Row(
                              mainAxisAlignment: MainAxisAlignment.center,
                              children: [
                                AgentAvatar(widget.profile, sm: true),
                                const SizedBox(width: 10),
                                Flexible(
                                  child: Text(
                                    app.labelOf(widget.profile),
                                    overflow: TextOverflow.ellipsis,
                                    style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700),
                                  ),
                                ),
                                const SizedBox(width: 10),
                                Text(
                                  clock(call == null ? 0 : DateTime.now().difference(call.startedAt).inSeconds),
                                  style: mono(13, color: p.muted),
                                ),
                              ],
                            ),
                          ),
                          Expanded(
                            child: Center(
                              child: SingleChildScrollView(
                                padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
                                child: ConstrainedBox(
                                  constraints: const BoxConstraints(maxWidth: 620),
                                  child: Column(
                                    children: [
                                      Semantics(
                                        button: true,
                                        label: 'Interrupt',
                                        child: GestureDetector(
                                          onTap: call?.interruptSpeech,
                                          child: Padding(
                                            padding: EdgeInsets.all(small ? 4 : 14),
                                            child: ValueListenableBuilder(
                                              valueListenable: _look,
                                              builder: (context, look, _) => CustomPaint(
                                                size: Size.square(small ? 104 : 168),
                                                painter: OrbPainter(
                                                  state: state,
                                                  pal: p,
                                                  level: look.level,
                                                  mouth: look.mouth,
                                                  time: look.time,
                                                  face: app.prefs.face,
                                                  still: MediaQuery.disableAnimationsOf(context),
                                                ),
                                              ),
                                            ),
                                          ),
                                        ),
                                      ),
                                      const SizedBox(height: 8),
                                      Semantics(
                                        liveRegion: true,
                                        child: Text(
                                          ptt && state == CallState.listening ? 'Ready' : state.label,
                                          style: const TextStyle(fontSize: 21, fontWeight: FontWeight.w700),
                                        ),
                                      ),
                                      ConstrainedBox(
                                        constraints: const BoxConstraints(minHeight: 20),
                                        child: Text(
                                          call == null ? '' : _detail(call),
                                          textAlign: TextAlign.center,
                                          style: TextStyle(fontSize: 13.5, color: p.muted),
                                        ),
                                      ),
                                      const SizedBox(height: 12),
                                      for (final r in _requests) OwnerCard(key: ValueKey(r.id), request: r),
                                      for (final x in prompts) PromptCard(key: ValueKey(x.id), chat: _chat!, prompt: x),
                                      ConstrainedBox(
                                        constraints: const BoxConstraints(minHeight: 96),
                                        child: Padding(
                                          padding: const EdgeInsets.only(top: 14),
                                          child: Column(
                                            children: [
                                              if (call != null && call.captionYou.isNotEmpty)
                                                Text(
                                                  call.captionYou,
                                                  textAlign: TextAlign.center,
                                                  style: TextStyle(fontSize: 14, color: p.muted),
                                                ),
                                              if (call != null && call.captionAgent.isNotEmpty)
                                                Padding(
                                                  padding: const EdgeInsets.only(top: 10),
                                                  child: Text(
                                                    call.captionAgent,
                                                    textAlign: TextAlign.center,
                                                    style: const TextStyle(fontSize: 17, height: 1.45),
                                                  ),
                                                ),
                                              if (call != null && call.note.isNotEmpty)
                                                Padding(
                                                  padding: const EdgeInsets.only(top: 10),
                                                  child: Text(
                                                    call.note,
                                                    textAlign: TextAlign.center,
                                                    style: TextStyle(fontSize: 13, color: p.amber),
                                                  ),
                                                ),
                                            ],
                                          ),
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ),
                            ),
                          ),
                          KeepClear(
                            child: Padding(
                              padding: EdgeInsets.fromLTRB(16, 12, 16, small ? 12 : 26),
                              child: FittedBox(
                                fit: BoxFit.scaleDown,
                                child: Row(
                                  crossAxisAlignment: CrossAxisAlignment.end,
                                  children: [
                                    if (Native.phone) ...[
                                      ValueListenableBuilder(
                                        valueListenable: Native.route,
                                        builder: (context, route, _) => _SpeakerButton(route, on: call != null),
                                      ),
                                      SizedBox(width: ptt ? 10 : 20),
                                    ],
                                    if (ptt)
                                      _HoldButton(call: call, on: state == CallState.hearing)
                                    else
                                      _RoundButton(
                                        icon: muted ? 'micOff' : 'mic',
                                        label: muted ? 'Unmute' : 'Mute',
                                        fill: muted ? p.text : p.panel2,
                                        line: muted ? p.text : p.border2,
                                        color: muted ? p.bg : p.text,
                                        onTap: call == null ? null : () => call.setMuted(!call.muted),
                                      ),
                                    SizedBox(width: Native.phone ? (ptt ? 10 : 20) : 28),
                                    _RoundButton(
                                      icon: 'phoneOff',
                                      label: call == null ? 'Cancel' : 'End',
                                      fill: p.red,
                                      line: p.red,
                                      color: p.onSolid,
                                      onTap: _leave,
                                    ),
                                  ],
                                ),
                              ),
                            ),
                          ),
                        ],
                      ),
                      if (call != null)
                        Positioned(
                          top: 12,
                          right: 12,
                          child: Tap(
                            tip: 'Push to talk is for noisy places',
                            selected: ptt,
                            radius: 99,
                            onTap: () {
                              app.prefs.ptt = !ptt;
                              call.setPtt(!ptt);
                            },
                            builder: (context, _) => Container(
                              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
                              decoration: BoxDecoration(
                                color: p.panel2,
                                borderRadius: BorderRadius.circular(99),
                                border: Border.all(color: p.border2),
                              ),
                              child: Row(
                                mainAxisSize: MainAxisSize.min,
                                children: [
                                  Ico(ptt ? 'mic' : 'volume', size: 14, color: p.text2),
                                  const SizedBox(width: 6),
                                  Text(
                                    ptt ? 'Push to talk' : 'Hands-free',
                                    style: TextStyle(fontSize: 12.5, height: 1.2, color: p.text2),
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ),
                    ],
                  );
                },
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// The circle, and two eyes and a mouth on it. The mouth follows the voice, the look follows the state.
class OrbPainter extends CustomPainter {
  OrbPainter({
    required this.state,
    required this.pal,
    required this.level,
    required this.mouth,
    required this.time,
    required this.face,
    required this.still,
  });
  final CallState state;
  final Pal pal;
  final double level, mouth, time;
  final bool face, still;

  @override
  void paint(Canvas canvas, Size size) {
    final busy = const {
      CallState.thinking,
      CallState.working,
      CallState.transcribing,
      CallState.reconnecting, //
    }.contains(state);
    final color = switch (state) {
      CallState.listening || CallState.hearing => pal.green,
      CallState.thinking || CallState.working || CallState.transcribing => pal.blue,
      CallState.waiting || CallState.reconnecting => pal.amber,
      CallState.connecting || CallState.muted => pal.grey,
      CallState.speaking => pal.accent,
    };
    final c = size.center(Offset.zero), r = size.width / 2 - (size.width > 120 ? 24 : 14);
    final fade = state == CallState.muted ? .55 : 1.0;
    final breath = busy && !still ? (1 - math.cos(time * 2 * math.pi / 1.6)) / 2 : 0.0;
    canvas
      ..drawCircle(
        c,
        r * (busy ? 1.06 + .26 * breath : 1.06 + level * .4),
        Paint()..color = color.withValues(alpha: (busy ? .22 - .12 * breath : .22) * fade),
      )
      ..drawCircle(c, r * (.94 + level * .08), Paint()..color = color.withValues(alpha: fade));
    if (!face) return;
    canvas
      ..save()
      ..translate(c.dx - r, c.dy - r)
      ..scale(r / 50);
    final ink = Paint()..color = pal.bg;
    final closed = const {CallState.muted, CallState.connecting, CallState.reconnecting}.contains(state);
    final blink = !still && time % 4.6 > 4.45 ? .12 : 1.0;
    final (double dx, double dy, double k) = switch (state) {
      CallState.thinking || CallState.working || CallState.transcribing => (5, -6, 1),
      CallState.waiting => (0, 5, 1.12),
      CallState.hearing => (0, 0, 1.12),
      _ => (0, 0, 1),
    };
    if (state == CallState.hearing) {
      canvas
        ..translate(50, 50)
        ..rotate(-.07)
        ..translate(-50, -50);
    }
    for (final x in const [36.0, 64.0]) {
      canvas.drawOval(
        Rect.fromCenter(
          center: Offset(50 + (x - 50) * k + dx, 43 + dy),
          width: 9.2 * k,
          height: 13.2 * k * (closed ? .14 : blink),
        ),
        ink,
      );
    }
    if (state == CallState.speaking) {
      canvas.drawOval(
        Rect.fromCenter(center: const Offset(50, 64), width: 21 * (.8 + mouth * .25), height: 18 * (.16 + mouth * .95)),
        ink,
      );
    } else {
      canvas.drawPath(
        Path()
          ..moveTo(38, 62)
          ..quadraticBezierTo(50, 71, 62, 62),
        Paint()
          ..color = pal.bg
          ..style = PaintingStyle.stroke
          ..strokeWidth = 3.4
          ..strokeCap = StrokeCap.round,
      );
    }
    canvas.restore();
  }

  @override
  bool shouldRepaint(OrbPainter o) => true;
}

class _RoundButton extends StatelessWidget {
  const _RoundButton({
    required this.icon,
    required this.label,
    required this.fill,
    required this.line,
    required this.color,
    required this.onTap,
    this.tip,
  });
  final String icon, label;

  /// Said instead of the label by a screen reader.
  final String? tip;
  final Color fill, line, color;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => SizedBox(
    width: 88,
    child: Tap(
      onTap: onTap,
      label: tip ?? label,
      radius: 30,
      builder: (context, _) => ExcludeSemantics(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 60,
              height: 60,
              alignment: Alignment.center,
              decoration: BoxDecoration(
                color: fill,
                shape: BoxShape.circle,
                border: Border.all(color: line),
              ),
              child: Ico(icon, size: 24, color: color),
            ),
            const SizedBox(height: 7),
            Text(label, style: TextStyle(fontSize: 13, color: context.pal.text2)),
          ],
        ),
      ),
    ),
  );
}

/// Lit while the loudspeaker is on. Otherwise it shows where the voice is.
class _SpeakerButton extends StatelessWidget {
  const _SpeakerButton(this.route, {required this.on});
  final String route;
  final bool on;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, loud = route.isEmpty || route == 'speaker';
    return Semantics(
      toggled: loud,
      child: _RoundButton(
        icon: 'volume',
        label: switch (route) {
          'headphones' => 'Headphones',
          'bluetooth' => 'Bluetooth',
          'car' => 'Car',
          'earpiece' => 'Earpiece',
          _ => 'Speaker',
        },
        tip: loud ? 'Turn the loudspeaker off' : 'Turn the loudspeaker on',
        fill: loud ? p.text : p.panel2,
        line: loud ? p.text : p.border2,
        color: loud ? p.bg : p.text,
        onTap: on ? () => unawaited(Native.speaker(!loud)) : null,
      ),
    );
  }
}

class _HoldButton extends StatelessWidget {
  const _HoldButton({required this.call, required this.on});
  final LiveCall? call;
  final bool on;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, c = on ? p.green : p.accent;
    return Semantics(
      button: true,
      label: 'Hold to talk, or tap to start and tap again to send',
      onTap: call == null
          ? null
          : () => call!
              ..press()
              ..release(),
      child: ExcludeSemantics(
        child: Listener(
          behavior: HitTestBehavior.opaque,
          onPointerDown: (_) => call?.press(),
          onPointerUp: (_) => call?.release(),
          onPointerCancel: (_) => call?.release(),
          child: SizedBox(
            width: 116,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                AnimatedScale(
                  scale: on ? 1.12 : 1,
                  duration: const Duration(milliseconds: 120),
                  child: Container(
                    width: 84,
                    height: 84,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(color: c, shape: BoxShape.circle),
                    child: Ico('mic', size: 34, color: p.onSolid),
                  ),
                ),
                const SizedBox(height: 7),
                Text('Hold to talk', style: TextStyle(fontSize: 13, color: p.text2)),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
