/// Settings, "iPhone notifications": the key with which the server reaches iPhones whose app is closed (docs/IOS-PUSH.md).
/// It goes to the server and never comes back. As `applePushRow` in web/assets/js/views/settings.js.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:file_selector/file_selector.dart';
import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/models.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'scope.dart';
import 'settings_view.dart';

class ApplePushRow extends StatefulWidget {
  const ApplePushRow(this.status, this.onSettings, {super.key});

  /// `apple_push` of the settings: whether there is a key, and for which app.
  final Json status;
  final ValueChanged<Json> onSettings;

  /// Replaced in tests. Without a file type: phones grey out types they do not know. Null for a file that is too large.
  static Future<({String name, Uint8List? bytes})?> Function() pick = () async {
    final f = await openFile();
    if (f == null) return null;
    return (name: f.name, bytes: await f.length() > 8 * 1024 ? null : await f.readAsBytes());
  };

  @override
  State<ApplePushRow> createState() => _ApplePushRowState();
}

class _ApplePushRowState extends State<ApplePushRow> {
  final _keyId = TextEditingController(), _teamId = TextEditingController(), _app = TextEditingController();
  SayLine? _say;
  String _file = '';
  bool _apple = false, _busy = false;

  @override
  void dispose() {
    for (final c in [_keyId, _teamId, _app]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _choose() async {
    String name = '', text = '';
    try {
      final f = await ApplePushRow.pick();
      if (f == null) return;
      name = f.name;
      text = utf8.decode(f.bytes ?? const [], allowMalformed: true);
    } on Exception {
      // Cannot be read: said below.
    }
    if (!mounted) return;
    final json = text.trimLeft().startsWith('{'), apple = !json && text.contains('PRIVATE KEY-----');
    setState(() {
      _file = json || apple ? text : '';
      _apple = apple;
      if (apple) _keyId.text = RegExp(r'^AuthKey_([A-Z0-9]{10})').firstMatch(name)?[1] ?? '';
      _say = _file.isEmpty
          ? (text: 'This is not a key file.', kind: 'err')
          : (
              text: apple
                  ? '$name: a key straight from Apple. Fill in the three fields, then save.'
                  : '$name: now save it.',
              kind: '',
            );
    });
  }

  Future<void> _send(String path, Json body, String done) async {
    final api = context.state.api;
    setState(() {
      _busy = true;
      _say = (text: 'Saving…', kind: '');
    });
    SayLine? after;
    try {
      final s = await api.post(path, body);
      _file = '';
      _apple = false;
      if (mounted) widget.onSettings(s);
      toast(done, 'ok');
    } on ApiException catch (e) {
      after = (text: e.message, kind: 'err');
    }
    if (mounted) {
      setState(() {
        _busy = false;
        _say = after;
      });
    }
  }

  Future<void> _save() => _send('/api/settings/apple-push', {
    'file': _file,
    if (_apple) ...{'key_id': _keyId.text.trim(), 'team_id': _teamId.text.trim(), 'app': _app.text.trim()},
  }, 'Saved');

  Future<void> _remove() async {
    if (await confirm(
          context,
          title: 'Remove the key for iPhone notifications?',
          text: 'iPhones then hear about news only while the app is open.',
          yes: 'Remove',
          danger: true,
        ) &&
        mounted) {
      await _send('/api/settings/apple-push/remove', const {}, 'Removed');
    }
  }

  @override
  Widget build(BuildContext context) {
    final set = widget.status['set'] == true;
    return SetRow(
      'iPhone notifications',
      text: set
          ? 'A key is installed for the app ${widget.status['app']}. Open the app once on each iPhone.'
          : 'Also when the app is closed. Choose the key file you got from whoever built the iPhone app, then save.',
      say: _say,
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            Btn(
              set ? 'Choose another key file' : 'Choose the key file',
              sm: true,
              onTap: _busy ? null : () => unawaited(_choose()),
            ),
            if (set) Btn('Remove', sm: true, onTap: _busy ? null : _remove),
          ],
        ),
        if (_apple) ...[
          Field(controller: _keyId, label: 'Key ID', hint: 'Key ID (10 characters)', maxLength: 155),
          Field(controller: _teamId, label: 'Team ID', hint: 'Team ID (10 characters)', maxLength: 155),
          Field(controller: _app, label: 'Bundle ID', hint: 'Bundle ID, like com.example.app', maxLength: 155),
        ],
        if (_file.isNotEmpty) Btn('Save', sm: true, kind: Kind.primary, onTap: _busy ? null : _save),
      ],
    );
  }
}
