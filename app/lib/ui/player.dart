/// Recordings: the player in a message, and voice replies that play by themselves.
library;

import 'dart:async';
import 'dart:typed_data';

import 'package:material_ui/material_ui.dart';

import '../live/audio_io.dart' hide Clip;
import 'kit.dart';
import 'parts.dart';
import 'scope.dart';

String clock(num seconds) => '${seconds ~/ 60}:${(seconds.toInt() % 60).toString().padLeft(2, '0')}';

/// Plays one recording at a time, wherever it was started.
class Player extends ChangeNotifier {
  Player(this.sound);
  final Sound sound;

  /// What is playing: the id given to [play].
  Object? current;
  String label = '';
  Track? _track;
  final _queue = <(Object, String, Future<Uint8List> Function())>[];
  Timer? _tick;
  double speed = 1;

  bool get paused => _track?.paused ?? false;
  int get waiting => _queue.length;
  Duration get position => _track?.position ?? Duration.zero;
  Duration get length => _track?.length ?? Duration.zero;

  /// Set when the recording started by itself, so a small control floats over the page.
  bool floating = false;

  Future<void> play(Object id, Future<Uint8List> Function() load) async {
    stop();
    await _run(id, load);
  }

  /// A spoken reply that has just arrived.
  Future<void> enqueue(Object id, String label, Future<Uint8List> Function() load) async {
    if (current == id || _queue.any((q) => q.$1 == id)) return;
    if (current != null) {
      _queue.add((id, label, load));
      return notifyListeners();
    }
    floating = true;
    this.label = label;
    await attempt(() => _run(id, load));
    if (_queue.isNotEmpty) {
      final (i, l, f) = _queue.removeAt(0);
      unawaited(enqueue(i, l, f));
    }
  }

  Future<void> _run(Object id, Future<Uint8List> Function() load) async {
    current = id;
    notifyListeners();
    try {
      final bytes = await load();
      if (current != id) return;
      final t = await sound.openFile(bytes);
      if (current != id) return t.stop();
      _track = t..speed = speed;
      _tick = Timer.periodic(const Duration(milliseconds: 200), (_) => notifyListeners());
      notifyListeners();
      await t.done;
    } finally {
      if (current == id) _clear();
    }
  }

  void _clear() {
    _tick?.cancel();
    _track = null;
    current = null;
    floating = false;
    notifyListeners();
  }

  void toggle() {
    final t = _track;
    if (t != null) t.paused = !t.paused;
    notifyListeners();
  }

  void seek(double part) {
    _track?.seek(length * part.clamp(0, 1));
    notifyListeners();
  }

  void faster() {
    const all = [1.0, 1.25, 1.5, 2.0];
    speed = all[(all.indexOf(speed) + 1) % all.length];
    _track?.speed = speed;
    notifyListeners();
  }

  void stop() {
    _queue.clear();
    _track?.stop();
    if (current != null) _clear();
  }
}

class PlayerScope extends InheritedNotifier<Player> {
  const PlayerScope({super.key, required Player player, required super.child}) : super(notifier: player);
  static Player of(BuildContext c) => c.dependOnInheritedWidgetOfExactType<PlayerScope>()!.notifier!;
  static Player read(BuildContext c) => c.getInheritedWidgetOfExactType<PlayerScope>()!.notifier!;
}

String _x(double v) => '${v.toString().replaceFirst(RegExp(r'\.0$'), '')}×';

class VoiceNote extends StatefulWidget {
  const VoiceNote({
    super.key,
    required this.id,
    required this.load,
    this.label = 'Voice note',
    this.transcript = '',
    this.seconds,
    this.missing = 'Audio file is no longer available',
  });
  final Object id;

  /// Null: there is nothing to play.
  final Future<Uint8List> Function()? load;
  final String label, transcript, missing;
  final double? seconds;

  @override
  State<VoiceNote> createState() => _VoiceNoteState();
}

class _VoiceNoteState extends State<VoiceNote> {
  bool _gone = false;

