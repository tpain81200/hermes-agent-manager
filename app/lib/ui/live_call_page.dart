import 'dart:async';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';
import 'package:wakelock_plus/wakelock_plus.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/chat_controller.dart';
import '../core/models.dart';
import '../live/live_call.dart';
import '../live/live_core.dart';
import 'cards.dart';
import 'common.dart';

/// The full-screen call: the circle shows who is talking and stops the agent when tapped.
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
  late final AnimationController _pulse =
      AnimationController(vsync: this, duration: const Duration(milliseconds: 1400));
  LiveCall? _call;
  ChatController? _chat;
  bool _gone = false;

  @override
  void initState() {
    super.initState();
    unawaited(_wake(true));
    unawaited(_begin());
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
      final chat = _chat = _app.acquire(widget.profile, sid);
      final api = _app.api;
      final call = LiveCall(
        chat: chat,
        mic: _scope.mic,
        sound: _scope.sound,
        transcribe: (wav) => api.transcribe(widget.profile, wav),
        speak: (text) => api.speak(widget.profile, text),
        warm: () => api.post('/api/live/warm', {'profile': widget.profile}),
        privateRequestOpen: () => _requests.isNotEmpty,
        pause: TurnPause.values.asNameMap()[_app.prefs.pause] ?? TurnPause.normal,
        talkOver: _app.prefs.talkOver,
      );
      call.addListener(_onCall);
      setState(() => _call = call);
      unawaited(_pulse.repeat(reverse: true));
      await call.start();
    } on ApiException catch (e) {
      _leave(e.message);
    }
  }

  List<OwnerRequest> get _requests => _app.ownerRequests.where((r) => r.profile == widget.profile).toList();

  void _onCall() {
    if (_call?.ended ?? false) _leave(_call!.endMessage);
  }

  void _leave([String? message]) {
    if (_gone || !mounted) return;
    _gone = true;
    if (message != null) say(context, message);
    Navigator.of(context).pop();
  }

  @override
  void dispose() {
    _gone = true;
    _call?.removeListener(_onCall);
    _call?.dispose();
    if (_chat != null) _app.release(_chat!);
    _pulse.dispose();
    unawaited(_wake(false));
    super.dispose();
  }

  String _detail(LiveCall c) {
    final secs = DateTime.now().difference(c.busySince ?? DateTime.now());
    return switch (c.state) {
      CallState.working => 'Using ${(c.tool ?? 'a tool').replaceFirst(RegExp('^mcp_+'), '').replaceAll(RegExp('_+'), ' ')}'
          ' · ${clock(secs)}',
      CallState.thinking => secs.inSeconds > 3 ? clock(secs) : '',
      CallState.speaking => c.talkOver ? 'Talk or tap the circle to interrupt' : 'Tap the circle to interrupt',
      CallState.waiting => 'Voice cannot answer this. Tap below.',
      CallState.listening => 'Just talk',
      CallState.muted => 'It cannot hear you',
      _ => '',
    };
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context); // private requests arrive here
    final c = Theme.of(context).colorScheme;
    final call = _call;
    return CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.keyM): () => call?.setMuted(!call.muted),
        const SingleActivator(LogicalKeyboardKey.escape): () => _leave(),
      },
      child: Focus(
        autofocus: true,
        child: Scaffold(
          backgroundColor: c.surfaceContainerLowest,
          body: SafeArea(
            child: ListenableBuilder(
              listenable: Listenable.merge([call, _chat]),
              builder: (context, _) {
                final state = call?.state ?? CallState.connecting;
                final prompts = _chat?.prompts ?? const <Prompt>[];
                return Column(children: [
                  Padding(
                    padding: const EdgeInsets.fromLTRB(20, 14, 20, 0),
                    child: Row(children: [
                      Expanded(
                          child: Text(app.labelOf(widget.profile), style: Theme.of(context).textTheme.titleLarge)),
                      Text(call == null ? '0:00' : clock(DateTime.now().difference(call.startedAt))),
                    ]),
                  ),
                  Expanded(
                    child: Center(
                      child: SingleChildScrollView(
                        padding: const EdgeInsets.all(20),
                        child: ConstrainedBox(
                          constraints: const BoxConstraints(maxWidth: 560),
                          child: Column(children: [
                            _Circle(call: call, state: state, pulse: _pulse),
                            const SizedBox(height: 22),
                            Semantics(
                              liveRegion: true,
                              child: Text(state.label, style: Theme.of(context).textTheme.headlineSmall),
                            ),
                            const SizedBox(height: 4),
                            Text(call == null ? '' : _detail(call), style: TextStyle(color: c.onSurfaceVariant)),
                            const SizedBox(height: 14),
                            for (final r in _requests) OwnerCard(key: ValueKey(r.id), request: r),
                            for (final p in prompts) PromptCard(key: ValueKey(p.id), chat: _chat!, prompt: p),
                            if (call != null && call.captionYou.isNotEmpty)
                              Padding(
                                padding: const EdgeInsets.only(top: 8),
                                child: Text(call.captionYou,
                                    textAlign: TextAlign.center, style: TextStyle(color: c.onSurfaceVariant)),
                              ),
                            if (call != null && call.captionAgent.isNotEmpty)
                              Padding(
                                padding: const EdgeInsets.only(top: 8),
                                child: Text(call.captionAgent,
                                    textAlign: TextAlign.center, style: Theme.of(context).textTheme.titleMedium),
                              ),
                            if (call != null && call.note.isNotEmpty)
                              Padding(
                                padding: const EdgeInsets.only(top: 10),
                                child: Text(call.note,
                                    textAlign: TextAlign.center, style: TextStyle(color: c.error)),
                              ),
                          ]),
                        ),
                      ),
                    ),
                  ),
                  Padding(
                    padding: const EdgeInsets.fromLTRB(20, 0, 20, 24),
                    child: Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                      _RoundButton(
                        icon: call?.muted ?? false ? Icons.mic_off : Icons.mic,
                        label: call?.muted ?? false ? 'Unmute' : 'Mute',
                        color: call?.muted ?? false ? c.primary : c.surfaceContainerHighest,
                        onColor: call?.muted ?? false ? c.onPrimary : c.onSurface,
                        onTap: call == null ? null : () => call.setMuted(!call.muted),
                      ),
                      const SizedBox(width: 48),
                      _RoundButton(
                        icon: Icons.call_end,
                        label: 'End',
                        color: const Color(0xFFC0392B),
                        onColor: Colors.white,
                        onTap: _leave,
                      ),
                    ]),
                  ),
                ]);
              },
            ),
          ),
        ),
      ),
    );
  }
}

