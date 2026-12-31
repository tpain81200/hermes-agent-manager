/// Dialogs, short messages, menus and the command palette of the web app.
library;

import 'dart:async';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import 'bottom.dart';
import 'kit.dart';
import 'parts.dart';

// ------------------------------------------------------------------------------------------ short messages

class _Toast {
  _Toast(this.text, this.kind);
  final String text, kind;
  Timer? timer;
}

final _toasts = ValueNotifier<List<_Toast>>(const []);

/// [kind] is '', 'ok' or 'err'.
void toast(String text, [String kind = '']) {
  final t = _Toast(text, kind);
  t.timer = Timer(Duration(milliseconds: kind == 'err' ? 6000 : 3200), () => _close(t));
  _toasts.value = [..._toasts.value, t];
}

/// For tests and on sign-out.
void clearToasts() {
  clearNews();
  for (final t in [..._toasts.value]) {
    _close(t);
  }
}

void _close(_Toast t) {
  t.timer?.cancel();
  _toasts.value = [
    for (final x in _toasts.value)
      if (!identical(x, t)) x,
  ];
}

/// Lies over the whole app.
class ToastLayer extends StatelessWidget {
  const ToastLayer({super.key});

  @override
  Widget build(BuildContext context) {
    final p = context.pal, phone = MediaQuery.sizeOf(context).width <= 760;
    Widget one(_Toast t) => Semantics(
      liveRegion: true,
      child: GestureDetector(
        onTap: () => _close(t),
        child: Container(
          margin: const EdgeInsets.only(top: 8),
          constraints: const BoxConstraints(minWidth: 240, maxWidth: 420),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          decoration: BoxDecoration(
            color: p.panel2,
            borderRadius: BorderRadius.circular(11),
            border: Border.all(
              color: switch (t.kind) {
                'err' => p.red.withValues(alpha: .5),
                'ok' => p.green.withValues(alpha: .45),
                _ => p.border2,
              },
            ),
            boxShadow: [BoxShadow(color: p.shadow, blurRadius: 30, offset: const Offset(0, 10))],
          ),
          child: DefaultTextStyle(
            style: TextStyle(fontSize: 13, height: 1.5, color: p.text),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Ico(switch (t.kind) {
                  'err' => 'alert',
                  'ok' => 'check',
                  _ => 'info',
                }),
                const SizedBox(width: 10),
                Flexible(child: Text(t.text)),
              ],
            ),
          ),
        ),
      ),
    );
    return ValueListenableBuilder(
      valueListenable: _toasts,
      builder: (context, list, _) => AboveControls(
        level: 2,
        child: SafeArea(
          child: Align(
            alignment: phone ? Alignment.bottomCenter : Alignment.bottomRight,
            child: Padding(
              padding: phone ? const EdgeInsets.fromLTRB(10, 10, 10, 8) : const EdgeInsets.fromLTRB(16, 16, 16, 12),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: phone ? CrossAxisAlignment.center : CrossAxisAlignment.end,
                children: [
                  for (final t in list) one(t),
                  if (list.isNotEmpty) const SizedBox(height: 8),
                  const NewsCard(),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

// ------------------------------------------------------------------------------------------ dialogs

Future<T?> showBox<T>(BuildContext context, WidgetBuilder box, {double width = 560}) {
  final p = context.pal;
  return showGeneralDialog<T>(
    context: context,
    barrierColor: p.scrim,
    barrierDismissible: true,
    barrierLabel: 'Close',
    transitionDuration: const Duration(milliseconds: 140),
    transitionBuilder: (_, a, _, child) => FadeTransition(opacity: a, child: child),
    pageBuilder: (context, _, _) {
      final size = MediaQuery.sizeOf(context), side = context.phone ? 10.0 : 16.0;
      final keys = MediaQuery.viewInsetsOf(context).bottom;
      return SafeArea(
        child: Align(
          alignment: Alignment.topCenter,
          child: Padding(
            padding: EdgeInsets.fromLTRB(side, size.height * (context.phone ? .06 : .12), side, side + keys),
            child: ConstrainedBox(
              constraints: BoxConstraints(maxWidth: width, maxHeight: size.height * .8),
              child: Material(
                color: p.panel,
                clipBehavior: Clip.antiAlias,
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(16),
                  side: BorderSide(color: p.border2),
                ),
                child: DefaultTextStyle(
                  style: TextStyle(fontSize: 13.5, height: 1.5, color: p.text2),
                  child: Builder(builder: box),
                ),
              ),
            ),
          ),
        ),
      );
    },
  );
}

class DialogFrame extends StatelessWidget {
  const DialogFrame({
    super.key,
    required this.title,
    this.icon,
    required this.body,
    this.buttons = const [],
    this.onClose,
  });
  final String title;
  final String? icon;
  final Widget body;
  final List<Widget> buttons;

  /// Shows a cross in the head.
  final VoidCallback? onClose;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(18, 16, 18, 6),
          child: Row(
            children: [
              if (icon != null) ...[Ico(icon!, color: p.text), const SizedBox(width: 10)],
              Expanded(
                child: Text(
                  title,
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: p.text),
                ),
              ),
              if (onClose != null) IconBtn('x', 'Close', onTap: onClose),
            ],
          ),
        ),
        Flexible(
          child: SingleChildScrollView(padding: const EdgeInsets.fromLTRB(18, 6, 18, 14), child: body),
        ),
        if (buttons.isNotEmpty)
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
            decoration: BoxDecoration(
              color: p.panel2,
              border: Border(top: BorderSide(color: p.border)),
            ),
            child: Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [for (final b in buttons) Padding(padding: const EdgeInsets.only(left: 8), child: b)],
            ),
          ),
      ],
    );
  }
}

