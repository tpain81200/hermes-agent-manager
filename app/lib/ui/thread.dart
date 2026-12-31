/// What the Hermes chats and the Claude Code chats share: the scrolling thread, bubbles, tool rows, the composer.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:io' show FileSystemException;
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:desktop_drop/desktop_drop.dart';
import 'package:file_selector/file_selector.dart';
import 'package:flutter/gestures.dart' show PointerDeviceKind, kPrimaryButton;
import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/native.dart';
import '../live/audio_io.dart' hide Clip;
import '../live/live_core.dart';
import 'bottom.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'parts.dart';
import 'player.dart';
import 'scope.dart';

/// Keeps what the user reads in place while the newest message grows below it.
class _KeepPlace extends ClampingScrollPhysics {
  const _KeepPlace(this.growsAbove, {super.parent});

  /// Older messages were put on top: nothing to correct.
  final bool Function() growsAbove;

  @override
  _KeepPlace applyTo(ScrollPhysics? ancestor) => _KeepPlace(growsAbove, parent: buildParent(ancestor));

  @override
  double adjustPositionForNewDimensions({
    required ScrollMetrics oldPosition,
    required ScrollMetrics newPosition,
    required bool isScrolling,
    required double velocity,
  }) {
    final at = super.adjustPositionForNewDimensions(
      oldPosition: oldPosition,
      newPosition: newPosition,
      isScrolling: isScrolling,
      velocity: velocity,
    );
    if (oldPosition.pixels < 80 || growsAbove()) return at;
    return (at + newPosition.maxScrollExtent - oldPosition.maxScrollExtent).clamp(
      newPosition.minScrollExtent,
      newPosition.maxScrollExtent,
    );
  }
}

typedef Block = ({String key, Object sig, WidgetBuilder build});

/// Newest at the bottom. A block whose [Block.sig] is unchanged keeps its widget.
class ThreadScroll extends StatefulWidget {
  const ThreadScroll({super.key, required this.blocks, this.growsAbove = false});
  final List<Block> blocks;
  final bool growsAbove;

  @override
  State<ThreadScroll> createState() => ThreadScrollState();
}

class ThreadScrollState extends State<ThreadScroll> {
  final _c = ScrollController();
  final _away = ValueNotifier(false);
  var _made = <String, (Object, Widget)>{};
  late bool _above = widget.growsAbove;

  @override
  void initState() {
    super.initState();
    _c.addListener(() => _away.value = _c.offset > 80);
  }

  @override
  void didUpdateWidget(ThreadScroll oldWidget) {
    super.didUpdateWidget(oldWidget);
    _above = widget.growsAbove || oldWidget.growsAbove;
  }

  @override
  void dispose() {
    _c.dispose();
    _away.dispose();
    super.dispose();
  }

  void toEnd() {
    if (_c.hasClients) {
      unawaited(_c.animateTo(0, duration: const Duration(milliseconds: 250), curve: Curves.easeOut));
    }
  }

  @override
  Widget build(BuildContext context) {
    final next = <String, (Object, Widget)>{};
    final list = <Widget>[];
    for (final b in widget.blocks) {
      if (next.containsKey(b.key)) continue;
      final was = _made[b.key];
      final e = was != null && was.$1 == b.sig
          ? was
          : (
              b.sig,
              RepaintBoundary(
                key: ValueKey(b.key),
                child: Builder(key: UniqueKey(), builder: b.build),
              ) as Widget,
            );
      next[b.key] = e;
      list.add(e.$2);
    }
    _made = next;
    final phone = context.phone;
    return Stack(
      children: [
        Positioned.fill(
          // Starts at the newest message; a short talk stays at the top.
          child: LayoutBuilder(
            builder: (context, box) => SingleChildScrollView(
              controller: _c,
              reverse: true,
              physics: _KeepPlace(() => _above),
              child: Container(
                alignment: Alignment.topCenter,
                constraints: BoxConstraints(minHeight: box.maxHeight),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 820),
                  child: Padding(
                    padding: phone
                        ? const EdgeInsets.fromLTRB(14, 16, 14, 20)
                        : const EdgeInsets.fromLTRB(22, 20, 22, 28),
                    child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: list),
                  ),
                ),
              ),
            ),
          ),
        ),
        Positioned(
          right: phone ? 14 : 26,
          bottom: 12,
          child: ValueListenableBuilder(
            valueListenable: _away,
            builder: (_, away, _) =>
                away ? Btn('Latest', icon: 'chevDown', sm: true, onTap: toEnd) : const SizedBox.shrink(),
          ),
        ),
      ],
    );
  }
}