  Future<void> _play() async {
    final player = PlayerScope.read(context);
    if (player.current == widget.id) return player.toggle();
    if (!await attempt(() => player.play(widget.id, widget.load!)) && mounted) setState(() => _gone = true);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal, player = PlayerScope.of(context);
    final on = player.current == widget.id;
    final total = on && player.length > Duration.zero ? player.length.inMilliseconds / 1000 : widget.seconds;
    final at = on ? player.position.inMilliseconds / 1000 : 0.0;
    final part = total == null || total <= 0 ? 0.0 : (at / total).clamp(0.0, 1.0);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: [
        Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            Ico('mic', color: p.faint),
            const SizedBox(width: 5),
            Text(
              widget.label.toUpperCase(),
              style: TextStyle(fontSize: 11, letterSpacing: .66, fontWeight: FontWeight.w600, color: p.faint),
            ),
            if (widget.seconds != null) Faint(' · ${clock(widget.seconds!.round())}', size: 11),
          ],
        ),
        const SizedBox(height: 6),
        if (_gone || widget.load == null)
          Faint(widget.missing)
        else
          Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                height: 32,
                width: 250,
                padding: const EdgeInsets.symmetric(horizontal: 4),
                decoration: BoxDecoration(
                  color: p.panel2,
                  borderRadius: BorderRadius.circular(16),
                  border: Border.all(color: p.border2),
                ),
                child: Row(
                  children: [
                    IconBtn(
                      on && !player.paused ? 'pause' : 'play',
                      on && !player.paused ? 'Pause' : 'Play',
                      sm: true,
                      onTap: _play,
                    ),
                    const SizedBox(width: 4),
                    Text(
                      '${clock(at)}${total == null ? '' : ' / ${clock(total.round())}'}',
                      style: TextStyle(fontSize: 11.5, color: p.text2),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: LayoutBuilder(
                        builder: (context, c) => GestureDetector(
                          behavior: HitTestBehavior.opaque,
                          onTapDown: on ? (d) => player.seek(d.localPosition.dx / c.maxWidth) : null,
                          onHorizontalDragUpdate: on ? (d) => player.seek(d.localPosition.dx / c.maxWidth) : null,
                          child: SizedBox(height: 24, child: Center(child: Meter(part * 85))),
                        ),
                      ),
                    ),
                    const SizedBox(width: 8),
                  ],
                ),
              ),
              const SizedBox(width: 8),
              Tap(
                onTap: player.faster,
                tip: 'Playback speed',
                label: 'Playback speed',
                builder: (_, _) => Container(
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                  decoration: BoxDecoration(
                    color: p.panel2,
                    borderRadius: BorderRadius.circular(6),
                    border: Border.all(color: p.border2),
                  ),
                  child: Text(_x(player.speed), style: mono(11, color: p.muted)),
                ),
              ),
            ],
          ),
        if (widget.transcript.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 6),
            child: Text(
              widget.transcript,
              style: TextStyle(fontSize: 13.5, fontStyle: FontStyle.italic, color: p.text2),
            ),
          ),
      ],
    );
  }
}

/// Floats over the page while a voice reply plays.
class NowPlaying extends StatelessWidget {
  const NowPlaying({super.key});

  @override
  Widget build(BuildContext context) {
    final player = PlayerScope.of(context), p = context.pal;
    if (player.current == null || !player.floating) return const SizedBox.shrink();
    return Container(
      padding: const EdgeInsets.fromLTRB(12, 6, 8, 6),
      decoration: BoxDecoration(
        color: p.panel2,
        borderRadius: BorderRadius.circular(99),
        border: Border.all(color: p.accentLine),
        boxShadow: [BoxShadow(color: p.shadow, blurRadius: 30, offset: const Offset(0, 10))],
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Ico('volume', size: 14, color: p.accent),
          const SizedBox(width: 8),
          ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 220),
            child: Text(
              player.label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12.5, color: p.text),
            ),
          ),
          if (player.waiting > 0) ...[const SizedBox(width: 8), Faint('+${player.waiting}')],
          const SizedBox(width: 8),
          IconBtn(player.paused ? 'play' : 'pause', player.paused ? 'Play' : 'Pause', sm: true, onTap: player.toggle),
          IconBtn('stop', 'Stop voice playback', sm: true, onTap: player.stop),
        ],
      ),
    );
  }
}