/// Null when not confirmed; otherwise what was typed, or ''.
Future<String?> confirmTyped(
  BuildContext context, {
  required String title,
  String? text,
  Widget? body,
  String yes = 'Confirm',
  bool danger = false,
  bool wide = false,
  List<String> require = const [],
  String? icon,
}) => showBox<String>(
  context,
  width: wide ? 860 : 560,
  (_) => _Confirm(title: title, text: text, body: body, yes: yes, danger: danger, require: require, icon: icon),
);

Future<bool> confirm(
  BuildContext context, {
  required String title,
  String? text,
  Widget? body,
  String yes = 'Confirm',
  bool danger = false,
  bool wide = false,
  List<String> require = const [],
  String? icon,
}) async =>
    await confirmTyped(
      context,
      title: title,
      text: text,
      body: body,
      yes: yes,
      danger: danger,
      wide: wide,
      require: require,
      icon: icon,
    ) !=
    null;

class _Confirm extends StatefulWidget {
  const _Confirm({
    required this.title,
    this.text,
    this.body,
    required this.yes,
    required this.danger,
    required this.require,
    this.icon,
  });
  final String title, yes;
  final String? text, icon;
  final Widget? body;
  final bool danger;
  final List<String> require;

  @override
  State<_Confirm> createState() => _ConfirmState();
}

class _ConfirmState extends State<_Confirm> {
  final _typed = TextEditingController();

  @override
  void dispose() {
    _typed.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final ok = widget.require.isEmpty || widget.require.contains(_typed.text.trim());
    return DialogFrame(
      title: widget.title,
      icon: widget.icon,
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (widget.text != null) Padding(padding: const EdgeInsets.only(bottom: 6), child: Text(widget.text!)),
          ?widget.body,
          if (widget.require.isNotEmpty) ...[
            const SizedBox(height: 10),
            Field(
              controller: _typed,
              autofocus: true,
              label: 'Confirmation text',
              hint: 'Type ${widget.require.map((r) => '“$r”').join(' or ')} to confirm',
              onChanged: (_) => setState(() {}),
            ),
          ],
        ],
      ),
      buttons: [
        Btn('Cancel', kind: Kind.ghost, onTap: () => Navigator.pop(context)),
        Btn(
          widget.yes,
          kind: widget.danger ? Kind.solidDanger : Kind.primary,
          onTap: ok ? () => Navigator.pop(context, _typed.text.trim()) : null,
        ),
      ],
    );
  }
}

