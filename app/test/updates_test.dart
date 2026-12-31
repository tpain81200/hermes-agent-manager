import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:hermes_agent_manager/core/models.dart';
import 'package:hermes_agent_manager/core/updates.dart';

Json info({bool behind = false, String latest = '0.4.0', bool check = true, String? android, String? all = '0.4.0'}) =>
    {
      'check': check,
      'server': {'version': '0.4.0', 'latest': latest, 'behind': behind},
      'apps': {
        if (android != null) 'android': {'version': android, 'url': 'https://github.com/o/r/a.apk'},
      },
      'app_latest': all,
      'changelog': 'https://github.com/o/r/blob/main/CHANGELOG.md',
    };

void main() {
  test('the version is the one of the build', () {
    expect(File('pubspec.yaml').readAsStringSync(), contains('\nversion: $appVersion+'));
  });

  test('only what is behind is named', () {
    Updates u(Json i, {String app = '0.4.0', String os = 'android', String server = '0.4.0'}) =>
        Updates(i, server, app: app, platform: os);

    final none = u(info(android: '0.4.0'));
    expect((none.any, none.serverBehind, none.appBehind), (false, false, false));

    final server = u(info(behind: true, latest: '0.4.1', android: '0.4.0'));
    expect((server.serverBehind, server.appBehind, server.title), (true, false, 'Update the server'));
    expect(server.words, allOf(contains('0.4.1'), contains('This app is up to date.')));

    final app = u(info(android: '0.5.0', all: '0.5.0'));
    expect((app.serverBehind, app.appBehind, app.title), (false, true, 'Update this app'));
    expect(app.download, 'https://github.com/o/r/a.apk');
    expect(app.words, contains('The server is up to date.'));

    final both = u(info(behind: true, latest: '0.5.0', android: '0.5.0'));
    expect(both.title, 'Update the server and this app');

    // Announced, but the download is not there yet; and a download that is not a web address.
    expect(u(info(behind: true, latest: '0.5.0', android: '0.4.0', all: '0.5.0')).appBehind, isFalse);
    final odd = info(android: '0.5.0');
    ((odd['apps'] as Map)['android'] as Map)['url'] = 'file:///x';
    expect(u(odd).download, isEmpty);

    final iphone = u(info(all: '0.5.0'), os: 'ios');
    expect((iphone.appBehind, iphone.download), (true, ''));
    expect(iphone.words, contains('whoever builds the app'));
    expect(u(info(all: '0.5.0'), os: 'windows').words, contains('no download'));
    expect(
      u(
        info(all: '0.10.0'),
        app: '0.9.0',
        os: 'ios',
      ).appBehind,
      isTrue,
    );
  });

  test('an older server is told apart by its version; turned off means silence', () {
    final old = Updates(const {}, '0.3.1', app: '0.4.0', platform: 'android');
    expect((old.any, old.tooOld, old.words.contains('git pull && ./install.sh')), (true, true, true));
    expect(Updates(const {}, '0.4.0', app: '0.4.0', platform: 'android').any, isFalse);
    expect(Updates(const {}, 'odd', app: '0.4.0', platform: 'android').any, isFalse);
    final off = {
      'check': false,
      'server': {'version': '0.4.0', 'latest': null, 'behind': false},
      'apps': <String, dynamic>{},
    };
    expect(Updates(off, '0.4.0', app: '0.5.0', platform: 'android').any, isFalse);
  });
}
