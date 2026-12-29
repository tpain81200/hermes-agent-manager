/// The small building blocks of the web app's design system, measure for measure.
library;

import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_svg/flutter_svg.dart';
import 'package:material_ui/material_ui.dart';

import 'icon_paths.dart';
import 'pal.dart';

export 'pal.dart';

class Ico extends StatelessWidget {
  const Ico(this.name, {super.key, this.size = 18, this.color});
  final String name;
  final double size;
  final Color? color;

  static final _made = <String, String>{};
  static String _svg(String n) => _made[n] ??=
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
      'fill="none" stroke="#000" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
      '${(iconPaths[n] ?? iconPaths['info']!).replaceAll('currentColor', '#000')}</svg>';

  @override
  Widget build(BuildContext context) => ExcludeSemantics(
    child: SvgPicture.string(
      _svg(name),
      width: size,
      height: size,
      colorFilter: ColorFilter.mode(
        color ?? DefaultTextStyle.of(context).style.color ?? context.pal.text,
        BlendMode.srcIn,
      ),
    ),
  );
}

/// A tap target that knows when the mouse is over it; the look comes from [builder].
class Tap extends StatefulWidget {
  const Tap({
    super.key,
    required this.onTap,
    required this.builder,
    this.label,
    this.tip,
    this.selected,
    this.radius = 8,
  });
  final VoidCallback? onTap;
  final Widget Function(BuildContext, bool hover) builder;
  final String? label, tip;
  final bool? selected;
  final double radius;

  @override
  State<Tap> createState() => _TapState();
}

class _TapState extends State<Tap> {
  bool _hover = false, _focus = false;

  @override
  Widget build(BuildContext context) {
    final on = widget.onTap != null;
    final look = widget.builder(context, _hover && on);
    final w = Semantics(
      button: true,
      enabled: on,
      label: widget.label,
      selected: widget.selected,
      child: FocusableActionDetector(
        enabled: on,
        mouseCursor: on ? SystemMouseCursors.click : SystemMouseCursors.basic,
        onShowHoverHighlight: (v) => setState(() => _hover = v),
        onShowFocusHighlight: (v) => setState(() => _focus = v),
        actions: {
          ActivateIntent: CallbackAction<ActivateIntent>(
            onInvoke: (_) {
              widget.onTap?.call();
              return null;
            },
          ),
        },
        child: GestureDetector(
          behavior: HitTestBehavior.opaque,
          onTap: widget.onTap,
          child: DecoratedBox(
            position: DecorationPosition.foreground,
            decoration: _focus
                ? BoxDecoration(
                    borderRadius: BorderRadius.circular(widget.radius),
                    border: Border.all(color: context.pal.accent, width: 2),
                  )
                : const BoxDecoration(),
            child: look,
          ),
        ),
      ),
    );
    final tip = widget.tip;
    return tip == null || tip.isEmpty ? w : Tooltip(message: tip, excludeFromSemantics: true, child: w);
  }
}

enum Kind { plain, primary, danger, solidDanger, ghost }

