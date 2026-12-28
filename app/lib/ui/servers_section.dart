/// Settings, Servers: other Hermes Agent Manager servers whose agents appear here too. The app only talks to its own
/// server, which signs in to the others and keeps those sign-ins to itself (server/servers.py).
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'parts.dart';
import 'scope.dart';
import 'settings_view.dart';

class ServersSection extends StatefulWidget {
  const ServersSection({super.key});

  @override
  State<ServersSection> createState() => _ServersSectionState();
}

class _ServersSectionState extends State<ServersSection> {
  late final AppState _app = context.state;
  final _address = TextEditingController(),
      _name = TextEditingController(),
      _code = TextEditingController(),
      _password = TextEditingController();
  SayLine? _say;
  bool _busy = false;

  /// What the server asked for last: a code, a password, or nothing more (`step`).
  Json? _step;

  @override
  void dispose() {
    for (final c in [_address, _name, _code, _password]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _do(String waiting, Future<void> Function() action) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _say = (text: waiting, kind: '');
    });
    SayLine? after;
    try {
      await action();
      final e = asText(_step?['error']);
      if (e.isNotEmpty) after = (text: e, kind: 'err');
    } on ApiException catch (e) {
      after = (text: e.message, kind: 'err');
    }
    _password.clear();
    _code.clear();
    if (!mounted) return;
    setState(() {
      _busy = false;
      _say = after;
    });
  }

  Future<void> _begin(Json what) => _do('Connecting…', () async {
    final s = await _app.api.post('/api/servers/check', what);
    _step = s;
    _name.text = asText(s['name']);
  });

  Future<void> _sendCode() => _do('Checking…', () async {
    final s = await _app.api.post('/api/servers/code', {'attempt': _step!['attempt'], 'code': _code.text});
    _step = s;
    if (asText(s['name']).isNotEmpty) _name.text = asText(s['name']);
  });

  Future<void> _finish(bool again) => _do('Signing in…', () async {
    await _app.api.post('/api/servers/add', {
      'attempt': _step!['attempt'],
      'password': _password.text,
      'name': _name.text,
    });
    _step = null;
    _address.clear();
    toast(again ? 'Signed in' : 'Server added', 'ok');
    await _app.refresh();
  });

  Future<void> _change(String what, Json body) => attempt(() async {
    await _app.api.post('/api/servers/$what', body);
    await _app.refresh();
  });

  Future<void> _rename(Json s) async {
    final c = TextEditingController(text: asText(s['name']));
    final yes = await confirm(
      context,
      title: 'Rename this server',
      body: Field(controller: c, label: 'Name', maxLength: 40, autofocus: true),
      yes: 'Save',
    );
    if (yes && c.text.trim().isNotEmpty) await _change('rename', {'id': s['id'], 'name': c.text.trim()});
  }

  Future<void> _remove(Json s) async {
    if (await confirm(
      context,
      title: 'Remove ${s['name']}?',
      text: 'Its agents disappear here, and your server signs out there. Nothing is deleted on that server.',
      yes: 'Remove',
      danger: true,
    )) {
      await _change('remove', {'id': s['id']});
    }
  }

  Widget _row(Json s) {
    final n = asInt(s['agents']) ?? 0, error = asText(s['error']);
    final (dot, text) = switch (s['state']) {
      'online' => ('green', s['hermes'] == true ? 'connected' : 'connected, but Hermes is not running there'),
      'sign_in' => ('amber', error.isEmpty ? 'sign in again' : error),
      'connecting' => ('amber', 'connecting…'),
      _ => ('red', error.isEmpty ? 'offline' : error),
    };
    return SetRow(
      asText(s['name']),
      rich: Row(
        children: [
          Dot(dot, size: 8),
          const SizedBox(width: 7),
          Expanded(
            child: Text('${s['url']} · $text${s['state'] == 'online' ? ' · $n agent${n == 1 ? '' : 's'}' : ''}'),
          ),
        ],
      ),
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            if (s['state'] == 'sign_in')
              Btn('Sign in', sm: true, kind: Kind.primary, onTap: () => _begin({'id': s['id']})),
            if (s['state'] == 'offline') Btn('Try again', sm: true, onTap: () => _change('retry', const {})),
            Btn('Rename', sm: true, onTap: () => _rename(s)),
            Btn('Remove', sm: true, onTap: () => _remove(s)),
          ],
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final servers = context.app.servers, s = _step, url = asText(s?['url']);
    final again = servers.any((x) => x['url'] == url);
    final cancel = Btn(
      'Cancel',
      sm: true,
      onTap: () => setState(() {
        _step = null;
        _say = null;
      }),
    );
    void connect() => unawaited(_begin({'url': _address.text}));
    final form = switch (s?['step']) {
      null => SetRow(
        'Add a server',
        text:
            'The https:// address of another Hermes Agent Manager. Its agents then appear next to yours. '
            'You need the password of that server.',
        say: _say,
        children: [
          Field(
            key: const Key('server-address'),
            controller: _address,
            label: 'Address of the other server',
            hint: 'agents.example.com',
            keyboard: TextInputType.url,
            onSubmitted: (_) => connect(),
          ),
          Btn('Connect', sm: true, kind: Kind.primary, onTap: _busy ? null : connect),
        ],
      ),
      'code' => SetRow(
        asText(s!['title']).isEmpty ? 'Code' : asText(s['title']),
        text: 'A page in front of $url asks for this first.',
        say: _say,
        children: [
          Field(
            key: const Key('server-code'),
            controller: _code,
            label: asText(s['label']).isEmpty ? 'Code' : asText(s['label']),
            hint: asText(s['label']).isEmpty ? 'Code' : asText(s['label']),
            keyboard: s['digits'] == null ? null : TextInputType.number,
            onSubmitted: (_) => _sendCode(),
          ),
          Wrap(
            spacing: 8,
            children: [
              cancel,
              Btn('Continue', sm: true, kind: Kind.primary, onTap: _busy ? null : _sendCode),
            ],
          ),
        ],
      ),
      final step => SetRow(
        again ? 'Sign in to ${s!['name']}' : 'Almost there',
        text:
            '$url. The password is only used once, to sign in; your server then keeps its own sign-in, '
            'which you can end on that server at any time.',
        say: _say,
        children: [
          if (!again) Field(controller: _name, label: 'Name', hint: 'Name', maxLength: 40),
          if (step == 'password')
            Field(
              key: const Key('server-password'),
              controller: _password,
              label: 'Password of that server',
              hint: 'Password',
              secret: true,
              maxLength: 200,
              onSubmitted: (_) => _finish(again),
            ),
          Wrap(
            spacing: 8,
            children: [
              cancel,
              Btn(again ? 'Sign in' : 'Add', sm: true, kind: Kind.primary, onTap: _busy ? null : () => _finish(again)),
            ],
          ),
        ],
      ),
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SectionTitle('Servers', note: '· agents from other computers'),
        for (final x in servers) _row(x),
        form,
      ],
    );
  }
}
