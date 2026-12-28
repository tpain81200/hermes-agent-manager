/// Larger pieces of the web app's pages: lists, heads, cards, folds, output boxes.
library;

import 'package:material_ui/material_ui.dart';

import 'kit.dart';

class Panel extends StatelessWidget {
  const Panel({
    super.key,
    required this.child,
    this.onTap,
    this.padding = const EdgeInsets.all(16),
    this.margin = EdgeInsets.zero,
    this.radius = 14,
  });
  final Widget child;
  final VoidCallback? onTap;
  final EdgeInsets padding, margin;
  final double radius;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    Widget box(bool hover) => Container(
      width: double.infinity,
      padding: padding,
      decoration: BoxDecoration(
        color: hover ? p.hover : p.panel,
        borderRadius: BorderRadius.circular(radius),
        border: Border.all(color: p.border),
      ),
      child: child,
    );
    return Padding(
      padding: margin,
      child: onTap == null ? box(false) : Tap(onTap: onTap, radius: radius, builder: (_, h) => box(h)),
    );
  }
}

/// `repeat(auto-fill, minmax(min, 1fr))`: as many equal columns as fit.
class AutoGrid extends StatelessWidget {
  const AutoGrid({super.key, required this.children, this.min = 280, this.gap = 14, this.rowGap, this.fit = false});
  final List<Widget> children;
  final double min, gap;
  final double? rowGap;

  /// auto-fit: empty columns give their room away.
  final bool fit;

  @override
  Widget build(BuildContext context) => LayoutBuilder(
    builder: (context, c) {
      var n = ((c.maxWidth + gap) / (min + gap)).floor();
      if (fit && n > children.length) n = children.length;
      if (n < 1) n = 1;
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (var i = 0; i < children.length; i += n) ...[
            if (i > 0) SizedBox(height: rowGap ?? gap),
            if (n == 1)
              children[i]
            else
              _EvenRow([for (var j = i; j < i + n; j++) j < children.length ? children[j] : null], gap),
          ],
        ],
      );
    },
  );
}

/// Equal widths, equal heights. (IntrinsicHeight cannot hold pages that measure themselves.)
class _EvenRow extends StatelessWidget {
  const _EvenRow(this.cells, this.gap);
  final List<Widget?> cells;
  final double gap;

  @override
  Widget build(BuildContext context) => Table(
    defaultVerticalAlignment: TableCellVerticalAlignment.intrinsicHeight,
    columnWidths: {for (var i = 1; i < cells.length * 2 - 1; i += 2) i: FixedColumnWidth(gap)},
    children: [
      TableRow(
        children: [
          for (final (i, w) in cells.indexed) ...[if (i > 0) const SizedBox(), w ?? const SizedBox()],
        ],
      ),
    ],
  );
}

/// Pairs of a name and a value (a text or a widget).
class KV extends StatelessWidget {
  const KV(this.rows, {super.key, this.labelWidth});
  final List<(String, Object?)> rows;
  final double? labelWidth;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final (i, (k, v)) in rows.indexed)
          Padding(
            padding: EdgeInsets.only(top: i == 0 ? 0 : 8),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                SizedBox(
                  width: labelWidth ?? (context.phone ? 110 : 130),
                  child: Text(
                    k,
                    style: TextStyle(fontSize: 12, color: p.muted, fontWeight: FontWeight.w500),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: v is Widget
                      ? DefaultTextStyle.merge(
                          style: mono(12, color: p.text2),
                          child: Align(alignment: Alignment.centerLeft, child: v),
                        )
                      : SelectableText(v == null || '$v'.isEmpty ? '—' : '$v', style: mono(12, color: p.text2)),
                ),
              ],
            ),
          ),
      ],
    );
  }
}