class DaySep extends StatelessWidget {
  const DaySep(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, line = Expanded(child: Container(height: 1, color: p.border));
    return Padding(
      padding: const EdgeInsets.only(top: 18, bottom: 10),
      child: Row(
        children: [
          line,
          const SizedBox(width: 12),
          Text(
            text,
            style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w500, color: p.faint),
          ),
          const SizedBox(width: 12),
          line,
        ],
      ),
    );
  }
}

/// Shows its copy button under the mouse, or after a tap on a phone.
class Msg extends StatefulWidget {
  const Msg({super.key, required this.builder});
  final Widget Function(BuildContext context, bool near) builder;

  @override
  State<Msg> createState() => _MsgState();
}

class _MsgState extends State<Msg> {
  bool _near = false;

  @override
  Widget build(BuildContext context) => MouseRegion(
    onEnter: (_) => setState(() => _near = true),
    onExit: (_) => setState(() => _near = false),
    child: Listener(
      onPointerUp: (e) => e.kind == PointerDeviceKind.touch && !_near ? setState(() => _near = true) : null,
      child: Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: widget.builder(context, _near)),
    ),
  );
}

class NearCopy extends StatelessWidget {
  const NearCopy(this.near, this.text, {super.key});
  final bool near;
  final String text;

  @override
  Widget build(BuildContext context) => Opacity(
    opacity: near ? 1 : 0,
    child: ExcludeSemantics(excluding: !near, child: CopyBtn(() => text)),
  );
}

class Stamp extends StatelessWidget {
  const Stamp(this.children, {super.key, this.right = false});
  final List<Widget> children;
  final bool right;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(top: 4),
    child: DefaultTextStyle.merge(
      style: TextStyle(fontSize: 11, color: context.pal.faint, height: 1.4),
      child: Wrap(
        spacing: 8,
        crossAxisAlignment: WrapCrossAlignment.center,
        alignment: right ? WrapAlignment.end : WrapAlignment.start,
        children: children,
      ),
    ),
  );
}

/// The small "where it came from" remark of a message.
class Via extends StatelessWidget {
  const Via(this.icon, this.text, {super.key, this.tip});
  final String icon, text;
  final String? tip;

  @override
  Widget build(BuildContext context) {
    final w = Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        Ico(icon, size: 11, color: context.pal.faint),
        const SizedBox(width: 4),
        Text(text, style: const TextStyle(fontSize: 10.5)),
      ],
    );
    return tip == null ? w : Tooltip(message: tip!, child: w);
  }
}

class UserBubble extends StatelessWidget {
  const UserBubble({super.key, required this.children, required this.stamp, required this.text, this.faded = false});
  final List<Widget> children, stamp;
  final String text;
  final bool faded;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, phone = context.phone;
    return LayoutBuilder(
      builder: (context, c) => Msg(
        builder: (context, near) => Column(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Opacity(
              opacity: faded ? .8 : 1,
              child: Container(
                constraints: BoxConstraints(maxWidth: math.min(620, c.maxWidth * (phone ? .92 : .86))),
                padding: const EdgeInsets.symmetric(horizontal: 13, vertical: 9),
                decoration: BoxDecoration(
                  color: p.bubble,
                  border: Border.all(color: faded ? p.border2 : p.border),
                  borderRadius: const BorderRadius.only(
                    topLeft: Radius.circular(14),
                    topRight: Radius.circular(14),
                    bottomRight: Radius.circular(4),
                    bottomLeft: Radius.circular(14),
                  ),
                ),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: children,
                ),
              ),
            ),
            Stamp([if (text.isNotEmpty) NearCopy(near, text), ...stamp], right: true),
          ],
        ),
      ),
    );
  }
}

/// A message of the agent, with its picture at the side on a wide screen.
class AgentRow extends StatelessWidget {
  const AgentRow({super.key, required this.avatar, required this.child});
  final Widget? avatar;
  final Widget child;

  @override
  Widget build(BuildContext context) => Row(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      if (!context.phone) ...[SizedBox(width: 26, child: avatar), const SizedBox(width: 12)],
      Expanded(child: child),
    ],
  );
}

class FileTag extends StatelessWidget {
  const FileTag(
    this.icon,
    this.name, {
    super.key,
    this.size,
    this.busy = false,
    this.onTap,
    this.onRemove,
    this.removeLabel,
  });
  final String icon, name;
  final String? size, removeLabel;
  final bool busy;
  final VoidCallback? onTap, onRemove;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final w = Container(
      padding: const EdgeInsets.fromLTRB(8, 3, 4, 3),
      decoration: BoxDecoration(
        color: p.panel2,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: p.border),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          busy ? const Spinner() : Ico(icon),
          const SizedBox(width: 6),
          Flexible(
            child: Text(
              name,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12, color: p.text),
            ),
          ),
          const SizedBox(width: 4),
          if (size != null) ...[Faint(size!), const SizedBox(width: 4)],
          if (onRemove != null) IconBtn('x', removeLabel ?? 'Remove $name', sm: true, onTap: onRemove),
        ],
      ),
    );
    return onTap == null ? w : Tap(onTap: onTap, label: name, builder: (_, _) => w);
  }
}