class Btn extends StatelessWidget {
  const Btn(
    this.text, {
    super.key,
    this.icon,
    this.onTap,
    this.kind = Kind.plain,
    this.sm = false,
    this.tip,
    this.trailing,
    this.height,
  });
  final String? text, icon, tip;
  final VoidCallback? onTap;
  final Kind kind;
  final bool sm;
  final Widget? trailing;
  final double? height;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Opacity(
      opacity: onTap == null ? .5 : 1,
      child: Tap(
        onTap: onTap,
        tip: tip,
        label: text == null ? tip : null,
        builder: (context, hover) {
          final (Color bg, Color line, Color fg) = switch (kind) {
            Kind.plain => (hover ? p.hover : p.panel, p.border2, p.text),
            Kind.primary => (hover ? Color.lerp(p.accent, Colors.white, .08)! : p.accent, p.accent, p.accentInk),
            Kind.danger => (hover ? p.hover : p.red.withValues(alpha: .06), p.red.withValues(alpha: .4), p.red),
            Kind.solidDanger => (p.red, p.red, p.onSolid),
            Kind.ghost => (hover ? p.hover : Colors.transparent, Colors.transparent, hover ? p.text : p.muted),
          };
          return Container(
            height: height ?? (sm ? 26 : 32),
            padding: EdgeInsets.symmetric(horizontal: sm ? 9 : 12),
            decoration: BoxDecoration(
              color: bg,
              borderRadius: BorderRadius.circular(sm ? 7 : 8),
              border: Border.all(color: line),
            ),
            child: DefaultTextStyle.merge(
              style: TextStyle(color: fg, fontSize: sm ? 12 : 13, fontWeight: FontWeight.w600, height: 1.2),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  if (icon != null) Ico(icon!, color: fg),
                  if (icon != null && text != null) const SizedBox(width: 7),
                  if (text != null)
                    Flexible(child: Text(text!, maxLines: 1, softWrap: false, overflow: TextOverflow.ellipsis)),
                  if (trailing != null) ...[const SizedBox(width: 7), trailing!],
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}

class IconBtn extends StatelessWidget {
  const IconBtn(this.icon, this.label, {super.key, this.onTap, this.sm = false, this.on = false, this.color});
  final String icon, label;
  final VoidCallback? onTap;
  final bool sm, on;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final s = sm ? 24.0 : 30.0;
    return Opacity(
      opacity: onTap == null ? .5 : 1,
      child: Tap(
        onTap: onTap,
        tip: label,
        label: label,
        builder: (context, hover) => Container(
          width: s,
          height: s,
          alignment: Alignment.center,
          decoration: BoxDecoration(color: hover ? p.hover : null, borderRadius: BorderRadius.circular(sm ? 6 : 8)),
          child: Ico(
            icon,
            size: sm ? 14 : 18,
            color:
                color ??
                (on
                    ? p.accentFg
                    : hover
                    ? p.text
                    : p.muted),
          ),
        ),
      ),
    );
  }
}

class CopyBtn extends StatefulWidget {
  const CopyBtn(this.text, {super.key, this.label = 'Copy', this.button = false});
  final String Function() text;
  final String label;
  final bool button;

  @override
  State<CopyBtn> createState() => _CopyBtnState();
}

class _CopyBtnState extends State<CopyBtn> {
  Timer? _done;

  @override
  void dispose() {
    _done?.cancel();
    super.dispose();
  }

  Future<void> _copy() async {
    await Clipboard.setData(ClipboardData(text: widget.text()));
    if (!mounted) return;
    _done?.cancel();
    setState(() => _done = Timer(const Duration(milliseconds: 1200), () => setState(() => _done = null)));
  }

  @override
  Widget build(BuildContext context) => widget.button
      ? Btn(null, icon: _done == null ? 'copy' : 'check', tip: widget.label, onTap: _copy, sm: true)
      : IconBtn(_done == null ? 'copy' : 'check', widget.label, sm: true, on: _done != null, onTap: _copy);
}

/// A status dot. The tone is named like in the web app: "green", "accent pulse", …
class Dot extends StatefulWidget {
  const Dot(this.tone, {super.key, this.size = 8});
  final String tone;
  final double size;

  @override
  State<Dot> createState() => _DotState();
}

class _DotState extends State<Dot> with SingleTickerProviderStateMixin {
  late final _a = AnimationController(vsync: this, duration: const Duration(milliseconds: 800));

  void _sync() {
    if (widget.tone.contains('pulse') && !MediaQuery.disableAnimationsOf(context)) {
      if (!_a.isAnimating) unawaited(_a.repeat(reverse: true));
    } else {
      _a
        ..stop()
        ..value = 0;
    }
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    _sync();
  }

  @override
  void didUpdateWidget(Dot old) {
    super.didUpdateWidget(old);
    _sync();
  }

  @override
  void dispose() {
    _a.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final tone = widget.tone.split(' ').first;
    final c = p.tone(tone) ?? p.grey;
    return FadeTransition(
      opacity: Tween(begin: 1.0, end: .35).animate(_a),
      child: Container(
        width: widget.size,
        height: widget.size,
        decoration: BoxDecoration(
          color: c,
          shape: BoxShape.circle,
          boxShadow: tone == 'grey' ? null : [BoxShadow(color: c.withValues(alpha: .15), spreadRadius: 3)],
        ),
      ),
    );
  }
}

class Spinner extends StatelessWidget {
  const Spinner({super.key, this.size = 12});
  final double size;

  @override
  Widget build(BuildContext context) => SizedBox.square(
    dimension: size,
    child: CircularProgressIndicator(strokeWidth: 2, color: context.pal.accent, backgroundColor: context.pal.border2),
  );
}

/// Three hopping dots: the agent works.
class Typing extends StatefulWidget {
  const Typing({super.key});

  @override
  State<Typing> createState() => _TypingState();
}

class _TypingState extends State<Typing> with SingleTickerProviderStateMixin {
  late final _a = AnimationController(vsync: this, duration: const Duration(milliseconds: 1200));

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    MediaQuery.disableAnimationsOf(context) ? _a.stop() : unawaited(_a.repeat());
  }

  @override
  void dispose() {
    _a.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => Semantics(
    label: 'Working',
    child: Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: AnimatedBuilder(
        animation: _a,
        builder: (context, _) => Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            for (var i = 0; i < 3; i++)
              () {
                final t = (_a.value - i * .125) % 1;
                final up = t < .4
                    ? t / .4
                    : t < .8
                    ? 2 - t / .4
                    : 0.0;
                return Transform.translate(
                  offset: Offset(0, -4 * up),
                  child: Container(
                    width: 6,
                    height: 6,
                    margin: const EdgeInsets.only(right: 4),
                    decoration: BoxDecoration(
                      color: context.pal.muted.withValues(alpha: .4 + .6 * up),
                      shape: BoxShape.circle,
                    ),
                  ),
                );
              }(),
          ],
        ),
      ),
    ),
  );
}

class Tag extends StatelessWidget {
  const Tag(
    this.text, {
    super.key,
    this.tone,
    this.fixed = false,
    this.keepCase = false,
    this.dot,
    this.icon,
    this.onTap,
    this.tip,
  });
  final String text;
  final String? tone, dot, icon, tip;
  final bool fixed, keepCase;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final c = p.tone(tone);
    final accent = tone == 'accent';
    final fg = c == null
        ? p.muted
        : accent
        ? p.accentFg
        : tone == 'chatapp'
        ? p.chatapp
        : c;
    final body = Container(
      height: 18,
      padding: const EdgeInsets.symmetric(horizontal: 6),
      decoration: BoxDecoration(
        color: c == null
            ? p.panel2
            : accent
            ? p.accentSoft
            : c.withValues(alpha: .08),
        border: Border.all(
          color: c == null
              ? p.border
              : accent
              ? p.accentLine
              : c.withValues(alpha: .33),
        ),
        borderRadius: BorderRadius.circular(5),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          if (dot != null) ...[Dot(dot!, size: 7), const SizedBox(width: 6)],
          if (icon != null) ...[Ico(icon!, size: 13, color: fg), const SizedBox(width: 4)],
          Flexible(
            child: Text(
              fixed || keepCase ? text : text.toLowerCase(),
              style: fixed
                  ? mono(11.5, color: fg, height: 1.2, weight: FontWeight.w500)
                  : TextStyle(fontSize: 10.5, fontWeight: FontWeight.w600, letterSpacing: .2, color: fg, height: 1.2),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
          ),
        ],
      ),
    );
    if (onTap != null) return Tap(onTap: onTap, tip: tip, builder: (_, _) => body);
    return tip == null ? body : Tooltip(message: tip!, child: body);
  }
}