class SectionTitle extends StatelessWidget {
  const SectionTitle(this.text, {super.key, this.count, this.note, this.trailing, this.first = false, this.margin});
  final String text;
  final String? count, note;
  final Widget? trailing;
  final bool first;
  final EdgeInsets? margin;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final style = TextStyle(fontSize: 12, letterSpacing: .96, fontWeight: FontWeight.w700, color: p.faint);
    return Padding(
      padding: margin ?? EdgeInsets.fromLTRB(0, first ? 0 : 26, 0, 10),
      child: Row(
        children: [
          Flexible(
            child: Semantics(header: true, child: Text(text.toUpperCase(), style: style)),
          ),
          if (count != null) ...[const SizedBox(width: 8), Text(count!, style: style)],
          if (note != null) ...[
            const SizedBox(width: 8),
            Flexible(
              child: Text(
                note!,
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: p.faint),
              ),
            ),
          ],
          if (trailing != null) ...[const Spacer(), trailing!],
        ],
      ),
    );
  }
}

class GroupLabel extends StatelessWidget {
  const GroupLabel(this.text, {super.key, this.count, this.lead, this.trailing, this.extra});
  final String text;
  final int? count;
  final Widget? lead, trailing, extra;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Padding(
      padding: const EdgeInsets.fromLTRB(8, 14, 8, 6),
      child: Row(
        children: [
          if (lead != null) ...[lead!, const SizedBox(width: 8)],
          Flexible(
            child: Text(
              text.toUpperCase(),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: 11, letterSpacing: .88, fontWeight: FontWeight.w600, color: p.faint),
            ),
          ),
          if (count != null) ...[
            const SizedBox(width: 8),
            Text(
              '$count',
              style: TextStyle(fontSize: 11, fontWeight: FontWeight.w500, color: p.faint),
            ),
          ],
          if (extra != null) ...[const SizedBox(width: 8), extra!],
          if (trailing != null) ...[const Spacer(), trailing!],
        ],
      ),
    );
  }
}

/// A row of a list: dot or picture, title, time, and a second line.
class Item extends StatelessWidget {
  const Item({
    super.key,
    this.lead,
    required this.title,
    this.when = '',
    this.meta = const [],
    this.selected = false,
    this.onTap,
    this.actions = const [],
    this.tip,
    this.boxed = false,
    this.dense = false,
  });
  final Widget? lead;
  final String title, when;
  final List<Widget> meta;
  final bool selected, boxed, dense;
  final VoidCallback? onTap;
  final String? tip;

  /// Shown in place of the time while the mouse is over the row.
  final List<Widget> actions;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, phone = context.phone;
    return Tap(
      onTap: onTap,
      tip: phone ? null : tip,
      selected: selected,
      radius: 9,
      builder: (context, hover) => Container(
        padding: EdgeInsets.symmetric(
          horizontal: dense ? 8 : 10,
          vertical: dense
              ? 6
              : phone
              ? 11
              : 9,
        ),
        decoration: BoxDecoration(
          color: selected
              ? p.active
              : hover
              ? p.hover
              : boxed
              ? p.panel
              : null,
          borderRadius: BorderRadius.circular(9),
          border: Border.all(
            color: selected
                ? p.border2
                : boxed
                ? p.border
                : Colors.transparent,
          ),
        ),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            if (lead != null) Padding(padding: const EdgeInsets.only(top: 6, right: 10), child: lead),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          title,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(fontSize: 13, height: 1.5, fontWeight: FontWeight.w600, color: p.text),
                        ),
                      ),
                      const SizedBox(width: 10),
                      if (hover && !phone && actions.isNotEmpty)
                        SizedBox(
                          height: 19.5,
                          width: actions.length * 24,
                          child: OverflowBox(
                            maxHeight: 24,
                            child: Row(mainAxisSize: MainAxisSize.min, children: actions),
                          ),
                        )
                      else
                        Text(when, style: TextStyle(fontSize: 11, color: p.faint)),
                    ],
                  ),
                  if (meta.isNotEmpty) ...[const SizedBox(height: 4), MetaLine(meta)],
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }
}

/// Small tags and one text that takes the rest of the line. Wrap that text in [Ell].
class MetaLine extends StatelessWidget {
  const MetaLine(this.children, {super.key, this.size = 11.5, this.gap = 6, this.wrap = false});
  final bool wrap;
  final List<Widget> children;
  final double size, gap;