/// A picture that needs the sign-in to be fetched. A tap opens it.
class Picture extends StatefulWidget {
  const Picture(this.load, {super.key, this.name = 'image'});
  final Future<Uint8List> Function() load;
  final String name;

  @override
  State<Picture> createState() => _PictureState();
}

class _PictureState extends State<Picture> {
  late final _bytes = widget.load();

  @override
  Widget build(BuildContext context) => FutureBuilder(
    future: _bytes,
    builder: (context, s) {
      if (s.hasError) return const FileTag('image', 'Image no longer on the server');
      if (!s.hasData) return const FileTag('image', 'Image', busy: true);
      return Tap(
        label: widget.name,
        onTap: () => showDialog<void>(
          context: context,
          builder: (context) => GestureDetector(
            onTap: () => Navigator.pop(context),
            child: InteractiveViewer(maxScale: 8, child: Center(child: Image.memory(s.data!))),
          ),
        ),
        builder: (context, _) => Container(
          constraints: const BoxConstraints(maxWidth: 240, maxHeight: 200),
          clipBehavior: Clip.antiAlias,
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: context.pal.border),
          ),
          child: Image.memory(
            s.data!,
            cacheWidth: 720,
            errorBuilder: (_, _, _) => const FileTag('image', 'Image cannot be shown'),
          ),
        ),
      );
    },
  );
}

// ------------------------------------------------------------------------------------------ tools

Map<String, dynamic>? _args(String s) {
  try {
    final j = jsonDecode(s);
    return j is Map ? j.cast<String, dynamic>() : null;
  } on FormatException {
    return null;
  }
}

String toolLabel(String args) {
  final j = _args(args);
  if (j != null) {
    for (final k in const [
      'command', 'cmd', 'path', 'file_path', 'query', 'url', 'pattern', 'name', 'prompt', 'goal', 'action', 'text', //
    ]) {
      final v = j[k];
      if (v is String && v.isNotEmpty) return clip(v.split('\n').first, 160);
    }
  }
  return clip(args.replaceAll(RegExp(r'\s+'), ' '), 120);
}

String clip(String s, int n) => s.length > n ? s.substring(0, n) : s;

class SmallLabel extends StatelessWidget {
  const SmallLabel(this.text, {super.key, this.path});
  final String text;
  final String? path;

  @override
  Widget build(BuildContext context) {
    final s = TextStyle(fontSize: 10.5, letterSpacing: .84, fontWeight: FontWeight.w600, color: context.pal.faint);
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Text.rich(
        TextSpan(
          text: text.toUpperCase(),
          style: s,
          children: [
            if (path != null)
              TextSpan(
                text: '  $path',
                style: mono(11, color: context.pal.muted),
              ),
          ],
        ),
      ),
    );
  }
}

class ToolFold extends StatelessWidget {
  const ToolFold({
    super.key,
    this.id,
    required this.name,
    required this.label,
    this.running = false,
    this.failed = false,
    this.icon = 'tool',
    this.extra,
    required this.body,
  });
  final String? id;
  final String name, label, icon;
  final bool running, failed;
  final Widget? extra;
  final List<Widget> Function(BuildContext) body;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Fold(
      id: id,
      fixed: true,
      summary: [
        running ? const Spinner() : Ico(icon, size: 14),
        Text(
          name,
          style: TextStyle(fontWeight: FontWeight.w600, color: failed ? p.red : p.accentFg),
        ),
        Flexible(
          child: ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 520),
            child: Text(
              label,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(color: p.muted),
            ),
          ),
        ),
        ?extra,
      ],
      body: (context) => Padding(
        padding: const EdgeInsets.fromLTRB(18, 4, 0, 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            for (final (i, w) in body(context).indexed)
              Padding(
                padding: EdgeInsets.only(top: i == 0 ? 0 : 6),
                child: w,
              ),
          ],
        ),
      ),
    );
  }
}

/// Several steps between two pieces of text, folded into one row.
class StepsFold extends StatelessWidget {
  const StepsFold({
    super.key,
    this.id,
    required this.icon,
    required this.label,
    this.extra = '',
    this.busy = false,
    required this.steps,
  });
  final String? id;
  final String icon, label, extra;
  final bool busy;
  final List<Widget> Function() steps;