String initials(String label) {
  final w = label.trim().split(RegExp(r'\s+')).where((x) => x.isNotEmpty);
  return w.isEmpty ? '?' : w.map((x) => x.characters.first).take(2).join().toUpperCase();
}

class Avatar extends StatelessWidget {
  const Avatar(this.index, this.label, {super.key, this.sm = false, this.dot, this.text, this.picture});

  /// The agent's own picture, instead of its initials.
  final Uint8List? picture;

  /// The agent's place in the list: a steady colour per agent.
  final int index;
  final String label;
  final bool sm;
  final String? dot, text;

  /// The same colour outside the app, in the share sheet.
  static Color colorOf(int index) => _colors[(index < 0 ? 0 : index) % _colors.length].last;

  static const _colors = [
    [Color(0xFFF2B8A1), Color(0xFFD97757)],
    [Color(0xFFCFE3C2), Color(0xFF7AA65F)],
    [Color(0xFFF3DCA0), Color(0xFFD9A13A)],
    [Color(0xFFE3D8F3), Color(0xFF9F7FD1)],
    [Color(0xFFDDD9CD), Color(0xFF8F8B7F)],
  ];

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return ExcludeSemantics(
      child: SizedBox.square(
        dimension: sm ? 26 : 34,
        child: Stack(
          clipBehavior: Clip.none,
          children: [
            Container(
              alignment: Alignment.center,
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                  colors: _colors[(index < 0 ? 0 : index) % _colors.length],
                ),
                borderRadius: BorderRadius.circular(sm ? 8 : 10),
                border: Border.all(color: const Color(0x26FFFFFF)),
              ),
              child: Text(
                text ?? initials(label),
                style: TextStyle(fontSize: sm ? 11 : 13, fontWeight: FontWeight.w700, color: p.avInk, height: 1),
              ),
            ),
            if (picture != null)
              Positioned.fill(
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(sm ? 8 : 10),
                  child: Image.memory(
                    picture!,
                    fit: BoxFit.cover,
                    gaplessPlayback: true,
                    errorBuilder: (_, _, _) => const SizedBox(),
                  ),
                ),
              ),
            if (dot != null)
              Positioned(
                right: -2,
                bottom: -2,
                child: Container(
                  padding: const EdgeInsets.all(2),
                  decoration: BoxDecoration(color: p.bg2, shape: BoxShape.circle),
                  child: Dot(dot!, size: 7),
                ),
              ),
          ],
        ),
      ),
    );
  }
}

