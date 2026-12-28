/// Small pieces shared by the pages.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import '../live/audio_io.dart' hide Clip;
import 'live_call_page.dart';

/// Gives every page the state, the microphone and the sound output.
class AppScope extends InheritedNotifier<AppState> {
  const AppScope({super.key, required AppState app, required this.mic, required this.sound, required super.child})
      : super(notifier: app);
  final Mic mic;
  final Sound sound;

  /// Rebuilds the caller when the state changes.
  static AppState of(BuildContext c) => c.dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;

  /// Without rebuilding, for callbacks.
  static AppScope read(BuildContext c) => c.getInheritedWidgetOfExactType<AppScope>()!;
}

void say(BuildContext context, String message) {
  if (!context.mounted) return;
  ScaffoldMessenger.of(context)
    ..hideCurrentSnackBar()
    ..showSnackBar(SnackBar(content: Text(message)));
}

/// Runs an action and shows its error. True when it worked.
Future<bool> attempt(BuildContext context, Future<void> Function() action) async {
  try {
    await action();
    return true;
  } on ApiException catch (e) {
    if (context.mounted) say(context, e.message);
  } on MicException catch (e) {
    if (context.mounted) say(context, e.message);
  }
  return false;
}

Future<bool> confirm(BuildContext context, String title, String body, String yes) async =>
    await showDialog<bool>(
      context: context,
      builder: (c) => AlertDialog(
        title: Text(title),
        content: Text(body),
        actions: [
          TextButton(onPressed: () => Navigator.pop(c, false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(c, true), child: Text(yes)),
        ],
      ),
    ) ??
    false;

/// Opens a Live call with an agent: one tap, no questions.
/// With [sessionId] the call uses that conversation, otherwise the agent's main one.
void startLiveCall(BuildContext context, String profile, {String? sessionId}) {
  final scope = AppScope.read(context);
  scope.sound.stopFile();
  unawaited(Navigator.of(context, rootNavigator: true).push(MaterialPageRoute<void>(
    fullscreenDialog: true,
    builder: (_) => LiveCallPage(profile: profile, sessionId: sessionId),
  )));
}

class LiveButton extends StatelessWidget {
  const LiveButton({super.key, required this.agent, this.large = false});
  final Agent agent;
  final bool large;

  @override
  Widget build(BuildContext context) => Semantics(
        label: 'Live call with ${agent.label}',
        button: true,
        child: ExcludeSemantics(
          child: FilledButton.icon(
            style: large
                ? FilledButton.styleFrom(
                    padding: const EdgeInsets.symmetric(horizontal: 28, vertical: 20),
                    textStyle: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600))
                : null,
            onPressed: () => startLiveCall(context, agent.id),
            icon: const Icon(Icons.graphic_eq),
            label: const Text('Live'),
          ),
        ),
      );
}

class AgentAvatar extends StatelessWidget {
  const AgentAvatar(this.agent, {super.key, this.size = 44, this.dot});
  final Agent agent;
  final double size;
  final Color? dot;

  @override
  Widget build(BuildContext context) {
    final hue = agent.id.codeUnits.fold(17, (a, b) => (a * 31 + b) % 360).toDouble();
    final initial = agent.label.trim().isEmpty ? '?' : agent.label.trim().characters.first.toUpperCase();
    return SizedBox.square(
      dimension: size,
      child: Stack(clipBehavior: Clip.none, children: [
        Container(
          alignment: Alignment.center,
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            color: HSLColor.fromAHSL(1, hue, 0.35, 0.42).toColor(),
          ),
          child: Text(initial,
              style: TextStyle(color: Colors.white, fontSize: size * 0.42, fontWeight: FontWeight.w600)),
        ),
        if (dot != null)
          Positioned(
            right: 0,
            bottom: 0,
            child: Container(
              width: size * 0.28,
              height: size * 0.28,
              decoration: BoxDecoration(
                  color: dot,
                  shape: BoxShape.circle,
                  border: Border.all(color: Theme.of(context).colorScheme.surface, width: 2)),
            ),
          ),
      ]),
    );
  }
}

/// A message in the middle of an empty page.
class Hint extends StatelessWidget {
  const Hint(this.icon, this.title, this.body, {super.key, this.action});
  final IconData icon;
  final String title, body;
  final Widget? action;

  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(32),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Icon(icon, size: 40, color: Theme.of(context).colorScheme.onSurfaceVariant),
            const SizedBox(height: 12),
            Text(title, style: Theme.of(context).textTheme.titleMedium, textAlign: TextAlign.center),
            const SizedBox(height: 6),
            ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Text(body,
                  textAlign: TextAlign.center,
                  style: TextStyle(color: Theme.of(context).colorScheme.onSurfaceVariant)),
            ),
            if (action != null) ...[const SizedBox(height: 16), action!],
          ]),
        ),
      );
}

/// Says when the server or Hermes is out of reach.
class ConnectionBanner extends StatelessWidget {
  const ConnectionBanner({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final text = !app.online
        ? (app.error ?? 'Reconnecting to the server…')
        : app.boot != null && !app.hermesConnected
            ? 'The server cannot reach Hermes right now. You can read, but not send.'
            : null;
    if (text == null) return const SizedBox.shrink();
    final c = Theme.of(context).colorScheme;
    return Material(
      color: c.errorContainer,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
        child: Row(children: [
          Icon(Icons.cloud_off, size: 18, color: c.onErrorContainer),
          const SizedBox(width: 10),
          Expanded(child: Text(text, style: TextStyle(color: c.onErrorContainer))),
        ]),
      ),
    );
  }
}

String shortTime(DateTime? t) {
  if (t == null) return '';
  final now = DateTime.now();
  String two(int n) => n.toString().padLeft(2, '0');
  if (t.year == now.year && t.month == now.month && t.day == now.day) return '${two(t.hour)}:${two(t.minute)}';
  return t.year == now.year ? '${t.month}/${t.day}' : '${t.year}/${t.month}/${t.day}';
}

String clock(Duration d) => '${d.inMinutes}:${(d.inSeconds % 60).toString().padLeft(2, '0')}';