  @override
  Widget build(BuildContext context) => Fold(
    id: id,
    margin: const EdgeInsets.only(top: 4, bottom: 6),
    summary: [
      Ico(icon, size: 14),
      Text(label),
      if (extra.isNotEmpty)
        Flexible(
          child: Text(
            '· $extra',
            overflow: TextOverflow.ellipsis,
            style: TextStyle(color: context.pal.faint),
          ),
        ),
      if (busy) const Spinner(),
    ],
    body: (context) => Container(
      margin: const EdgeInsets.fromLTRB(8, 4, 0, 2),
      padding: const EdgeInsets.only(left: 12),
      decoration: BoxDecoration(
        border: Border(left: BorderSide(color: context.pal.border)),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: steps()),
    ),
  );
}

class ThinkFold extends StatelessWidget {
  const ThinkFold(this.id, this.text, {super.key});
  final String id, text;

  @override
  Widget build(BuildContext context) =>
      Fold(id: id, summary: const [Ico('brain', size: 14), Text('Thinking')], body: (context) => ThinkText(text));
}

class ThinkText extends StatelessWidget {
  const ThinkText(this.text, {super.key, this.live = false});
  final String text;
  final bool live;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      margin: EdgeInsets.fromLTRB(live ? 0 : 18, live ? 2 : 4, 0, live ? 6 : 8),
      padding: const EdgeInsets.only(left: 10),
      decoration: BoxDecoration(
        border: Border(left: BorderSide(color: p.border, width: 2)),
      ),
      child: SelectableText(
        live && text.length > 600 ? text.substring(text.length - 600) : text,
        style: TextStyle(fontSize: 13, height: 1.5, color: p.muted),
      ),
    );
  }
}

class AgentStrip extends StatelessWidget {
  const AgentStrip(this.running, {super.key, required this.onView});
  final int running;
  final VoidCallback onView;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
      decoration: BoxDecoration(
        color: p.accentSoft,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: p.accentLine),
      ),
      child: Row(
        children: [
          const Spinner(),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              '$running sub-agent${running > 1 ? 's' : ''} working',
              style: TextStyle(fontSize: 12.5, color: p.text2),
            ),
          ),
          Btn('View', kind: Kind.ghost, sm: true, onTap: onView),
        ],
      ),
    );
  }
}

class NowBtn extends StatelessWidget {
  const NowBtn({super.key, this.big = false, required this.tip, required this.onTap});
  final bool big;
  final String tip;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Opacity(
      opacity: onTap == null ? .4 : 1,
      child: Tap(
        onTap: onTap,
        tip: tip,
        builder: (context, _) => Container(
          height: big ? 34 : 28,
          padding: EdgeInsets.symmetric(horizontal: big ? 12 : 10),
          decoration: BoxDecoration(
            color: p.accentSoft,
            borderRadius: BorderRadius.circular(big ? 10 : 8),
            border: Border.all(color: p.accentLine),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              Ico('zap', size: 14, color: p.accentFg),
              const SizedBox(width: 5),
              Text(
                'Send now',
                style: TextStyle(fontSize: 12, height: 1.2, fontWeight: FontWeight.w600, color: p.accentFg),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class QueueRow extends StatefulWidget {
  const QueueRow({
    super.key,
    required this.text,
    required this.why,
    required this.nowTip,
    required this.onNow,
    required this.onCancel,
  });
  final String text, why, nowTip;
  final Future<void> Function()? onNow, onCancel;

  @override
  State<QueueRow> createState() => _QueueRowState();
}

class _QueueRowState extends State<QueueRow> {
  bool _busy = false;

  VoidCallback? _do(Future<void> Function()? f) => _busy || f == null
      ? null
      : () async {
          setState(() => _busy = true);
          await attempt(f);
          if (mounted) setState(() => _busy = false);
        };

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      margin: const EdgeInsets.only(bottom: 6),
      padding: const EdgeInsets.fromLTRB(12, 7, 8, 7),
      decoration: BoxDecoration(
        color: p.panel,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: p.border2),
      ),
      child: Row(
        children: [
          Ico('clock', color: p.text2),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              widget.text,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 12.5, color: p.text2),
            ),
          ),
          const SizedBox(width: 10),
          Faint(widget.why, size: 11),
          const SizedBox(width: 10),
          NowBtn(tip: widget.nowTip, onTap: _do(widget.onNow)),
          const SizedBox(width: 6),
          IconBtn('x', 'Remove from queue', sm: true, onTap: _do(widget.onCancel)),
        ],
      ),
    );
  }
}