class Kbd extends StatelessWidget {
  const Kbd(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      padding: const EdgeInsets.fromLTRB(5, 3, 5, 4),
      decoration: BoxDecoration(
        color: p.panel,
        borderRadius: BorderRadius.circular(5),
        border: Border.all(color: p.border2),
      ),
      child: Text(text, style: mono(11, color: p.muted, height: 1)),
    );
  }
}

class ChipBtn extends StatelessWidget {
  const ChipBtn(this.text, {super.key, this.icon, this.on = false, this.onTap, this.tip});
  final String text;
  final String? icon, tip;
  final bool on;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Tap(
      onTap: onTap,
      tip: tip,
      selected: on,
      radius: 99,
      builder: (context, hover) {
        final fg = on
            ? p.accentFg
            : hover
            ? p.text
            : p.muted;
        return Container(
          height: 24,
          padding: const EdgeInsets.symmetric(horizontal: 9),
          decoration: BoxDecoration(
            color: on ? p.accentSoft : null,
            borderRadius: BorderRadius.circular(99),
            border: Border.all(
              color: on
                  ? p.accentLine
                  : hover
                  ? p.border2
                  : p.border,
            ),
          ),
          child: Row(
            mainAxisSize: MainAxisSize.min,
            children: [
              if (icon != null) ...[Ico(icon!, color: fg), const SizedBox(width: 6)],
              Text(text, style: TextStyle(fontSize: 12, color: fg, height: 1.2)),
            ],
          ),
        );
      },
    );
  }
}

/// A drop-down, round like a chip or square like an input.
class Select<T> extends StatelessWidget {
  const Select({
    super.key,
    required this.value,
    required this.options,
    required this.onChanged,
    this.chip = false,
    this.sm = false,
    this.label,
    this.width,
  });
  final T value;
  final List<(T, String)> options;
  final ValueChanged<T>? onChanged;
  final bool chip, sm;
  final String? label;
  final double? width;

