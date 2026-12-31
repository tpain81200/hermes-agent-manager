/// What is behind: the server, this app, or both (docs/API.md, section 10). The server looks for new versions; the app
/// only compares and asks nobody else.
library;

import 'dart:io';

import 'package:flutter/foundation.dart';

import 'models.dart';

/// The same as in pubspec.yaml (test/updates_test.dart).
const appVersion = '0.4.0';

/// `owner/name` on GitHub, from the build. For a server that is too old to say where its versions come from.
const _repo = String.fromEnvironment('HAM_REPO');

List<int>? _numbers(Object? v) {
  final m = RegExp(r'^(\d{1,4})\.(\d{1,4})\.(\d{1,4})$').firstMatch('$v');
  return m == null ? null : [for (var i = 1; i < 4; i++) int.parse(m[i]!)];
}

/// Is version [a] newer than [b]? False when one of them is unknown.
bool newer(Object? a, Object? b) {
  final x = _numbers(a), y = _numbers(b);
  if (x == null || y == null) return false;
  for (var i = 0; i < 3; i++) {
    if (x[i] != y[i]) return x[i] > y[i];
  }
  return false;
}

class Updates {
  Updates(this.info, this.server, {this.app = appVersion, String? platform}) : platform = platform ?? system;

  @visibleForTesting
  static String system = Platform.operatingSystem;

  /// `update` of the start-up data; empty from a server before 0.4.0.
  final Json info;

  /// The version the server runs.
  final String server;
  final String app, platform;

  Json get _server => asMap(info['server']);
  Json get job => asMap(info['job']);
  bool get running => const {'preparing', 'installing', 'starting'}.contains(job['state']);
  bool get looks => info['check'] == true;
  String get latest => asText(_server['latest']);

  /// A server that cannot update itself yet.
  bool get tooOld => info.isEmpty;
  bool get serverBehind => _server['behind'] == true || ((tooOld || looks) && newer(app, server));

  /// The newer version of this app, or empty. Where there are downloads, only one that is really there counts.
  String get appLatest {
    final v = hasDownload ? _download['version'] : info['app_latest'];
    return newer(v, app) ? '$v' : '';
  }

  bool get hasDownload => const {'android', 'linux', 'macos'}.contains(platform);
  Json get _download => asMap(asMap(info['apps'])[platform]);
  String get download => _https(_download['url']);
  bool get appBehind => appLatest.isNotEmpty;
  bool get any => serverBehind || appBehind;
  bool get gatewayRestart => _server['gateway_restart'] == true;
  String get changelog {
    final u = _https(info['changelog']);
    return u.isEmpty && tooOld && _repo.isNotEmpty ? 'https://github.com/$_repo/blob/main/CHANGELOG.md' : u;
  }

  static String _https(Object? v) => '$v'.startsWith('https://') ? '$v' : '';

  /// What "Later" puts away: a newer version shows the notice again.
  String get key => '${serverBehind ? (newer(latest, server) ? latest : app) : ''}|$appLatest';

  String get title => serverBehind && appBehind
      ? 'Update the server and this app'
      : serverBehind
      ? 'Update the server'
      : 'Update this app';

  String get _to => newer(latest, server) ? latest : app;

  String get words {
    final s = !serverBehind
        ? null
        : tooOld
        ? 'The server runs $server, which is older than this app ($app). This once it has to be updated by hand: on the '
              'server, in the folder of the app, run git pull && ./install.sh. After that there is a button for it here.'
        : 'The server runs $server. Version $_to is out.';
    final a = !appBehind
        ? null
        : hasDownload
        ? 'This app is $app. Version $appLatest can be downloaded.'
        : platform == 'ios'
        ? 'This app is $app. Version $appLatest is out. On an iPhone it comes from whoever builds the app for you, for example '
              'through TestFlight.'
        : 'This app is $app. Version $appLatest is out. There is no download for this system: whoever built the app for you '
              'can build the new one.';
    return [
      ?s,
      ?a,
      if (a == null && !tooOld) 'This app is up to date.',
      if (s == null) 'The server is up to date.',
    ].join(' ');
  }
}