typedef Ask = ({String name, String label, String hint, String help, String value});

Future<Map<String, String>?> ask(
  BuildContext context, {
  required String title,
  required List<Ask> fields,
  String yes = 'Create',
}) => showBox<Map<String, String>>(context, (_) => _AskBox(title, fields, yes));

class _AskBox extends StatefulWidget {
  const _AskBox(this.title, this.fields, this.yes);
  final String title, yes;
  final List<Ask> fields;

  @override
  State<_AskBox> createState() => _AskBoxState();
}

class _AskBoxState extends State<_AskBox> {
  late final _values = {for (final f in widget.fields) f.name: TextEditingController(text: f.value)};

  @override
  void dispose() {
    for (final c in _values.values) {
      c.dispose();
    }
    super.dispose();
  }

  void _done() => Navigator.pop(context, {for (final e in _values.entries) e.key: e.value.text});

  @override
  Widget build(BuildContext context) => DialogFrame(
    title: widget.title,
    body: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final (i, f) in widget.fields.indexed)
          Labeled(
            f.label,
            Field(
              controller: _values[f.name]!,
              label: f.label,
              hint: f.hint,
              autofocus: i == 0,
              onSubmitted: (_) => _done(),
            ),
            help: f.help.isEmpty ? null : f.help,
          ),
      ],
    ),
    buttons: [
      Btn('Cancel', kind: Kind.ghost, onTap: () => Navigator.pop(context)),
      Btn(widget.yes, kind: Kind.primary, onTap: _done),
    ],
  );
}

// ------------------------------------------------------------------------------------------ side panel, menu

Future<void> showDrawer(
  BuildContext context, {
  required String title,
  required String icon,
  required WidgetBuilder body,
}) {
  final p = context.pal;
  return showGeneralDialog<void>(
    context: context,
    barrierColor: Colors.transparent,
    barrierDismissible: true,
    barrierLabel: 'Close',
    transitionDuration: const Duration(milliseconds: 180),
    transitionBuilder: (_, a, _, child) => SlideTransition(
      position: Tween(begin: const Offset(.06, 0), end: Offset.zero).animate(a),
      child: FadeTransition(opacity: a, child: child),
    ),
    pageBuilder: (context, _, _) => Align(
      alignment: Alignment.centerRight,
      child: Container(
        width: context.phone ? double.infinity : 460,
        decoration: BoxDecoration(
          color: p.bg2,
          border: Border(left: BorderSide(color: p.border2)),
          boxShadow: [BoxShadow(color: p.shadow, blurRadius: 30)],
        ),
        child: Material(
          type: MaterialType.transparency,
          child: SafeArea(
            child: DefaultTextStyle(
              style: TextStyle(fontSize: context.phone ? 15 : 14, height: 1.5, color: p.text),
              child: Column(
                children: [
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                    decoration: BoxDecoration(
                      border: Border(bottom: BorderSide(color: p.border)),
                    ),
                    child: Row(
                      children: [
                        Ico(icon),
                        const SizedBox(width: 10),
                        Expanded(
                          child: Text(title, style: const TextStyle(fontWeight: FontWeight.w700)),
                        ),
                        IconBtn('x', 'Close', onTap: () => Navigator.pop(context)),
                      ],
                    ),
                  ),
                  Expanded(child: Builder(builder: body)),
                ],
              ),
            ),
          ),
        ),
      ),
    ),
  );
}

