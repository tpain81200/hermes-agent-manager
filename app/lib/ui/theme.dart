import 'package:material_ui/material_ui.dart';

const _accent = Color(0xFFD97757);

/// Warm charcoal or warm cream, with a terracotta accent, like the web app.
ThemeData appTheme(Brightness brightness) {
  final dark = brightness == Brightness.dark;
  final scheme = ColorScheme.fromSeed(seedColor: _accent, brightness: brightness).copyWith(
    primary: dark ? _accent : const Color(0xFFB4532F),
    onPrimary: dark ? const Color(0xFF1F130E) : Colors.white,
    surface: dark ? const Color(0xFF1F1E1C) : const Color(0xFFFAF8F3),
    onSurface: dark ? const Color(0xFFEDEAE3) : const Color(0xFF26241F),
    onSurfaceVariant: dark ? const Color(0xFFB3AEA3) : const Color(0xFF625D52),
    surfaceContainerLowest: dark ? const Color(0xFF191816) : Colors.white,
    surfaceContainerLow: dark ? const Color(0xFF262522) : const Color(0xFFF4F1E9),
    surfaceContainer: dark ? const Color(0xFF2A2926) : const Color(0xFFEFEBE1),
    surfaceContainerHigh: dark ? const Color(0xFF32302C) : const Color(0xFFE8E3D7),
    surfaceContainerHighest: dark ? const Color(0xFF3B3934) : const Color(0xFFE0DACC),
    outlineVariant: dark ? const Color(0xFF3E3B36) : const Color(0xFFDDD7C9),
  );
  return ThemeData(
    colorScheme: scheme,
    scaffoldBackgroundColor: scheme.surface,
    appBarTheme: AppBarTheme(backgroundColor: scheme.surface, scrolledUnderElevation: 0, centerTitle: false),
    cardTheme: CardThemeData(
      elevation: 0,
      margin: EdgeInsets.zero,
      color: scheme.surfaceContainerLow,
      shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(16), side: BorderSide(color: scheme.outlineVariant)),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: scheme.surfaceContainerLow,
      border: OutlineInputBorder(borderRadius: BorderRadius.circular(12)),
    ),
    snackBarTheme: const SnackBarThemeData(behavior: SnackBarBehavior.floating),
  );
}