/// Everything under the thread, as wide as the messages.
class ComposerWrap extends StatelessWidget {
  const ComposerWrap({super.key, required this.children});
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => KeepClear(
    child: Padding(
      padding: context.phone ? const EdgeInsets.fromLTRB(10, 6, 10, 10) : const EdgeInsets.fromLTRB(18, 8, 18, 14),
      child: Center(
        heightFactor: 1,
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: 820, maxHeight: MediaQuery.sizeOf(context).height * .6),
          child: SingleChildScrollView(
            reverse: true,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: children,
            ),
          ),
        ),
      ),
    ),
  );
}

typedef Chosen = ({String name, String icon, bool pending, String? size, VoidCallback remove});

class Composer extends StatefulWidget {
  const Composer({
    super.key,
    required this.draftKey,
    required this.hint,
    required this.label,
    required this.note,
    required this.noteIcon,
    required this.chosen,
    required this.types,
    required this.typesLabel,
    required this.attachTip,
    required this.onAttach,
    required this.onSend,
    required this.onStop,
    required this.running,
    required this.canStop,
    required this.blocked,
    this.onVoice,
    this.voiceBlocked,
    this.onLive,
    required this.nowTip,
    required this.stopTip,
    this.incoming,
    this.onIncoming,
  });

  /// Shared from another app: put into the text field and attached as soon as the conversation is ready.
  final Shared? incoming;

  /// It was taken.
  final VoidCallback? onIncoming;
  final String draftKey, hint, label, note, attachTip, typesLabel, nowTip, stopTip;

  /// Null: a spinner.
  final String? noteIcon;
  final List<Chosen> chosen;
  final List<String> types;
  final Future<void> Function(String name, Uint8List bytes) onAttach;

  /// False: it was not sent, the text comes back.
  final Future<bool> Function(String text, bool now) onSend;
  final VoidCallback onStop;
  final bool running, canStop, blocked;
  final Future<void> Function(Uint8List wav, double seconds)? onVoice;
  final String? Function()? voiceBlocked;
  final VoidCallback? onLive;

  @override
  State<Composer> createState() => _ComposerState();
}

class _ComposerState extends State<Composer> {
  late final _prefs = context.state.prefs;
  late final _text = TextEditingController(text: _prefs.get('draft.${widget.draftKey}', ''));
  late final _focus = FocusNode(onKeyEvent: _key);
  late final Mic _mic = AppScope.read(context).mic;
  Timer? _save;
  _ChatDropState? _area;

  StreamSubscription<Uint8List>? _rec;
  final _pcm = BytesBuilder(copy: false);
  final _levels = <double>[];
  bool _starting = false, _pressing = false, _hold = false, _finishSoon = false;
  DateTime _pressed = DateTime(0);

  double get _seconds => _pcm.length / (kMicRate * 2);

  @override
  void initState() {
    super.initState();
    _focus.addListener(_redraw);
    _text.addListener(_typed);
    _receive();
  }

  @override
  void didUpdateWidget(Composer old) {
    super.didUpdateWidget(old);
    _receive();
  }

  Shared? _received;

  void _receive() {
    final s = widget.incoming;
    if (s == null || widget.blocked || identical(s, _received)) return;
    _received = s;
    WidgetsBinding.instance.addPostFrameCallback((_) async {
      if (!mounted) return; // the next composer takes it
      widget.onIncoming?.call();
      if (s.text.isNotEmpty) {
        final was = _text.text.trimRight(), all = was.isEmpty ? s.text : '$was\n${s.text}';
        _text.value = TextEditingValue(
          text: all,
          selection: TextSelection.collapsed(offset: all.length),
        );
      }
      _focus.requestFocus();
      if (s.lost > 0)
        toast('${s.lost == 1 ? 'A file' : '${s.lost} files'} could not be read from the other app', 'err');
      try {
        await _take([for (final f in s.files) XFile(f.path, name: f.name)]);
      } on FileSystemException {
        toast('A shared file is no longer there', 'err');
      } finally {
        s.forget();
      }
    });
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _area = context.findAncestorStateOfType<_ChatDropState>()?..composer = this;
  }

  void _redraw() => setState(() {});

  void _typed() {
    _save?.cancel();
    _save = Timer(const Duration(milliseconds: 400), _keep);
  }

  void _keep() => _prefs.set('draft.${widget.draftKey}', _text.text);

  @override
  void dispose() {
    if (_area?.composer == this) _area!.composer = null;
    if (_save?.isActive ?? false) _keep();
    _save?.cancel();
    if (_rec != null || _starting) {
      unawaited(_rec?.cancel());
      unawaited(_mic.stop());
    }
    _text.dispose();
    _focus.dispose();
    super.dispose();
  }