class _Circle extends StatelessWidget {
  const _Circle({required this.call, required this.state, required this.pulse});
  final LiveCall? call;
  final CallState state;
  final Animation<double> pulse;

  @override
  Widget build(BuildContext context) {
    final c = Theme.of(context).colorScheme;
    final color = switch (state) {
      CallState.speaking => c.primary,
      CallState.hearing || CallState.transcribing => const Color(0xFF6FA287),
      CallState.waiting => const Color(0xFFD9A441),
      CallState.muted || CallState.connecting || CallState.reconnecting => c.surfaceContainerHighest,
      _ => const Color(0xFF8A5A49),
    };
    return Semantics(
      button: true,
      label: 'Interrupt',
      child: GestureDetector(
        onTap: call?.interruptSpeech,
        child: AnimatedBuilder(
          animation: pulse,
          builder: (_, _) {
            final voice = state == CallState.speaking || state == CallState.thinking || state == CallState.working
                ? pulse.value * 0.5
                : call?.level ?? 0;
            return SizedBox.square(
              dimension: 200,
              child: Center(
                child: Container(
                  width: 130 + 50 * voice,
                  height: 130 + 50 * voice,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: color,
                    boxShadow: [BoxShadow(color: color.withValues(alpha: 0.45), blurRadius: 30 + 40 * voice)],
                  ),
                  child: Icon(
                      switch (state) {
                        CallState.speaking => Icons.graphic_eq,
                        CallState.waiting => Icons.touch_app,
                        CallState.muted => Icons.mic_off,
                        CallState.thinking || CallState.working => Icons.more_horiz,
                        _ => Icons.mic,
                      },
                      size: 46,
                      color: Colors.white),
                ),
              ),
            );
          },
        ),
      ),
    );
  }
}

class _RoundButton extends StatelessWidget {
  const _RoundButton(
      {required this.icon, required this.label, required this.color, required this.onColor, required this.onTap});
  final IconData icon;
  final String label;
  final Color color, onColor;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Column(mainAxisSize: MainAxisSize.min, children: [
        IconButton.filled(
          tooltip: label,
          onPressed: onTap,
          iconSize: 30,
          padding: const EdgeInsets.all(18),
          style: IconButton.styleFrom(backgroundColor: color, foregroundColor: onColor),
          icon: Icon(icon),
        ),
        const SizedBox(height: 6),
        Text(label),
      ]);
}