/// A small menu under a button. Entries: icon, label, action (null: greyed out).
Future<void> showActions(BuildContext anchor, List<(String, String, VoidCallback?)> entries) async {
  final p = anchor.pal;
  final box = anchor.findRenderObject()! as RenderBox;
  final over = Overlay.of(anchor).context.findRenderObject()! as RenderBox;
  final at = box.localToGlobal(Offset(box.size.width, box.size.height + 4), ancestor: over);
  final i = await showMenu<int>(
    context: anchor,
    color: p.bg2,
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.circular(10),
      side: BorderSide(color: p.border2),
    ),
    position: RelativeRect.fromLTRB(at.dx - 220, at.dy, over.size.width - at.dx, 0),
    constraints: const BoxConstraints(minWidth: 220),
    items: [
      for (final (i, e) in entries.indexed)
        PopupMenuItem(
          value: i,
          enabled: e.$3 != null,
          height: 38,
          child: Opacity(
            opacity: e.$3 == null ? .45 : 1,
            child: Row(
              children: [
                Ico(e.$1, color: p.text),
                const SizedBox(width: 9),
                Flexible(
                  child: Text(e.$2, style: TextStyle(fontSize: 13, color: p.text)),
                ),
              ],
            ),
          ),
        ),
    ],
  );
  if (i != null) entries[i].$3?.call();
}

// ------------------------------------------------------------------------------------------ command palette

class PaletteItem {
  const PaletteItem(this.group, this.icon, this.title, this.sub, this.run, {this.keywords = ''});
  final String group, icon, title, sub, keywords;
  final VoidCallback run;
}

int fuzzy(String query, String text) {
  final q = query.toLowerCase(), t = text.toLowerCase();
  if (q.isEmpty) return 1;
  final i = t.indexOf(q);
  if (i >= 0) return 100 - (i < 50 ? i : 50) + (i == 0 ? 30 : 0);
  var at = 0, score = 0, first = -1;
  for (final ch in q.split('')) {
    final f = t.indexOf(ch, at);
    if (f < 0) return 0;
    if (first < 0) first = f;
    score += f == at ? 3 : 1;
    at = f + 1;
  }
  return at - first > q.length * 2 + 2 ? 0 : score;
}

bool _paletteOpen = false;

Future<void> openPalette(BuildContext context, List<PaletteItem> first, Future<List<PaletteItem>> more) async {
  if (_paletteOpen) return;
  _paletteOpen = true;
  try {
    (await showBox<PaletteItem>(context, (_) => _Palette(first, more), width: 640))?.run();
  } finally {
    _paletteOpen = false;
  }
}

class _Palette extends StatefulWidget {
  const _Palette(this.first, this.more);
  final List<PaletteItem> first;
  final Future<List<PaletteItem>> more;

  @override
  State<_Palette> createState() => _PaletteState();
}

class _PaletteState extends State<_Palette> {
  late List<PaletteItem> _items = widget.first;
  final _q = TextEditingController();
  final _on = GlobalKey();
  int _sel = 0;

  @override
  void initState() {
    super.initState();
    unawaited(
      widget.more.then((m) {
        if (mounted) setState(() => _items = [..._items, ...m]);
      }),
    );
  }

  @override
  void dispose() {
    _q.dispose();
    super.dispose();
  }

  List<PaletteItem> get _shown {
    final q = _q.text.trim();
    if (q.isEmpty) return _items.take(60).toList();
    final hits = <(PaletteItem, int, int)>[];
    for (final (i, it) in _items.indexed) {
      final a = fuzzy(q, it.title) * 2, b = fuzzy(q, '${it.sub} ${it.keywords}');
      if (a > 0 || b > 0) hits.add((it, a > b ? a : b, i));
    }
    hits.sort((x, y) => y.$2 != x.$2 ? y.$2 - x.$2 : x.$3 - y.$3);
    final groups = <String, List<PaletteItem>>{};
    for (final h in hits.take(60)) {
      groups.putIfAbsent(h.$1.group, () => []).add(h.$1);
    }
    return groups.values.expand((g) => g).toList();
  }