  KeyEventResult _key(FocusNode _, KeyEvent e) {
    if (e is! KeyDownEvent) return KeyEventResult.ignored;
    final k = HardwareKeyboard.instance, mod = k.isControlPressed || k.isMetaPressed;
    if (e.logicalKey == LogicalKeyboardKey.escape && widget.running) {
      widget.onStop();
      return KeyEventResult.handled;
    }
    if (e.logicalKey != LogicalKeyboardKey.enter || _text.value.composing.isValid) return KeyEventResult.ignored;
    if (k.isShiftPressed && mod) {
      unawaited(_send(now: true));
      return KeyEventResult.handled;
    }
    if (k.isShiftPressed || (context.phone && !mod)) return KeyEventResult.ignored;
    unawaited(_send());
    return KeyEventResult.handled;
  }

  bool get _has => _text.text.trim().isNotEmpty || widget.chosen.any((c) => !c.pending);

  Future<void> _send({bool now = false}) async {
    if (!_has || widget.blocked || widget.chosen.any((c) => c.pending)) return;
    final text = _text.text;
    _text.clear();
    if (!await widget.onSend(text.trim(), now) && mounted && _text.text.isEmpty) _text.text = text;
  }

  Future<void> _attach() async {
    final files = await openFiles(
      acceptedTypeGroups: [
        XTypeGroup(
          label: widget.typesLabel,
          extensions: widget.types,
          mimeTypes: const ['image/*', 'application/*', 'text/*'],
          uniformTypeIdentifiers: const ['public.image', 'public.data'],
        ),
      ],
    );
    await _take(files);
  }

  Future<void> _take(List<XFile> files) async {
    for (final f in files) {
      if (!mounted) return;
      final ext = f.name.contains('.') ? f.name.split('.').last.toLowerCase() : '';
      if (!widget.types.contains(ext)) {
        toast('Can’t attach ${f.name}: only ${widget.typesLabel}', 'err');
        continue;
      }
      if (await f.length() > 25 * 1024 * 1024) {
        toast('Couldn’t attach ${f.name}: files up to 25 MB', 'err');
        continue;
      }
      final bytes = await f.readAsBytes();
      if (mounted) unawaited(attempt(() => widget.onAttach(f.name, bytes), before: 'Couldn’t attach ${f.name}: '));
    }
  }

  // ---- voice note: hold to talk, or tap to start and tap again to send

  Future<void> _record() async {
    if (_starting || _rec != null) return;
    final why = widget.voiceBlocked?.call();
    if (why != null) return toast(why, 'err');
    PlayerScope.read(context).stop();
    _pcm.clear();
    _levels.clear();
    setState(() {
      _starting = true;
      _finishSoon = false;
    });
    await attempt(() async {
      final stream = await _mic.start(call: false);
      if (!mounted) return _mic.stop();
      _rec = stream.listen((d) {
        if (!mounted) return;
        _pcm.add(Uint8List.fromList(d));
        var top = 0;
        final b = ByteData.sublistView(d);
        for (var i = 0; i + 1 < d.length; i += 16) {
          top = math.max(top, b.getInt16(i, Endian.little).abs());
        }
        setState(() => _levels.add(top / 32768));
        if (_seconds >= 300) unawaited(_stop(send: true));
      });
    });
    if (!mounted) return;
    setState(() => _starting = false);
    if (_finishSoon) unawaited(_stop(send: true));
  }

  void _down() {
    if (_rec != null) {
      unawaited(_stop(send: true));
      return;
    }
    _pressed = DateTime.now();
    _pressing = _hold = true;
    unawaited(_record());
  }

  void _up() {
    if (!_pressing) return;
    _pressing = false;
    if (DateTime.now().difference(_pressed).inMilliseconds < 350) return setState(() => _hold = false);
    _rec == null ? _finishSoon = true : unawaited(_stop(send: true));
  }

  Future<void> _stop({required bool send}) async {
    final rec = _rec;
    if (rec == null) return;
    setState(() => _rec = null);
    await _mic.stop();
    await rec.cancel();
    final pcm = _pcm.takeBytes();
    final seconds = pcm.length / (kMicRate * 2);
    if (!send) return;
    if (seconds < .6) return toast('That recording was too short', 'err');
    await attempt(() => widget.onVoice!(wavFromPcm(pcm), seconds), before: 'Voice note not sent: ');
  }

  // ----

  Widget _sendButton(String icon, String tip, VoidCallback? f, {bool stop = false}) {
    final p = context.pal;
    return Opacity(
      opacity: f == null ? .35 : 1,
      child: Tap(
        onTap: f,
        tip: tip,
        label: tip,
        radius: 10,
        builder: (_, _) => Container(
          width: 34,
          height: 34,
          alignment: Alignment.center,
          decoration: BoxDecoration(color: stop ? p.text : p.accent, borderRadius: BorderRadius.circular(10)),
          child: Ico(icon, color: stop ? p.bg : p.accentInk),
        ),
      ),
    );
  }