  @override
  Widget build(BuildContext context) => DefaultTextStyle.merge(
    style: TextStyle(fontSize: size, color: context.pal.muted, height: 1.5),
    maxLines: 1,
    softWrap: false,
    overflow: TextOverflow.ellipsis,
    child: wrap
        ? Wrap(
            spacing: gap,
            runSpacing: 2,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              for (final c in children)
                c is Flexible
                    ? c.child
                    : c is Ell
                    ? Text(c.text, style: c.style)
                    : c,
            ],
          )
        : SizedBox(
            height: 18,
            child: ClipRect(
              child: Row(
                children: [
                  for (final (i, m) in children.indexed) ...[if (i > 0) SizedBox(width: gap), m],
                ],
              ),
            ),
          ),
  );
}

class Ell extends StatelessWidget {
  const Ell(this.text, {super.key, this.fixed = false, this.style});
  final String text;
  final bool fixed;
  final TextStyle? style;

  @override
  Widget build(BuildContext context) => Flexible(
    child: Text(text, style: fixed ? mono(12, height: 1.5) : style, overflow: TextOverflow.ellipsis),
  );
}

class NavItem extends StatelessWidget {
  const NavItem(this.label, {super.key, this.icon, this.lead, this.selected = false, required this.onTap});
  final String label;
  final String? icon;
  final Widget? lead;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Tap(
      onTap: onTap,
      selected: selected,
      radius: 9,
      builder: (context, hover) {
        final fg = selected || hover ? p.text : p.text2;
        return Container(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 9),
          decoration: BoxDecoration(
            color: selected
                ? p.active
                : hover
                ? p.hover
                : null,
            borderRadius: BorderRadius.circular(9),
          ),
          child: Row(
            children: [
              lead ?? Ico(icon ?? 'chev', color: fg),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  label,
                  style: TextStyle(fontSize: 13, height: 1.5, fontWeight: FontWeight.w600, color: fg),
                ),
              ),
            ],
          ),
        );
      },
    );
  }
}

class Labeled extends StatelessWidget {
  const Labeled(this.label, this.child, {super.key, this.help});
  final String label;
  final Widget child;
  final String? help;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 12),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Text(
          label,
          style: TextStyle(fontSize: 12, color: context.pal.muted, fontWeight: FontWeight.w600),
        ),
        const SizedBox(height: 6),
        child,
        if (help != null) ...[const SizedBox(height: 6), Faint(help!)],
      ],
    ),
  );
}

class Faint extends StatelessWidget {
  const Faint(this.text, {super.key, this.size = 12, this.fixed = false});
  final String text;
  final double size;
  final bool fixed;

  @override
  Widget build(BuildContext context) => Text(
    text,
    style: fixed ? mono(size, color: context.pal.faint) : TextStyle(fontSize: size, color: context.pal.faint),
  );
}

class CheckRow extends StatelessWidget {
  const CheckRow(this.text, this.on, this.onChanged, {super.key, this.size = 13, this.fixed = false});
  final bool fixed;
  final String text;
  final bool on;
  final ValueChanged<bool>? onChanged;
  final double size;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return MergeSemantics(
      child: Semantics(
        checked: on,
        child: Tap(
          onTap: onChanged == null ? null : () => onChanged!(!on),
          builder: (context, _) => Padding(
            padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 4),
            child: Row(
              children: [
                Container(
                  width: 15,
                  height: 15,
                  alignment: Alignment.center,
                  decoration: BoxDecoration(
                    color: on ? p.accent : null,
                    borderRadius: BorderRadius.circular(3),
                    border: Border.all(color: on ? p.accent : p.muted),
                  ),
                  child: on ? Ico('check', size: 12, color: p.accentInk) : null,
                ),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(text, style: fixed ? mono(size) : TextStyle(fontSize: size)),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}

/// A coloured box with a message: info, warn, err or ''.
class Notice extends StatelessWidget {
  const Notice(this.kind, this.icon, this.text, {super.key, this.action, this.child, this.margin = EdgeInsets.zero});
  final String kind, icon, text;
  final Widget? action, child;
  final EdgeInsets margin;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final c = switch (kind) {
      'warn' => p.amber,
      'err' => p.red,
      _ => null,
    };
    return Container(
      margin: margin,
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      decoration: BoxDecoration(
        color: c?.withValues(alpha: .06) ?? (kind == 'info' ? p.accentSoft : p.panel),
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: c?.withValues(alpha: .4) ?? (kind == 'info' ? p.accentLine : p.border2)),
      ),
      child: DefaultTextStyle.merge(
        style: TextStyle(fontSize: 12.5, color: p.text2),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Ico(icon, color: p.text2),
            const SizedBox(width: 10),
            Expanded(child: child ?? Text(text)),
            if (action != null) ...[const SizedBox(width: 10), action!],
          ],
        ),
      ),
    );
  }
}

class Empty extends StatelessWidget {
  const Empty(this.icon, this.title, this.text, {super.key, this.action, this.top = false});

