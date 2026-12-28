/// Pages by address, the same addresses as the web app: `manage/skills/default`, `chats/x/id`, …
library;

import 'package:flutter/foundation.dart';

class AppRouter extends ChangeNotifier {
  static const views = ['home', 'live', 'chats', 'agentline', 'claude', 'cron', 'caps', 'manage', 'settings'];

  List<String> _path = const ['home'];
  final _history = <List<String>>[];
  final _last = <String, String>{};

  String get view => _path.first;
  List<String> get parts => _path.sublist(1);
  String? part(int i) => i + 1 < _path.length ? _path[i + 1] : null;
  bool get canPop => _history.isNotEmpty;

  /// Where this view was left.
  String lastOf(String view) => _last[view] ?? view;
  void remember() => _last[view] = _path.map(Uri.encodeComponent).join('/');

  /// Parts with special characters must be encoded with [Uri.encodeComponent].
  void go(String address) {
    final p = address
        .replaceFirst(RegExp('^#?/?'), '')
        .split('/')
        .where((x) => x.isNotEmpty)
        .map(Uri.decodeComponent)
        .toList();
    if (p.isEmpty || !views.contains(p.first)) return go('home');
    if (listEquals(p, _path)) return;
    _history.add(_path);
    if (_history.length > 60) _history.removeAt(0);
    _path = p;
    notifyListeners();
  }

  void pop() {
    if (_history.isEmpty) return;
    _path = _history.removeLast();
    notifyListeners();
  }

  void reset() {
    _path = const ['home'];
    _history.clear();
    _last.clear();
    notifyListeners();
  }
}
