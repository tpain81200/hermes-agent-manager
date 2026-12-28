import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:material_ui/material_ui.dart';

/// The colours of the web app (web/assets/app.css), by the same names.
class Pal {
  const Pal({
    required this.dark,
    required this.bg,
    required this.bg2,
    required this.panel,
    required this.panel2,
    required this.hover,
    required this.active,
    required this.border,
    required this.border2,
    required this.text,
    required this.text2,
    required this.muted,
    required this.faint,
    required this.accent,
    required this.accent2,
    required this.accentFg,
    required this.accentInk,
    required this.accentSoft,
    required this.accentLine,
    required this.green,
    required this.amber,
    required this.red,
    required this.grey,
    required this.blue,
    required this.violet,
    required this.chatapp,
    required this.diffAdd,
    required this.diffDel,
    required this.onSolid,
    required this.avInk,
    required this.scrim,
    required this.bubble,
    required this.codeBg,
    required this.shadow,
    required this.sel,
  });
  final bool dark;
  final Color bg, bg2, panel, panel2, hover, active, border, border2, text, text2, muted, faint;
  final Color accent, accent2, accentFg, accentInk, accentSoft, accentLine, green, amber, red, grey, blue, violet;
  final Color chatapp, diffAdd, diffDel, onSolid, avInk, scrim, bubble, codeBg, shadow, sel;

  static const night = Pal(
    dark: true,
    bg: Color(0xFF262624),
    bg2: Color(0xFF1F1E1D),
    panel: Color(0xFF30302E),
    panel2: Color(0xFF353431),
    hover: Color(0xFF363531),
    active: Color(0xFF3D3B37),
    border: Color(0xFF3A3935),
    border2: Color(0xFF4B4943),
    text: Color(0xFFF0EEE6),
    text2: Color(0xFFC9C7BD),
    muted: Color(0xFFA9A79D),
    faint: Color(0xFF8F8D83),
    accent: Color(0xFFD97757),
    accent2: Color(0xFFEB9A7E),
    accentFg: Color(0xFFEE9D82),
    accentInk: Color(0xFF1F130D),
    accentSoft: Color(0x26D97757),
    accentLine: Color(0x73D97757),
    green: Color(0xFF7FC47A),
    amber: Color(0xFFE0B152),
    red: Color(0xFFF58B7C),
    grey: Color(0xFF7D7A71),
    blue: Color(0xFF7FB2DC),
    violet: Color(0xFFB9A0E3),
    chatapp: Color(0xFF8FBBE0),
    diffAdd: Color(0xFF9BD694),
    diffDel: Color(0xFFF2A094),
    onSolid: Color(0xFF1F130D),
    avInk: Color(0xFF2A160D),
    scrim: Color(0x9914120F),
    bubble: Color(0xFF3A3936),
    codeBg: Color(0xFF1F1E1C),
    shadow: Color(0x73000000),
    sel: Color(0x52D97757),
  );
  static const day = Pal(
    dark: false,
    bg: Color(0xFFFAF9F5),
    bg2: Color(0xFFF5F4ED),
    panel: Color(0xFFFFFEFB),
    panel2: Color(0xFFF8F6F0),
    hover: Color(0xFFF0EEE6),
    active: Color(0xFFE9E6DC),
    border: Color(0xFFE8E4D8),
    border2: Color(0xFFD8D3C4),
    text: Color(0xFF2B2A27),
    text2: Color(0xFF4A4741),
    muted: Color(0xFF65625A),
    faint: Color(0xFF86827A),
    accent: Color(0xFFB9532F),
    accent2: Color(0xFFA8482A),
    accentFg: Color(0xFFA8482A),
    accentInk: Color(0xFFFFFFFF),
    accentSoft: Color(0x21D97757),
    accentLine: Color(0x73C15C3A),
    green: Color(0xFF2A7436),
    amber: Color(0xFF8F5206),
    red: Color(0xFFB4372B),
    grey: Color(0xFF8A867C),
    blue: Color(0xFF285F94),
    violet: Color(0xFF7A56B5),
    chatapp: Color(0xFF285F94),
    diffAdd: Color(0xFF1C6A2E),
    diffDel: Color(0xFFA3281F),
    onSolid: Color(0xFFFFFFFF),
    avInk: Color(0xFF2B1A12),
    scrim: Color(0x662B241C),
    bubble: Color(0xFFF0EEE6),
    codeBg: Color(0xFFF4F2EA),
    shadow: Color(0x24463723),
    sel: Color(0x47D97757),
  );