  void _move(int d, int n) {
    if (n == 0) return;
    setState(() => _sel = (_sel + d).clamp(0, n - 1));
    WidgetsBinding.instance.addPostFrameCallback((_) {
      final c = _on.currentContext;
      if (c != null) unawaited(Scrollable.ensureVisible(c, alignment: .5));
    });
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal, shown = _shown;
    if (_sel >= shown.length) _sel = shown.isEmpty ? 0 : shown.length - 1;
    Widget row(int i, PaletteItem it) => Tap(
      key: i == _sel ? _on : null,
      onTap: () => Navigator.pop(context, it),
      selected: i == _sel,
      radius: 9,
      builder: (context, hover) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 9),
        decoration: BoxDecoration(
          color: i == _sel
              ? p.active
              : hover
              ? p.hover
              : null,
          borderRadius: BorderRadius.circular(9),
        ),
        child: Row(
          children: [
            Ico(it.icon),
            const SizedBox(width: 10),
            Expanded(child: Text(it.title, maxLines: 1, overflow: TextOverflow.ellipsis)),
            if (it.sub.isNotEmpty)
              Flexible(
                child: Text(
                  it.sub,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(fontSize: 11.5, color: p.faint),
                ),
              ),
          ],
        ),
      ),
    );
    return CallbackShortcuts(
      bindings: {
        const SingleActivator(LogicalKeyboardKey.arrowDown): () => _move(1, shown.length),
        const SingleActivator(LogicalKeyboardKey.arrowUp): () => _move(-1, shown.length),
      },
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            decoration: BoxDecoration(
              border: Border(bottom: BorderSide(color: p.border)),
            ),
            child: Row(
              children: [
                const Ico('search'),
                const SizedBox(width: 10),
                Expanded(
                  child: TextField(
                    controller: _q,
                    autofocus: true,
                    onChanged: (_) => setState(() => _sel = 0),
                    onSubmitted: (_) => shown.isEmpty ? null : Navigator.pop(context, shown[_sel]),
                    style: TextStyle(fontSize: 15, color: p.text),
                    decoration: InputDecoration.collapsed(
                      hintText: 'Jump to a conversation, session, page or skill…',
                      hintStyle: TextStyle(fontSize: 15, color: p.faint),
                    ),
                  ),
                ),
                const Kbd('esc'),
              ],
            ),
          ),
          Flexible(
            child: SingleChildScrollView(
              padding: const EdgeInsets.all(6),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (shown.isEmpty)
                    Padding(
                      padding: const EdgeInsets.all(28),
                      child: Text(
                        'Nothing matches.',
                        textAlign: TextAlign.center,
                        style: TextStyle(color: p.muted),
                      ),
                    ),
                  for (final (i, it) in shown.indexed) ...[
                    if (i == 0 || shown[i - 1].group != it.group)
                      Padding(
                        padding: const EdgeInsets.fromLTRB(10, 10, 10, 4),
                        child: Text(
                          it.group.toUpperCase(),
                          style: TextStyle(
                            fontSize: 11,
                            letterSpacing: .88,
                            fontWeight: FontWeight.w600,
                            color: p.faint,
                          ),
                        ),
                      ),
                    row(i, it),
                  ],
                ],
              ),
            ),
          ),
          Container(
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 8),
            decoration: BoxDecoration(
              border: Border(top: BorderSide(color: p.border)),
            ),
            child: DefaultTextStyle.merge(
              style: TextStyle(fontSize: 11.5, color: p.faint),
              child: const Row(children: [Kbd('↑↓'), Text(' navigate'), SizedBox(width: 14), Kbd('↵'), Text(' open')]),
            ),
          ),
        ],
      ),
    );
  }
}
