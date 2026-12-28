/// How every widget reaches the app state, the microphone and the sound output.
library;

import 'dart:async';

import 'package:flutter/foundation.dart' show listEquals;
import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import '../live/audio_io.dart' hide Clip;
import 'dialogs.dart';
import 'kit.dart';
import 'parts.dart';

class AppScope extends InheritedNotifier<AppState> {
  const AppScope({super.key, required AppState app, required this.mic, required this.sound, required super.child})
    : super(notifier: app);
  final Mic mic;
  final Sound sound;

  /// Without rebuilding, for callbacks.
  static AppScope read(BuildContext c) => c.getInheritedWidgetOfExactType<AppScope>()!;
}

extension Scope on BuildContext {
  /// Rebuilds this widget when the state changes.
  AppState get app => dependOnInheritedWidgetOfExactType<AppScope>()!.notifier!;

  /// For callbacks.
  AppState get state => AppScope.read(this).notifier!;
  void go(String address) => state.router.go(address);
}

String enc(String s) => Uri.encodeComponent(s);

/// Runs an action and shows its error. True when it worked.
Future<bool> attempt(Future<void> Function() action, {String before = ''}) async {
  try {
    await action();
    return true;
  } on ApiException catch (e) {
    toast('$before${e.message}', 'err');
  } on MicException catch (e) {
    toast('$before${e.message}', 'err');
  }
  return false;
}

class AgentAvatar extends StatelessWidget {
  const AgentAvatar(this.profile, {super.key, this.label, this.sm = false, this.dot});
  final String profile;
  final String? label, dot;
  final bool sm;

  @override
  Widget build(BuildContext context) => Avatar(
    context.app.indexOf(profile),
    label ?? context.app.labelOf(profile),
    sm: sm,
    dot: dot,
    picture: context.app.picture(profile),
  );
}

/// The search box of the list column, for the "/" key, and the rows for the j and k keys.
final listSearch = FocusNode();
List<String> listRows = const [];

/// A page that needs one answer from the server: waiting, failed, or there. Keeps the old answer while loading again.
class Loader extends StatefulWidget {
  const Loader({
    super.key,
    required this.load,
    required this.builder,
    this.keys = const [],
    this.failed = 'Couldn’t load this page',
    this.waiting,
  });
  final Future<Json> Function() load;
  final Widget Function(BuildContext context, Json data, Future<void> Function() again) builder;

  /// Loads again when one of these changes.
  final List<Object?> keys;
  final String failed;
  final Widget? waiting;

  @override
  State<Loader> createState() => _LoaderState();
}

class _LoaderState extends State<Loader> {
  Json? _data;
  String? _error;
  int _turn = 0;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void didUpdateWidget(Loader old) {
    super.didUpdateWidget(old);
    if (listEquals(old.keys, widget.keys)) return;
    _data = _error = null;
    unawaited(_load());
  }

  Future<void> _load() async {
    final turn = ++_turn;
    Json? d;
    String? e;
    try {
      d = await widget.load();
    } on ApiException catch (x) {
      e = x.message;
    }
    if (!mounted || turn != _turn) return;
    setState(() {
      _data = d ?? _data;
      _error = e;
    });
  }

  @override
  Widget build(BuildContext context) {
    final d = _data;
    if (d != null) return widget.builder(context, d, _load);
    if (_error != null) return Empty('alert', widget.failed, _error);
    return widget.waiting ?? const PaneScroll(children: [SkeletonList(n: 4)]);
  }
}

/// Calls [tick] now and then while it is on the screen.
mixin Every<T extends StatefulWidget> on State<T> {
  Timer? _timer;
  void every(Duration d, void Function() tick) => _timer = Timer.periodic(d, (_) => tick());

  @override
  void dispose() {
    _timer?.cancel();
    super.dispose();
  }
}