  /// At the top instead of in the middle.
  final bool top;
  final String icon, title;
  final String? text;
  final Widget? action;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Center(
      heightFactor: top ? 1 : null,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 48),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Container(
              width: 54,
              height: 54,
              alignment: Alignment.center,
              margin: const EdgeInsets.only(bottom: 14),
              decoration: BoxDecoration(
                color: p.panel,
                borderRadius: BorderRadius.circular(16),
                border: Border.all(color: p.border),
              ),
              child: Ico(icon, size: 24, color: p.accentFg),
            ),
            Text(
              title,
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600, color: p.text),
            ),
            if (text != null && text!.isNotEmpty) ...[
              const SizedBox(height: 10),
              ConstrainedBox(
                constraints: const BoxConstraints(maxWidth: 420),
                child: Text(
                  text!,
                  textAlign: TextAlign.center,
                  style: TextStyle(fontSize: 13, color: p.muted),
                ),
              ),
            ],
            if (action != null) ...[const SizedBox(height: 10), action!],
          ],
        ),
      ),
    );
  }
}

class SkeletonList extends StatelessWidget {
  const SkeletonList({super.key, this.n = 6});
  final int n;

  @override
  Widget build(BuildContext context) => Column(
    children: [
      for (var i = 0; i < n; i++)
        Container(
          height: 46,
          margin: const EdgeInsets.symmetric(horizontal: 4, vertical: 6),
          decoration: BoxDecoration(color: context.pal.panel, borderRadius: BorderRadius.circular(7)),
        ),
    ],
  );
}

/// Folds the user opened stay open while the page is rebuilt.
final openFolds = <String>{};

class Fold extends StatefulWidget {
  const Fold({
    super.key,
    this.id,
    required this.summary,
    required this.body,
    this.open = false,
    this.fixed = false,
    this.margin = EdgeInsets.zero,
    this.onOpen,
  });
  final String? id;
  final List<Widget> summary;
  final WidgetBuilder body;
  final bool open, fixed;
  final EdgeInsets margin;
  final VoidCallback? onOpen;

  @override
  State<Fold> createState() => _FoldState();
}

class _FoldState extends State<Fold> {
  late bool _open = widget.open || openFolds.contains(widget.id);

  void _toggle() {
    setState(() => _open = !_open);
    final id = widget.id;
    if (id != null) _open ? openFolds.add(id) : openFolds.remove(id);
    if (_open) widget.onOpen?.call();
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Padding(
      padding: widget.margin,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Tap(
            onTap: _toggle,
            radius: 7,
            builder: (context, hover) => Container(
              padding: const EdgeInsets.fromLTRB(6, 3, 8, 3),
              decoration: BoxDecoration(color: hover ? p.hover : null, borderRadius: BorderRadius.circular(7)),
              child: DefaultTextStyle.merge(
                style: (widget.fixed ? mono(11.5) : const TextStyle(fontSize: 12)).copyWith(
                  color: hover ? p.text2 : p.muted,
                  height: 1.5,
                ),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    AnimatedRotation(
                      turns: _open ? .25 : 0,
                      duration: const Duration(milliseconds: 150),
                      child: const Ico('chev', size: 12),
                    ),
                    for (final w in widget.summary) ...[const SizedBox(width: 7), w],
                  ],
                ),
              ),
            ),
          ),
          if (_open) widget.body(context),
        ],
      ),
    );
  }
}