  Future<void> _open(BuildContext context) async {
    final p = context.pal;
    final box = context.findRenderObject()! as RenderBox;
    final over = Overlay.of(context).context.findRenderObject()! as RenderBox;
    final at = box.localToGlobal(Offset(0, box.size.height + 4), ancestor: over);
    final v = await showMenu<(T,)>(
      context: context,
      color: p.panel,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(10),
        side: BorderSide(color: p.border2),
      ),
      position: RelativeRect.fromLTRB(at.dx, at.dy, over.size.width - at.dx - box.size.width, 0),
      constraints: BoxConstraints(minWidth: box.size.width, maxWidth: 420, maxHeight: 420),
      items: [
        for (final o in options)
          PopupMenuItem(
            value: (o.$1,),
            height: 34,
            child: Text(o.$2, style: TextStyle(fontSize: 13, color: o.$1 == value ? p.accentFg : p.text)),
          ),
      ],
    );
    if (v != null && v.$1 != value) onChanged!(v.$1);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final now = options.where((o) => o.$1 == value).firstOrNull?.$2 ?? '$value';
    return Opacity(
      opacity: onChanged == null ? .5 : 1,
      child: Tap(
        label: label == null ? now : '$label: $now',
        onTap: onChanged == null ? null : () => _open(context),
        builder: (context, hover) => ExcludeSemantics(
          child: Container(
            height: chip
                ? 24
                : sm
                ? 28
                : 34,
            width: width,
            padding: EdgeInsets.symmetric(
              horizontal: sm
                  ? 6
                  : chip
                  ? 9
                  : 10,
            ),
            decoration: BoxDecoration(
              color: chip ? null : p.panel,
              borderRadius: BorderRadius.circular(
                chip
                    ? 99
                    : sm
                    ? 7
                    : 8,
              ),
              border: Border.all(color: chip && !hover ? p.border : p.border2),
            ),
            child: Row(
              mainAxisSize: width == null ? MainAxisSize.min : MainAxisSize.max,
              children: [
                Flexible(
                  fit: width == null ? FlexFit.loose : FlexFit.tight,
                  child: Text(
                    now,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: chip || sm ? 12 : 14, color: chip ? p.muted : p.text, height: 1.2),
                  ),
                ),
                const SizedBox(width: 6),
                Ico('chevDown', size: 12, color: p.muted),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

class Toggle extends StatelessWidget {
  const Toggle(this.on, {super.key, required this.onChanged, this.label});
  final bool on;
  final ValueChanged<bool>? onChanged;
  final String? label;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return MergeSemantics(
      child: Semantics(
        toggled: on,
        child: Opacity(
          opacity: onChanged == null ? .45 : 1,
          child: Tap(
            label: label,
            radius: 99,
            onTap: onChanged == null ? null : () => onChanged!(!on),
            builder: (context, _) => AnimatedContainer(
              duration: const Duration(milliseconds: 150),
              width: 38,
              height: 22,
              padding: const EdgeInsets.all(2),
              alignment: on ? Alignment.centerRight : Alignment.centerLeft,
              decoration: BoxDecoration(
                color: on ? p.accentSoft : p.hover,
                borderRadius: BorderRadius.circular(99),
                border: Border.all(color: on ? p.accentLine : p.border2),
              ),
              child: Container(
                width: 16,
                height: 16,
                decoration: BoxDecoration(color: on ? p.accent : p.muted, shape: BoxShape.circle),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// A text input: one line, or an [editor] over many lines.
class Field extends StatefulWidget {
  const Field({
    super.key,
    required this.controller,
    this.hint,
    this.label,
    this.secret = false,
    this.editor = false,
    this.fixed,
    this.minHeight = 120,
    this.height = 34,
    this.autofocus = false,
    this.next = false,
    this.keyboard,
    this.autofill,
    this.onSubmitted,
    this.onChanged,
    this.enabled = true,
    this.maxLength,
    this.focus,
  });
  final TextEditingController controller;
  final String? hint, label;
  final bool secret, editor, autofocus, next, enabled;

  /// Fixed-width letters. By default only in an editor.
  final bool? fixed;
  final double minHeight, height;
  final TextInputType? keyboard;
  final Iterable<String>? autofill;
  final ValueChanged<String>? onSubmitted, onChanged;
  final int? maxLength;
  final FocusNode? focus;

  @override
  State<Field> createState() => _FieldState();
}

class _FieldState extends State<Field> {
  late final FocusNode _f = widget.focus ?? FocusNode();
  void _redraw() => setState(() {});

  @override
  void initState() {
    super.initState();
    _f.addListener(_redraw);
  }

  @override
  void dispose() {
    _f.removeListener(_redraw);
    if (widget.focus == null) _f.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal, e = widget.editor;
    final fixed = widget.fixed ?? e;
    final style = fixed ? mono(12.5, color: p.text, height: 1.6) : TextStyle(fontSize: 14, color: p.text, height: 1.4);
    return Opacity(
      opacity: widget.enabled ? 1 : .5,
      child: Container(
        height: e ? null : widget.height,
        constraints: e ? BoxConstraints(minHeight: widget.minHeight) : null,
        padding: e ? const EdgeInsets.all(12) : const EdgeInsets.symmetric(horizontal: 10),
        alignment: e ? Alignment.topLeft : Alignment.centerLeft,
        decoration: BoxDecoration(
          color: e && fixed ? p.codeBg : p.panel,
          borderRadius: BorderRadius.circular(e ? 10 : 8),
          border: Border.all(
            color: _f.hasFocus
                ? p.accentLine
                : e
                ? p.border
                : p.border2,
          ),
          boxShadow: _f.hasFocus ? [BoxShadow(color: p.accentSoft, spreadRadius: 3)] : null,
        ),
        child: Semantics(
          label: widget.label,
          child: TextField(
            controller: widget.controller,
            focusNode: _f,
            enabled: widget.enabled,
            autofocus: widget.autofocus,
            obscureText: widget.secret,
            autocorrect: !fixed && !widget.secret,
            enableSuggestions: !widget.secret,
            autofillHints: widget.autofill,
            textInputAction: widget.next ? TextInputAction.next : null,
            keyboardType: widget.keyboard ?? (e ? TextInputType.multiline : null),
            maxLines: e ? null : 1,
            inputFormatters: [if (widget.maxLength != null) LengthLimitingTextInputFormatter(widget.maxLength)],
            onSubmitted: widget.onSubmitted,
            onChanged: widget.onChanged,
            style: style,
            decoration: InputDecoration.collapsed(
              hintText: widget.hint,
              hintStyle: style.copyWith(color: p.faint),
            ),
          ),
        ),
      ),
    );
  }
}

/// The search box of lists and pages.
class SearchBox extends StatefulWidget {
  const SearchBox(
    this.hint, {
    super.key,
    required this.onChanged,
    this.value = '',
    this.onSubmitted,
    this.focus,
    this.slash = false,
  });
  final String hint, value;
  final ValueChanged<String> onChanged;
  final ValueChanged<String>? onSubmitted;
  final FocusNode? focus;
  final bool slash;

  @override
  State<SearchBox> createState() => _SearchBoxState();
}

class _SearchBoxState extends State<SearchBox> {
  late final _c = TextEditingController(text: widget.value);
  late final FocusNode _f = widget.focus ?? FocusNode();
  void _redraw() => setState(() {});

  @override
  void initState() {
    super.initState();
    _f.addListener(_redraw);
  }

  @override
  void dispose() {
    _f.removeListener(_redraw);
    if (widget.focus == null) _f.dispose();
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      height: 32,
      padding: const EdgeInsets.symmetric(horizontal: 10),
      decoration: BoxDecoration(
        color: p.panel,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: _f.hasFocus ? p.accentLine : p.border),
        boxShadow: _f.hasFocus ? [BoxShadow(color: p.accentSoft, spreadRadius: 3)] : null,
      ),
      child: Row(
        children: [
          Ico('search', color: p.muted),
          const SizedBox(width: 8),
          Expanded(
            child: TextField(
              controller: _c,
              focusNode: _f,
              onChanged: widget.onChanged,
              onSubmitted: widget.onSubmitted,
              style: TextStyle(fontSize: 13, color: p.text, height: 1.4),
              decoration: InputDecoration.collapsed(
                hintText: widget.hint,
                hintStyle: TextStyle(fontSize: 13, color: p.faint),
              ),
            ),
          ),
          if (widget.slash) const Kbd('/'),
        ],
      ),
    );
  }
}