  Widget _recorder() {
    final p = context.pal;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      child: Row(
        children: [
          const Dot('red pulse', size: 9),
          const SizedBox(width: 10),
          SizedBox(
            width: 44,
            child: Text(clock(_seconds), style: mono(12.5, color: p.red)),
          ),
          const SizedBox(width: 10),
          Expanded(
            child: SizedBox(height: 34, child: CustomPaint(painter: _Wave(_levels, _levels.length, p.accent))),
          ),
          const SizedBox(width: 10),
          IconBtn('trash', 'Cancel recording', onTap: () => _stop(send: false)),
          const SizedBox(width: 10),
          if (_hold && _pressing)
            const Faint('Release to send', size: 11.5)
          else
            _sendButton('send', 'Send voice note', () => _stop(send: true)),
        ],
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal, phone = context.phone, on = _focus.hasFocus;
    final style = TextStyle(fontSize: phone ? 16 : 14.5, height: 1.5, color: p.text);
    final recording = _rec != null;
    final box = Container(
      decoration: BoxDecoration(
        color: p.panel,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: on ? p.accentLine : p.border2),
        boxShadow: [
          if (on) BoxShadow(color: p.accentSoft, spreadRadius: 3),
          BoxShadow(
            color: p.dark ? const Color(0x2E000000) : const Color(0x14463723),
            blurRadius: 24,
            offset: const Offset(0, 6),
          ),
        ],
      ),
      margin: const EdgeInsets.all(3),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (widget.chosen.isNotEmpty)
            Padding(
              padding: const EdgeInsets.fromLTRB(10, 8, 10, 0),
              child: Wrap(
                spacing: 6,
                runSpacing: 6,
                children: [
                  for (final c in widget.chosen)
                    FileTag(c.icon, c.name, size: c.size, busy: c.pending, onRemove: c.remove),
                ],
              ),
            ),
          if (recording)
            _recorder()
          else
            Padding(
              padding: const EdgeInsets.fromLTRB(14, 12, 14, 4),
              child: ConstrainedBox(
                constraints: BoxConstraints(minHeight: 30, maxHeight: MediaQuery.sizeOf(context).height * .4),
                child: TextField(
                  key: const Key('message'),
                  controller: _text,
                  focusNode: _focus,
                  minLines: 1,
                  maxLines: null,
                  textCapitalization: TextCapitalization.sentences,
                  style: style,
                  decoration: InputDecoration.collapsed(
                    hintText: widget.hint,
                    hintStyle: style.copyWith(color: p.faint),
                    hintMaxLines: 1,
                  ),
                ),
              ),
            ),
          Padding(
            padding: const EdgeInsets.fromLTRB(8, 6, 8, 8),
            child: ListenableBuilder(
              listenable: _text,
              builder: (context, _) {
                final stop = widget.canStop && !_has;
                final wait = widget.blocked || widget.chosen.any((c) => c.pending);
                return Row(
                  children: [
                    IconBtn('clip', widget.attachTip, onTap: _attach),
                    const SizedBox(width: 6),
                    if (widget.onVoice != null) ...[
                      Listener(
                        onPointerDown: (e) => e.buttons == kPrimaryButton ? _down() : null,
                        onPointerUp: (_) => _up(),
                        onPointerCancel: (_) => _up(),
                        child: Semantics(
                          button: true,
                          label: 'Record voice note',
                          onTap: () => _rec == null ? _record() : _stop(send: true),
                          child: Tooltip(
                            message: 'Voice note: hold to talk, or tap to start and tap again to send',
                            child: MouseRegion(
                              cursor: SystemMouseCursors.click,
                              child: Container(
                                width: 30,
                                height: 30,
                                alignment: Alignment.center,
                                decoration: BoxDecoration(
                                  color: recording ? p.red : null,
                                  borderRadius: BorderRadius.circular(8),
                                ),
                                child: _starting ? const Spinner() : Ico('mic', color: recording ? p.onSolid : p.muted),
                              ),
                            ),
                          ),
                        ),
                      ),
                      const SizedBox(width: 6),
                    ],
                    if (widget.onLive != null) ...[
                      Tap(
                        onTap: () {
                          if (_rec != null) unawaited(_stop(send: false));
                          widget.onLive!();
                        },
                        tip: 'Live: talk back and forth, hands-free',
                        label: 'Live call',
                        radius: 10,
                        builder: (_, _) => ExcludeSemantics(
                          child: Container(
                            height: 34,
                            padding: const EdgeInsets.fromLTRB(10, 0, 12, 0),
                            decoration: BoxDecoration(
                              color: p.accentSoft,
                              borderRadius: BorderRadius.circular(10),
                              border: Border.all(color: p.accentLine),
                            ),
                            child: Row(
                              children: [
                                Ico('phone', size: 15, color: p.accentFg),
                                const SizedBox(width: 5),
                                Text(
                                  'Live',
                                  style: TextStyle(
                                    fontSize: 12.5,
                                    height: 1.2,
                                    fontWeight: FontWeight.w600,
                                    color: p.accentFg,
                                  ),
                                ),
                              ],
                            ),
                          ),
                        ),
                      ),
                      const SizedBox(width: 6),
                    ],
                    Expanded(
                      child: Row(
                        children: [
                          if (widget.note.isNotEmpty) ...[
                            widget.noteIcon == null ? const Spinner() : Ico(widget.noteIcon!, size: 14, color: p.faint),
                            const SizedBox(width: 6),
                          ],
                          Flexible(
                            child: Text(
                              widget.note,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(fontSize: 11.5, color: p.faint),
                            ),
                          ),
                        ],
                      ),
                    ),
                    const SizedBox(width: 6),
                    if (widget.running && _has) ...[
                      NowBtn(big: true, tip: widget.nowTip, onTap: wait ? null : () => _send(now: true)),
                      const SizedBox(width: 6),
                    ],
                    stop
                        ? _sendButton('stop', widget.stopTip, widget.onStop, stop: true)
                        : _sendButton(
                            'send',
                            widget.running ? 'Queue message (Enter)' : 'Send (Enter)',
                            wait || !_has ? null : _send,
                          ),
                  ],
                );
              },
            ),
          ),
        ],
      ),
    );
    return box;
  }
}