  Color? tone(String? name) => switch (name) {
    'green' || 'running' => green,
    'amber' => amber,
    'red' => red,
    'accent' => accent,
    'chatapp' || 'blue' => blue,
    'cron' => violet,
    'grey' => grey,
    _ => null,
  };
}

/// CSS's linear-gradient(), from [a] to [b] at [reach], with an angle in degrees.
///
/// Painted small and scaled up: on some graphics drivers Flutter multiplies lengths in 16-bit numbers, and a fade over
/// more than 256 pixels breaks off in the middle.
class Fade extends CustomPainter {
  const Fade(this.angle, this.a, this.b, {this.reach = 1, this.radius = 0});
  final double angle, reach, radius;
  final Color a, b;

  @override
  void paint(Canvas canvas, Size size) {
    final k = size.longestSide / 100, r = Offset.zero & (size / k);
    final rad = angle * math.pi / 180, d = Offset(math.sin(rad), -math.cos(rad));
    final way = d * ((r.width * d.dx).abs() + (r.height * d.dy).abs()), from = r.center - way / 2;
    canvas
      ..save()
      ..scale(k)
      ..drawRRect(
        RRect.fromRectAndRadius(r, Radius.circular(radius / k)),
        Paint()..shader = ui.Gradient.linear(from, from + way * reach, [a, b]),
      )
      ..restore();
  }

  @override
  bool shouldRepaint(Fade old) => old.a != a || old.b != b;
}

extension PalOf on BuildContext {
  Pal get pal => Theme.of(this).brightness == Brightness.dark ? Pal.night : Pal.day;

  /// The web app's phone layout starts at the same width.
  bool get phone => MediaQuery.sizeOf(this).width <= 820;
}

TextStyle mono(double size, {Color? color, double height = 1.55, FontWeight? weight}) => TextStyle(
  fontFamily: 'monospace',
  fontFamilyFallback: const ['Menlo', 'Consolas', 'DejaVu Sans Mono'],
  fontSize: size,
  color: color,
  height: height,
  fontWeight: weight,
);

ThemeData appTheme(Brightness b) {
  final p = b == Brightness.dark ? Pal.night : Pal.day;
  final scheme = ColorScheme.fromSeed(seedColor: const Color(0xFFD97757), brightness: b).copyWith(
    primary: p.accent,
    onPrimary: p.accentInk,
    surface: p.bg,
    onSurface: p.text,
    onSurfaceVariant: p.muted,
    outline: p.border2,
    outlineVariant: p.border,
    error: p.red,
    surfaceContainerLowest: p.bg2,
    surfaceContainerLow: p.panel,
    surfaceContainer: p.panel,
    surfaceContainerHigh: p.panel2,
    surfaceContainerHighest: p.hover,
  );
  final base = ThemeData(colorScheme: scheme, splashFactory: NoSplash.splashFactory);
  // Material spaces its letters out; the web app does not.
  final words = base.textTheme.apply(bodyColor: p.text, displayColor: p.text);
  return base.copyWith(
    scaffoldBackgroundColor: p.bg,
    hoverColor: p.hover,
    highlightColor: Colors.transparent,
    textTheme: words.copyWith(
      bodyLarge: words.bodyLarge?.copyWith(letterSpacing: 0),
      bodyMedium: words.bodyMedium?.copyWith(letterSpacing: 0),
      bodySmall: words.bodySmall?.copyWith(letterSpacing: 0),
      titleMedium: words.titleMedium?.copyWith(letterSpacing: 0),
    ),
    textSelectionTheme: TextSelectionThemeData(
      cursorColor: p.accent,
      selectionColor: p.sel,
      selectionHandleColor: p.accent,
    ),
    scrollbarTheme: ScrollbarThemeData(
      thickness: const WidgetStatePropertyAll(5),
      radius: const Radius.circular(10),
      thumbColor: WidgetStatePropertyAll(p.border2),
    ),
    tooltipTheme: TooltipThemeData(
      waitDuration: const Duration(milliseconds: 500),
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      textStyle: TextStyle(fontSize: 12, color: p.text),
      decoration: BoxDecoration(
        color: p.panel2,
        borderRadius: BorderRadius.circular(6),
        border: Border.all(color: p.border2),
      ),
    ),
  );
}