/// Fixed-width output in a box.
class Pre extends StatelessWidget {
  const Pre(this.text, {super.key, this.wrap = false, this.maxHeight = 420, this.size = 12});
  final String text;
  final bool wrap;
  final double maxHeight, size;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final t = SelectableText(text, style: mono(size, color: p.text2));
    return Container(
      width: double.infinity,
      constraints: BoxConstraints(maxHeight: maxHeight),
      decoration: BoxDecoration(
        color: p.codeBg,
        borderRadius: BorderRadius.circular(9),
        border: Border.all(color: p.border),
      ),
      child: SingleChildScrollView(
        primary: false,
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        child: wrap ? t : SingleChildScrollView(primary: false, scrollDirection: Axis.horizontal, child: t),
      ),
    );
  }
}

/// Long output: the first part, and the rest on request.
class Out extends StatefulWidget {
  const Out(this.text, {super.key, this.truncated = false});
  final String text;
  final bool truncated;

  @override
  State<Out> createState() => _OutState();
}

class _OutState extends State<Out> {
  static const _limit = 4000;
  bool _all = false;

  @override
  Widget build(BuildContext context) {
    final long = widget.text.length > _limit;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Pre(long && !_all ? widget.text.substring(0, _limit) : widget.text, wrap: true),
        if (long || widget.truncated)
          Padding(
            padding: const EdgeInsets.only(top: 4),
            child: Row(
              children: [
                Flexible(
                  child: Faint(
                    long ? 'Showing 4,000 of ${widget.text.length} characters' : 'Truncated by the server',
                    size: 11.5,
                  ),
                ),
                if (long && !_all)
                  Btn('Show all', kind: Kind.ghost, sm: true, onTap: () => setState(() => _all = true)),
                CopyBtn(() => widget.text),
              ],
            ),
          ),
      ],
    );
  }
}