/// Like the web page: a file dropped anywhere on an open chat view goes to its composer.
class ChatDrop extends StatefulWidget {
  const ChatDrop({super.key, required this.child});
  final Widget child;

  @override
  State<ChatDrop> createState() => _ChatDropState();
}

class _ChatDropState extends State<ChatDrop> {
  _ComposerState? composer;
  bool _over = false;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, types = composer?.widget.typesLabel;
    return DropTarget(
      onDragEntered: (_) => setState(() => _over = true),
      onDragExited: (_) => setState(() => _over = false),
      onDragDone: (d) {
        setState(() => _over = false);
        final to = composer;
        if (to == null) return toast('Open a chat to attach files');
        unawaited(to._take(d.files));
      },
      child: Stack(
        fit: StackFit.passthrough,
        children: [
          widget.child,
          if (_over)
            Positioned.fill(
              child: IgnorePointer(
                child: ColoredBox(
                  color: p.bg.withValues(alpha: .72),
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: CustomPaint(
                      painter: _DropBox(p.accent, p.accentSoft),
                      child: Column(
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Ico('clip', size: 56, color: p.accentFg),
                          const SizedBox(height: 8),
                          Text(
                            'Drop to attach',
                            style: TextStyle(fontSize: 24, fontWeight: FontWeight.w700, color: p.text),
                          ),
                          const SizedBox(height: 8),
                          Text(
                            types == null
                                ? 'Open a chat to attach files'
                                : '${types[0].toUpperCase()}${types.substring(1)}',
                            textAlign: TextAlign.center,
                            style: TextStyle(fontSize: 13, color: p.accentFg),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

/// The dashed frame of the web page's `.drop-box`.
class _DropBox extends CustomPainter {
  _DropBox(this.line, this.fill);
  final Color line, fill;

  @override
  void paint(Canvas canvas, Size size) {
    final box = RRect.fromRectAndRadius((Offset.zero & size).deflate(1.5), const Radius.circular(20));
    canvas.drawRRect(box, Paint()..color = fill);
    final pen = Paint()
      ..color = line
      ..style = PaintingStyle.stroke
      ..strokeWidth = 3;
    for (final m in (Path()..addRRect(box)).computeMetrics()) {
      for (var at = 0.0; at < m.length; at += 15) {
        canvas.drawPath(m.extractPath(at, at + 9), pen);
      }
    }
  }

  @override
  bool shouldRepaint(_DropBox old) => old.line != line || old.fill != fill;
}

class _Wave extends CustomPainter {
  _Wave(this.levels, this.n, this.color);
  final List<double> levels;
  final int n;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final fit = size.width ~/ 5, paint = Paint()..color = color;
    final show = levels.length > fit ? levels.sublist(levels.length - fit) : levels;
    for (final (i, v) in show.indexed) {
      final h = (v * size.height * 1.8).clamp(2.0, size.height);
      canvas.drawRect(Rect.fromLTWH(size.width - (show.length - i) * 5, (size.height - h) / 2, 3, h), paint);
    }
  }

  @override
  bool shouldRepaint(_Wave old) => old.n != n || old.color != color;
}