class DiffView extends StatelessWidget {
  const DiffView(this.text, {super.key, this.maxHeight = 420});
  final String text;
  final double maxHeight;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    (Color?, Color) look(String l) => switch (l) {
      _ when text.isEmpty || l.startsWith('+++') || l.startsWith('---') => (null, p.faint),
      _ when l.startsWith('@@') => (p.accentSoft, p.accent2),
      _ when l.startsWith('+') => (p.green.withValues(alpha: .12), p.diffAdd),
      _ when l.startsWith('-') => (p.red.withValues(alpha: .12), p.diffDel),
      _ => (null, p.text),
    };
    return Container(
      constraints: BoxConstraints(maxHeight: maxHeight),
      width: double.infinity,
      decoration: BoxDecoration(
        color: p.codeBg,
        borderRadius: BorderRadius.circular(10),
        border: Border.all(color: p.border),
      ),
      child: LayoutBuilder(
        builder: (context, c) => SingleChildScrollView(
          primary: false,
          padding: const EdgeInsets.symmetric(vertical: 8),
          child: SingleChildScrollView(
            primary: false,
            scrollDirection: Axis.horizontal,
            child: ConstrainedBox(
              constraints: BoxConstraints(minWidth: c.maxWidth),
              child: IntrinsicWidth(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    for (final l in text.isEmpty ? const ['No changes.'] : text.split('\n'))
                      Container(
                        color: look(l).$1,
                        padding: const EdgeInsets.symmetric(horizontal: 12),
                        child: Text(l.isEmpty ? ' ' : l, softWrap: false, style: mono(12, color: look(l).$2)),
                      ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// The scrolling part of a page.
class PaneScroll extends StatelessWidget {
  const PaneScroll({super.key, required this.children, this.maxWidth = 1080, this.controller, this.padding});
  final List<Widget> children;
  final double maxWidth;
  final ScrollController? controller;
  final EdgeInsets? padding;

  @override
  Widget build(BuildContext context) => SingleChildScrollView(
    controller: controller,
    child: Align(
      alignment: Alignment.topCenter,
      child: ConstrainedBox(
        constraints: BoxConstraints(maxWidth: maxWidth),
        child: Padding(
          padding:
              padding ??
              (context.phone ? const EdgeInsets.fromLTRB(14, 16, 14, 32) : const EdgeInsets.fromLTRB(24, 22, 24, 40)),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: children),
        ),
      ),
    ),
  );
}

/// The bar above a page: back (phone), picture, title with a second line, buttons.
class PaneHead extends StatelessWidget {
  const PaneHead({
    super.key,
    required this.title,
    this.sub,
    this.actions = const [],
    this.onBack,
    this.avatar,
    this.below,
  });
  final String title;
  final Widget? sub, avatar;
  final List<Widget> actions;
  final VoidCallback? onBack;

  /// Buttons on their own line on a phone. By default from three buttons on, like the web app.
  final bool? below;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, phone = context.phone;
    final own = phone && (below ?? actions.length >= 3);
    final buttons = Wrap(
      spacing: phone ? 4 : 6,
      runSpacing: 4,
      crossAxisAlignment: WrapCrossAlignment.center,
      children: actions,
    );
    return Container(
      constraints: BoxConstraints(minHeight: phone ? 52 : 56),
      padding: phone
          ? const EdgeInsets.symmetric(horizontal: 12, vertical: 8)
          : const EdgeInsets.symmetric(horizontal: 18, vertical: 10),
      decoration: BoxDecoration(
        color: p.bg,
        border: Border(bottom: BorderSide(color: p.border)),
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        mainAxisAlignment: MainAxisAlignment.center,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              if (phone && onBack != null)
                Padding(
                  padding: const EdgeInsets.only(right: 4),
                  child: Transform.translate(
                    offset: const Offset(-8, 0),
                    child: IconBtn('back', 'Back', onTap: onBack),
                  ),
                ),
              if (avatar != null && !phone) ...[avatar!, const SizedBox(width: 12)],
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Semantics(
                      header: true,
                      child: Text(
                        title,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          fontSize: 15,
                          height: 1.5,
                          fontWeight: FontWeight.w700,
                          letterSpacing: .1,
                          color: p.text,
                        ),
                      ),
                    ),
                    if (sub != null)
                      Padding(
                        padding: const EdgeInsets.only(top: 2),
                        child: DefaultTextStyle.merge(
                          style: TextStyle(fontSize: 12, color: p.muted, height: 1.5),
                          maxLines: phone ? 1 : 3,
                          overflow: TextOverflow.ellipsis,
                          child: sub!,
                        ),
                      ),
                  ],
                ),
              ),
              if (actions.isNotEmpty && !own) ...[const SizedBox(width: 12), buttons],
            ],
          ),
          if (own) Padding(padding: const EdgeInsets.only(left: 26, top: 6), child: buttons),
        ],
      ),
    );
  }
}

/// The head of the list column.
class ListHead extends StatelessWidget {
  const ListHead(this.title, {super.key, this.actions = const [], this.children = const []});
  final String title;
  final List<Widget> actions, children;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return Container(
      padding: context.phone ? const EdgeInsets.fromLTRB(12, 12, 12, 10) : const EdgeInsets.fromLTRB(14, 14, 14, 10),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: p.border)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Semantics(
                header: true,
                child: Text(
                  title,
                  style: TextStyle(fontSize: 14, fontWeight: FontWeight.w700, letterSpacing: .1, color: p.text),
                ),
              ),
              const Spacer(),
              for (final a in actions) Padding(padding: const EdgeInsets.only(left: 8), child: a),
            ],
          ),
          for (final c in children) Padding(padding: const EdgeInsets.only(top: 10), child: c),
        ],
      ),
    );
  }
}

class Meter extends StatelessWidget {
  const Meter(this.percent, {super.key});
  final double percent;

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    return ClipRRect(
      borderRadius: BorderRadius.circular(6),
      child: Container(
        height: 6,
        color: p.hover,
        alignment: Alignment.centerLeft,
        child: FractionallySizedBox(
          widthFactor: (percent / 100).clamp(0, 1),
          child: Container(
            color: percent > 100
                ? p.red
                : percent > 85
                ? p.amber
                : p.accent,
          ),
        ),
      ),
    );
  }
}
