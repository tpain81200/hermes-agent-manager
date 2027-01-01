/// Settings. "This app" is kept on the device; everything else is saved on the server.
library;

import 'dart:async';
import 'dart:io' show Platform;
import 'dart:typed_data';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import '../core/native.dart';
import 'apple_push_row.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'move_section.dart';
import 'md.dart';
import 'parts.dart';
import 'picture.dart';
import 'scope.dart';
import 'servers_section.dart';
import 'updates_view.dart';

typedef SayLine = ({String text, String kind});

class SetRow extends StatelessWidget {
  const SetRow(this.title, {super.key, this.text, this.rich, required this.children, this.say, this.last = false});
  final String title;
  final String? text;
  final Widget? rich;
  final List<Widget> children;
  final SayLine? say;
  final bool last;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, small = MediaQuery.sizeOf(context).width <= 640;
    final words = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(title, style: const TextStyle(fontWeight: FontWeight.w600)),
        if (text != null || rich != null)
          Padding(
            padding: const EdgeInsets.only(top: 2),
            child: DefaultTextStyle.merge(
              style: TextStyle(fontSize: 12.5, color: p.muted),
              child: rich ?? Text(text!),
            ),
          ),
      ],
    );
    final control = Column(
      crossAxisAlignment: small ? CrossAxisAlignment.start : CrossAxisAlignment.end,
      children: [
        for (final (i, c) in children.indexed)
          Padding(
            padding: EdgeInsets.only(top: i == 0 ? 0 : 8),
            child: c,
          ),
        if (say != null && say!.text.isNotEmpty)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Semantics(
              liveRegion: true,
              child: Text(
                say!.text,
                textAlign: small ? TextAlign.left : TextAlign.right,
                style: TextStyle(
                  fontSize: 12.5,
                  color:
                      p.tone(switch (say!.kind) {
                        'ok' => 'green',
                        'err' => 'red',
                        _ => null,
                      }) ??
                      p.muted,
                ),
              ),
            ),
          ),
      ],
    );
    return Container(
      padding: EdgeInsets.only(top: 14, bottom: last ? 0 : 14),
      decoration: last
          ? null
          : BoxDecoration(
              border: Border(bottom: BorderSide(color: p.border)),
            ),
      child: small
          ? Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                words,
                if (children.isNotEmpty) ...[const SizedBox(height: 10), control],
              ],
            )
          : Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Expanded(child: words),
                const SizedBox(width: 20),
                SizedBox(width: 330, child: control),
              ],
            ),
    );
  }
}

class Seg<T> extends StatelessWidget {
  const Seg(this.options, this.value, this.onPick, {super.key});
  final List<(T, String)> options;
  final T value;
  final ValueChanged<T> onPick;

  @override
  Widget build(BuildContext context) => Wrap(
    spacing: 6,
    runSpacing: 6,
    children: [for (final (v, l) in options) ChipBtn(l, on: v == value, onTap: () => onPick(v))],
  );
}

/// A text with its own Save button.
class SaveField extends StatefulWidget {
  const SaveField(this.label, this.value, this.hint, this.onSave, {super.key, this.lines = false});
  final String label, value, hint;
  final Future<void> Function(String) onSave;
  final bool lines;

  @override
  State<SaveField> createState() => _SaveFieldState();
}

class _SaveFieldState extends State<SaveField> {
  late final _c = TextEditingController(text: widget.value);
  bool _busy = false;

  @override
  void didUpdateWidget(SaveField old) {
    super.didUpdateWidget(old);
    if (old.value != widget.value) _c.text = widget.value;
  }

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    setState(() => _busy = true);
    await widget.onSave(_c.text.trim());
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final field = Field(
      controller: _c,
      label: widget.label,
      hint: widget.hint,
      editor: widget.lines,
      fixed: false,
      minHeight: 78,
      maxLength: widget.lines ? 600 : 300,
      onSubmitted: widget.lines ? null : (_) => _save(),
    );
    final save = Btn('Save', sm: true, onTap: _busy ? null : _save);
    return widget.lines
        ? Column(crossAxisAlignment: CrossAxisAlignment.end, children: [field, const SizedBox(height: 8), save])
        : Row(
            children: [
              Expanded(child: field),
              const SizedBox(width: 8),
              save,
            ],
          );
  }
}

class SettingsView extends StatefulWidget {
  const SettingsView({super.key});

  @override
  State<SettingsView> createState() => _SettingsViewState();
}

class _SettingsViewState extends State<SettingsView> {
  late final AppState _app = context.state;
  Json? _s;
  String? _error;
  final _says = <String, SayLine>{};
  final _key = TextEditingController();
  final _pw = [for (var i = 0; i < 3; i++) TextEditingController()];
  List<Json> _devices = const [];

  @override
  void initState() {
    super.initState();
    unawaited(_load());
    unawaited(_loadDevices());
  }

  @override
  void dispose() {
    for (final c in [_key, ..._pw]) {
      c.dispose();
    }
    super.dispose();
  }

  void _say(String where, String text, [String kind = '']) {
    if (mounted) setState(() => _says[where] = (text: text, kind: kind));
  }

  Future<void> _load() async {
    try {
      final s = await _app.api.get('/api/settings');
      if (mounted) setState(() => _s = s);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _loadDevices() async {
    try {
      final d = asMaps((await _app.api.get('/api/devices'))['devices']);
      if (mounted) setState(() => _devices = d);
    } on ApiException {
      // Offline.
    }
  }

  Future<bool> _post(String path, Json body) => attempt(() async {
    final s = await _app.api.post(path, body);
    if (mounted) setState(() => _s = s);
    toast('Saved', 'ok');
    unawaited(_app.loadBoot());
  });
  Future<bool> _save(Json patch) => _post('/api/settings', patch);

  // ------------------------------------------------------------------------------------------ voice

  Future<void> _hear(String profile, String where) async {
    final sound = AppScope.read(context).sound;
    _say(where, 'Making the sound…');
    try {
      await sound.open(call: false);
      final s = await _app.api.speak(profile, 'Hello. This is how I sound.');
      final clip = sound.clip(s.rate);
      await for (final b in s.bytes) {
        clip.add(b is Uint8List ? b : Uint8List.fromList(b));
      }
      clip.end();
      _say(where, s.engine == 'fish' ? 'Spoken by Fish Audio.' : 'Spoken by the local voice.', 'ok');
    } on ApiException catch (e) {
      _say(where, e.message, 'err');
    }
  }

  Future<void> _test() async {
    _say('key', 'Testing…');
    try {
      final r = await _app.api.post('/api/settings/fish-test', const {});
      r['ok'] == true
          ? _say('key', 'Works (${((r['ms'] as num) / 1000).toStringAsFixed(1)} s).', 'ok')
          : _say('key', asText(r['error']), 'err');
    } on ApiException catch (e) {
      _say('key', e.message, 'err');
    }
  }

  Future<void> _storeKey() async {
    final v = _key.text.trim();
    _key.clear();
    if (v.isEmpty) return _say('key', 'Paste a key first.', 'err');
    try {
      final s = await _app.api.post('/api/settings/fish-key', {'key': v});
      if (mounted) setState(() => _s = s);
      await _test();
    } on ApiException catch (e) {
      _say('key', e.message, 'err');
    }
  }

  Future<void> _removeKey() async {
    if (await confirm(
      context,
      title: 'Remove the Fish Audio key?',
      text: 'Agents then speak with the local voice, if there is one.',
      yes: 'Remove',
      danger: true,
    )) {
      await _post('/api/settings/fish-key', {'key': ''});
    }
  }

  /// A local voice that is not on the server yet is downloaded first.
  Future<void> _piper(String where, List<Json> voices, String id, Future<bool> Function(String) save) async {
    if (id.isNotEmpty && voices.where((v) => v['id'] == id).firstOrNull?['installed'] != true) {
      _say(where, 'Downloading (up to 100 MB)…');
      try {
        await _app.api.post('/api/settings/piper-voice', {'id': id}, timeout: const Duration(minutes: 10));
      } on ApiException catch (e) {
        return _say(where, e.message, 'err');
      }
      _say(where, '');
    }
    await save(id);
  }

  Widget _piperSelect(String where, String value, String first, Future<bool> Function(String) save) {
    final voices = asMaps(asMap(_s!['options'])['piper_voices']);
    return Select<String>(
      width: double.infinity,
      label: 'Local voice',
      value: value,
      options: [
        ('', first),
        for (final v in voices) (asText(v['id']), '${v['label']}${v['installed'] == true ? '' : ' (download)'}'),
      ],
      onChanged: (id) => _piper(where, voices, id, save),
    );
  }

  // ------------------------------------------------------------------------------------------ page

  @override
  Widget build(BuildContext context) {
    final app = context.app, s = _s;
    return Column(
      children: [
        const PaneHead(title: 'Settings', sub: Text('Changes are saved right away.')),
        Expanded(
          child: PaneScroll(
            maxWidth: 820,
            children: [
              if (s == null && _error == null) const Faint('Loading…', size: 14),
              if (_error != null) Notice('err', 'alert', 'Couldn’t load the settings: $_error'),
              if (s != null) ...[..._assistant(s), ..._voice(app, s), ..._agents(s), ..._server(s)],
              const MoveSection(key: ValueKey('move')),
              if (s != null)
                UpdatesSection(
                  key: const ValueKey('updates'),
                  check: s['update_check'] as bool?,
                  onCheck: (v) => _save({'update_check': v}),
                ),
              const ServersSection(key: ValueKey('servers')), // keeps what was typed when rows above it change
              ..._account(app),
              ..._device(app),
              ..._connection(app),
            ],
          ),
        ),
      ],
    );
  }

  List<Widget> _assistant(Json s) {
    final apps = asMap(asMap(s['options'])['platforms']), zone = asText(s['timezone']);
    return [
      const SectionTitle('Assistant', first: true),
      SetRow(
        'Name',
        text: 'Shown at the top, on your main agent and on the installed app.',
        children: [
          SaveField('Assistant name', asText(s['name']), 'Hermes', (v) => _save({'name': v})),
        ],
      ),
      SetRow(
        'Main chat app',
        text: 'Which app’s conversation is an agent’s main one. Automatic takes the newest.',
        children: [
          Select<String>(
            width: double.infinity,
            label: 'Main chat app',
            value: asText(s['platform']),
            options: [('auto', 'Automatic'), for (final e in apps.entries) (e.key, asText(e.value))],
            onChanged: (v) => _save({'platform': v}),
          ),
        ],
      ),
      SetRow(
        'Time zone',
        text: 'Now using ${s['active_timezone']}.',
        children: [
          Select<String>(
            width: double.infinity,
            label: 'Time zone',
            value: zone,
            options: [('', 'Automatic'), for (final z in zoneNames()) (z, z)],
            onChanged: (v) => _save({'timezone': v}),
          ),
        ],
      ),
      if (s['archive_helpers'] is bool)
        SetRow(
          'Archive sub-agent chats after a day',
          text: 'Finished helper chats move to Archived in Chats. Nothing is deleted, and you can bring any of them back.',
          children: [
            Toggle(
              s['archive_helpers'] == true,
              label: 'Archive sub-agent chats after a day',
              onChanged: (v) => _save({'archive_helpers': v}),
            ),
          ],
        ),
    ];
  }

  /// Says where the voices are heard, and offers to give Hermes a voice chosen before the app could do that.
  Widget _everywhere(Json s) {
    final problem = asText(asMap(s['voice'])['problem']);
    final left = [
      for (final a in asMap(s['agents']).values.map(asMap))
        if (a['everywhere'] == false && a['hidden'] != true) asText(a['label']),
    ];
    return SetRow(
      'Where it is used',
      say: problem.isEmpty ? null : (text: problem, kind: 'err'),
      text: left.isEmpty
          ? 'Live calls and voice notes in every chat app (Signal, Slack, Telegram and others). This is the default '
                'voice; under Agents below, each agent can have its own.'
          : 'Live calls now. Voice notes in chat apps (Signal, Slack, Telegram and others) still use Hermes’ own voice '
                'for ${left.join(', ')}. That changes as soon as you choose a voice here.',
      children: [
        if (left.isNotEmpty)
          Btn('Use it everywhere now', sm: true, onTap: () => _post('/api/settings/voice-everywhere', const {})),
      ],
    );
  }

  List<Widget> _voice(AppState app, Json s) {
    final v = asMap(s['voice']), key = asMap(v['fish_key']), piper = asMap(v['piper']), stt = asMap(s['stt']);
    final fish = asText(v['fish_voice']), set = key['set'] == true, hermes = key['source'] == 'hermes';
    final provider = asText(stt['provider']);
    Future<bool> save(Json patch) => _save({'voice': patch});
    return [
      const SectionTitle('Voice', note: '· for every agent, everywhere'),
      _everywhere(s),
      SetRow(
        'Speak with',
        text: 'Automatic uses Fish Audio when there is a key, and the local voice when Fish is slow or fails. Local only never sends words to the internet.',
        children: [
          Select<String>(
            width: double.infinity,
            label: 'Voice engine',
            value: asText(v['engine']),
            options: const [
              ('auto', 'Automatic'),
              ('fish', 'Fish Audio, local as backup'),
              ('piper', 'Local voice only (Piper)'),
            ],
            onChanged: (x) => save({'engine': x}),
          ),
        ],
      ),
      SetRow(
        'Fish Audio key',
        say: _says['key'],
        rich: hermes
            ? const Text('Using the key Hermes already has. A key pasted here is used instead.')
            : set
            ? const Text('A key is stored on the server. It is never shown again.')
            : Wrap(
                children: [
                  const Text('Natural voices over the internet. Make a key at '),
                  Tap(
                    onTap: () => openLink('https://fish.audio'),
                    builder: (context, _) => Text('fish.audio', style: TextStyle(color: context.pal.accent2)),
                  ),
                  const Text(', then paste it here.'),
                ],
              ),
        children: [
          Field(
            controller: _key,
            label: 'Fish Audio API key',
            hint: set ? '•••••••• stored' : 'Paste the key',
            secret: true,
            onSubmitted: (_) => _storeKey(),
          ),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              Btn('Save and test', sm: true, kind: Kind.primary, onTap: _storeKey),
              if (set) Btn('Test', sm: true, onTap: _test),
              if (key['source'] == 'app') Btn('Remove', sm: true, onTap: _removeKey),
            ],
          ),
        ],
      ),
      SetRow(
        'Fish Audio voice',
        text: fish.isEmpty ? 'Not chosen: the voice Hermes uses, else a standard one.' : 'Chosen: $fish',
        children: [
          _FishPicker(value: fish, ready: set, none: 'No choice (standard)', onPick: (id) => save({'fish_voice': id})),
        ],
      ),
      SetRow(
        'Fish Audio model',
        text: 'The free models cost nothing. s2.1 starts speaking fastest.',
        children: [
          Select<String>(
            width: double.infinity,
            label: 'Fish Audio model',
            value: asText(v['fish_model']),
            options: [for (final m in asStrings(asMap(s['options'])['fish_models'])) (m, m)],
            onChanged: (x) => save({'fish_model': x}),
          ),
        ],
      ),
      SetRow(
        'Local voice',
        say: _says['piper'],
        text: piper['installed'] == true
            ? 'Runs on the server, free and private. Also the backup for Fish Audio.'
            : 'Piper is not installed in Hermes yet. On the server run: hermes pm install --extra piper',
        children: [
          _piperSelect('piper', asText(v['piper_voice']), 'Automatic', (id) => save({'piper_voice': id})),
        ],
      ),
      SetRow(
        'Hear it',
        text: 'Plays one sentence with the choices above.',
        say: _says['hear'],
        children: [Btn('Play a sample', sm: true, onTap: () => _hear(app.agents.firstOrNull?.id ?? 'default', 'hear'))],
      ),
      SetRow(
        'Speech to text',
        say: _says['stt'],
        text:
            'Runs on the server with Whisper. Bigger models hear better but answer later; the first use downloads '
            'the model. Saved in Hermes for all agents'
            '${provider.isNotEmpty && provider != 'local' && provider != 'auto' ? ', and replaces “$provider”' : ''}.',
        children: [
          Select<String>(
            width: double.infinity,
            label: 'Speech to text model',
            value: asText(stt['model']),
            options: [
              for (final m in asStrings(stt['models']))
                (
                  m,
                  switch (m) {
                    'base' => 'base (standard)',
                    'tiny' => 'tiny (fastest)',
                    'large-v3' => 'large-v3 (best, slow)',
                    _ => m,
                  },
                ),
            ],
            onChanged: (m) => _post('/api/settings/stt', {'model': m}),
          ),
        ],
      ),
    ];
  }

  List<Widget> _agents(Json s) {
    final agents = asMap(s['agents']), ids = agents.keys.toList();
    Future<void> move(String id, int by) async {
      final o = [...ids], i = o.indexOf(id);
      o
        ..removeAt(i)
        ..insert(i + by, id);
      await _save({'order': o});
    }

    return [
      const SectionTitle('Agents', note: '· found in Hermes'),
      for (final (i, id) in ids.indexed)
        () {
          final a = asMap(agents[id]), chats = asMaps(a['chats']), hidden = a['hidden'] == true;
          final fish = asText(a['fish_voice']),
              style = asMap(a['speaking']),
              open = _app.prefs.get('settings.agent.$id', false);
          Future<bool> patch(Json x) => _save({
            'agents': {id: x},
          });
          return Panel(
            margin: const EdgeInsets.only(bottom: 12),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Tap(
                  onTap: () {
                    _app.prefs.set('settings.agent.$id', !open);
                    setState(() {});
                  },
                  builder: (context, _) => Row(
                    children: [
                      AgentAvatar(id, label: asText(a['label']), sm: true),
                      const SizedBox(width: 10),
                      Flexible(
                        child: Text(
                          asText(a['label']),
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(fontWeight: FontWeight.w700),
                        ),
                      ),
                      const SizedBox(width: 10),
                      Faint(
                        asText(asMap(a['server'])['name']).isEmpty ? id : asText(asMap(a['server'])['name']),
                        size: 11.5,
                        fixed: true,
                      ),
                      if (fish.isNotEmpty || asText(a['piper_voice']).isNotEmpty) ...[
                        const SizedBox(width: 10),
                        const Tag('own voice'),
                      ],
                      if (hidden) ...[const SizedBox(width: 10), const Tag('hidden')],
                      const Spacer(),
                      const Faint('Change'),
                    ],
                  ),
                ),
                if (open) ...[
                  SetRow(
                    'Name',
                    children: [
                      SaveField(
                        'Name of $id',
                        asText(a['custom_label']),
                        asText(a['label']),
                        (v) => patch({'label': v}),
                      ),
                    ],
                  ),
                  PictureRow(id, key: const ValueKey('picture')),
                  SetRow(
                    'Show this agent',
                    text: 'Hidden agents keep running; they only disappear from Home, Live and Chats.',
                    children: [
                      Seg(const [(false, 'Show'), (true, 'Hide')], hidden, (v) => patch({'hidden': v})),
                    ],
                  ),
                  if (chats.length > 1)
                    SetRow(
                      'Main conversation',
                      text: 'Where Talk and the first message go.',
                      children: [
                        Select<String>(
                          width: double.infinity,
                          label: 'Main conversation',
                          value: asText(a['chat']),
                          options: [
                            ('auto', 'Automatic (newest)'),
                            for (final c in chats)
                              (asText(c['key']), '${_app.platformLabel(asText(c['platform']))}: ${c['title']}'),
                          ],
                          onChanged: (v) => patch({'chat': v}),
                        ),
                      ],
                    ),
                  SetRow(
                    'Own Fish Audio voice',
                    text:
                        '${fish.isEmpty ? 'Now the default voice.' : 'Chosen: $fish.'} '
                        'Used for this agent everywhere: Live calls and voice notes in chat apps.',
                    children: [
                      _FishPicker(
                        value: fish,
                        ready: asMap(asMap(s['voice'])['fish_key'])['set'] == true,
                        none: 'Default voice',
                        onPick: (v) => patch({'fish_voice': v}),
                      ),
                    ],
                  ),
                  SetRow(
                    'Own local voice',
                    text: 'Used when Fish Audio is off or fails.',
                    say: _says['piper.$id'],
                    children: [
                      _piperSelect(
                        'piper.$id',
                        asText(a['piper_voice']),
                        'Default voice',
                        (v) => patch({'piper_voice': v}),
                      ),
                    ],
                  ),
                  SetRow(
                    'Speaking style',
                    text: 'How it talks in Live calls and voice notes. Typed messages and the saved chat are not touched.',
                    children: [
                      _StylePicker(
                        options: [
                          for (final x in asMaps(asMap(s['options'])['styles'])) (asText(x['id']), asText(x['label'])),
                        ],
                        style: asText(style['style']),
                        custom: asText(style['custom']),
                        onSave: (st, own) =>
                            _post('/api/settings/speaking', {'profile': id, 'style': st, 'custom': own}),
                      ),
                    ],
                  ),
                  SetRow(
                    'Hear it',
                    say: _says['hear.$id'],
                    last: ids.length < 2,
                    children: [Btn('Play a sample', sm: true, onTap: () => _hear(id, 'hear.$id'))],
                  ),
                  if (ids.length > 1)
                    SetRow(
                      'Position',
                      text: 'The first agent is your main one.',
                      last: true,
                      children: [
                        Wrap(
                          spacing: 8,
                          children: [
                            Btn('Up', sm: true, onTap: i == 0 ? null : () => move(id, -1)),
                            Btn('Down', sm: true, onTap: i == ids.length - 1 ? null : () => move(id, 1)),
                          ],
                        ),
                      ],
                    ),
                ],
              ],
            ),
          );
        }(),
    ];
  }

  List<Widget> _server(Json s) {
    final hosts = asStrings(s['active_hosts']);
    return [
      const SectionTitle('Server'),
      SetRow(
        'Web addresses',
        text:
            'Names this server may be opened under, separated by commas. '
            '${hosts.isEmpty ? 'Only this computer itself for now.' : 'Allowed now: ${hosts.join(', ')}.'} '
            'A Tailscale name is found by itself.',
        children: [
          SaveField(
            'Web addresses',
            asStrings(s['public_hosts']).join(', '),
            'agents.example.com',
            (v) => _save({'public_hosts': v.split(RegExp(r'[\s,]+')).where((x) => x.isNotEmpty).toList()}),
          ),
        ],
      ),
      if (s['apple_push'] is Map) // not from a server before 0.4.2
        ApplePushRow(asMap(s['apple_push']), (next) => setState(() => _s = next), key: const ValueKey('apple-push')),
    ];
  }

  Future<void> _password() async {
    if (_pw[1].text != _pw[2].text) return _say('pw', 'The new passwords are different.', 'err');
    try {
      await _app.changePassword(_pw[0].text, _pw[1].text);
      for (final c in _pw) {
        c.clear();
      }
      _say('pw', 'Changed. Every other browser and app is signed out.', 'ok');
      await _loadDevices();
    } on ApiException catch (e) {
      _say('pw', e.message, 'err');
    }
  }

  List<Widget> _account(AppState app) => [
    const SectionTitle('Password and sign-ins'),
    SetRow(
      'Change the password',
      text: 'At least 10 characters.',
      say: _says['pw'],
      children: [
        for (final (i, l) in const ['Current password', 'New password', 'New password again'].indexed)
          Field(controller: _pw[i], label: l, hint: l, secret: true, maxLength: 200),
        Btn('Change', sm: true, onTap: _password),
      ],
    ),
    SetRow(
      'This app',
      text: app.api.base.host,
      children: [Btn('Sign out here', sm: true, onTap: app.signOut)],
    ),
    for (final d in _devices)
      SetRow(
        '${d['client']}${d['current'] == true ? ' (this one)' : ''}',
        text: '${d['kind'] == 'token' ? 'App' : 'Browser'} · last used ${ago(d['used'])}',
        children: [
          if (d['current'] != true)
            Btn(
              'Sign out',
              sm: true,
              onTap: () async {
                await attempt(() => app.api.post('/api/devices/revoke', {'id': d['id']}));
                await _loadDevices();
              },
            ),
        ],
      ),
  ];

  List<Widget> _device(AppState app) {
    final prefs = app.prefs, code = app.boot?.feature('claude_code') ?? false;
    const onOff = [(true, 'On'), (false, 'Off')];
    void set(void Function() f) => app.setPref((_) => f());
    return [
      const SectionTitle('This app'),
      SetRow(
        'Theme',
        children: [
          Seg(const [('dark', 'Dark'), ('light', 'Light')], prefs.theme, (v) => set(() => prefs.theme = v)),
        ],
      ),
      SetRow(
        'Live call: pause that ends your turn',
        text: 'Choose Long if it cuts you off while you think, Short if it feels slow to answer.',
        children: [
          Seg(
            const [('short', 'Short'), ('normal', 'Normal'), ('long', 'Long')],
            prefs.pause,
            (v) => set(() => prefs.pause = v),
          ),
        ],
      ),
      SetRow(
        'Live call: interrupt by talking',
        text: 'Turn off if the agent keeps interrupting itself (it hears its own voice). Tapping the circle always interrupts.',
        children: [Seg(onOff, prefs.talkOver, (v) => set(() => prefs.talkOver = v))],
      ),
      SetRow(
        'Live call: push to talk',
        text: 'For noisy places: it only hears you while you hold the button (or the space bar). You can also switch during a call.',
        children: [
          Seg(const [(false, 'Hands-free'), (true, 'Push to talk')], prefs.ptt, (v) => set(() => prefs.ptt = v)),
        ],
      ),
      SetRow(
        'Live call: face',
        text: 'A small face on the circle that moves with the voice.',
        children: [Seg(onOff, prefs.face, (v) => set(() => prefs.face = v))],
      ),
      if (Native.phone)
        SetRow(
          'Live call: show it in the car',
          text:
              'Tells the phone that a call is going on, so a car or headset can show, mute and end it. '
              'Start the call on the phone. New and not yet tried in real cars.',
          children: [Seg(onOff, prefs.car, (v) => set(() => prefs.car = v))],
        ),
      SetRow(
        'Notifications',
        text:
            'New messages, questions that wait for you, and finished or failed jobs, from all servers. '
            '${Platform.isIOS
                ? app.push.on
                      ? 'Also when the app is closed. A tap opens the conversation.'
                      : 'On an iPhone only while the app is open and for about half a minute after, until this server has the key for iPhone notifications (under Server).'
                : Platform.isAndroid
                ? 'A tap opens the conversation.'
                : 'The app must be running; its window may be minimised.'}',
        children: [
          Seg(onOff, prefs.news, (v) {
            set(() => prefs.news = v);
            app.applyNews();
          }),
        ],
      ),
      if (Platform.isAndroid && prefs.news)
        SetRow(
          'Notifications in the background',
          text:
              'Stays connected when the app is not on the screen, also after you swipe it away. Android shows a small '
              'lasting notification for this, and it uses some battery. After a restart of the phone, open the app '
              'once. If messages come late, set the app’s battery use to “Unrestricted” in Android’s settings.',
          children: [
            Seg(onOff, prefs.background, (v) {
              set(() => prefs.background = v);
              app.applyNews();
            }),
          ],
        ),
      SetRow(
        'Tell me when it is done',
        text: 'After you hang up, the agent finishes its work and you get a notification.',
        children: [
          Seg(onOff, prefs.notify, (v) {
            set(() => prefs.notify = v);
            app.applyNews();
          }),
        ],
      ),
      SetRow(
        'Play voice replies',
        text: 'When an agent answers your voice note in the conversation on screen, play its reply once.',
        children: [Seg(onOff, prefs.autoplay, (v) => set(() => prefs.autoplay = v))],
      ),
      if (code) ...[
        SetRow(
          'Claude Code: show Hermes-internal processes',
          text: 'Processes that Hermes starts for its own work.',
          children: [
            Seg(
              const [(true, 'Show'), (false, 'Hide')],
              prefs.get('claude.internal', false),
              (v) => set(() => prefs.set('claude.internal', v)),
            ),
          ],
        ),
        SetRow(
          'Claude Code: show system entries',
          text: 'Injected context, reminders and notices in transcripts.',
          children: [
            Seg(
              const [(true, 'Show'), (false, 'Hide')],
              prefs.get('claude.showMeta', false),
              (v) => set(() => prefs.set('claude.showMeta', v)),
            ),
          ],
        ),
      ],
    ];
  }

  List<Widget> _connection(AppState app) {
    final br = {...asMap(app.boot?.raw['bridge']), ...asMap(app.status['bridge'])}, on = br['connected'] == true;
    return [
      const SectionTitle('Connection'),
      Panel(
        child: KV([
          (
            'Hermes',
            on
                ? 'connected ${ago(br['connected_at'])}'
                : 'not connected${br['error'] == null ? '' : ': ${br['error']}'}',
          ),
          ('Gateway', br['gateway_url']),
          ('Changes', app.canWrite ? 'allowed' : 'switched off on this server'),
          ('Version', app.boot?.version),
        ]),
      ),
      const SectionTitle('Keyboard'),
      Panel(
        child: Column(
          children: [
            for (final (k, d) in const [
              ('Ctrl/⌘ K', 'Command palette (also “Talk live with…”)'),
              ('Alt 1 – 9', 'Home, Live, Chats and the other pages'),
              ('Mic button', 'Hold to talk, or tap to start and tap again to send'),
              ('/', 'Search the list'),
              ('j / k', 'Next / previous item'),
              ('Enter', 'Send (Shift+Enter for a new line)'),
              ('Esc', 'Stop the running turn · close dialogs'),
              ('M', 'Mute, during a Live call'),
              ('Space', 'Hold to talk, in a Live call with push to talk'),
            ])
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: Row(
                  children: [
                    SizedBox(
                      width: 152,
                      child: Align(alignment: Alignment.centerLeft, child: Kbd(k)),
                    ),
                    Expanded(child: Text(d, style: const TextStyle(fontSize: 13))),
                  ],
                ),
              ),
          ],
        ),
      ),
    ];
  }
}

class _StylePicker extends StatefulWidget {
  const _StylePicker({required this.options, required this.style, required this.custom, required this.onSave});
  final List<(String, String)> options;
  final String style, custom;
  final Future<bool> Function(String style, String custom) onSave;

  @override
  State<_StylePicker> createState() => _StylePickerState();
}

class _StylePickerState extends State<_StylePicker> {
  late String _style = widget.style;

  @override
  void didUpdateWidget(_StylePicker old) {
    super.didUpdateWidget(old);
    if (old.style != widget.style) _style = widget.style;
  }

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Select<String>(
        width: double.infinity,
        label: 'Speaking style',
        value: _style,
        options: widget.options,
        onChanged: (v) {
          setState(() => _style = v);
          if (v != 'custom') unawaited(widget.onSave(v, widget.custom));
        },
      ),
      if (_style == 'custom') ...[
        const SizedBox(height: 8),
        SaveField(
          'Your own speaking style',
          widget.custom,
          'For example: Speak calmly, use simple words, and call me captain.',
          (v) => widget.onSave('custom', v),
          lines: true,
        ),
      ],
    ],
  );
}

/// Searches the voices of Fish Audio; an id can be pasted too.
class _FishPicker extends StatefulWidget {
  const _FishPicker({required this.value, required this.ready, required this.none, required this.onPick});
  final String value, none;
  final bool ready;
  final Future<bool> Function(String id) onPick;

  @override
  State<_FishPicker> createState() => _FishPickerState();
}

class _FishPickerState extends State<_FishPicker> {
  final _q = TextEditingController(), _focus = FocusNode();
  Timer? _soon;
  bool _mine = false;
  int _turn = 0;

  /// Null: closed. Otherwise the voices, or one line of text.
  List<Json>? _voices;
  String _line = '';

  @override
  void initState() {
    super.initState();
    _focus.addListener(() {
      if (_focus.hasFocus && _voices == null) unawaited(_find());
    });
  }

  @override
  void dispose() {
    _soon?.cancel();
    _q.dispose();
    _focus.dispose();
    super.dispose();
  }

  Future<void> _pick(String id) async {
    if (await widget.onPick(id) && mounted) {
      setState(() => _voices = null);
      _q.clear();
      _focus.unfocus();
    }
  }

  Future<void> _find() async {
    final q = _q.text.trim(), turn = ++_turn;
    if (RegExp(r'^[0-9a-f]{32}$').hasMatch(q)) return _pick(q);
    setState(() {
      _voices ??= const [];
      _line = 'Searching…';
    });
    var found = const <Json>[], line = '';
    try {
      found = asMaps(
        (await context.state.api.get('/api/settings/fish-voices', {'q': q, if (_mine) 'mine': '1'}))['voices'],
      );
      if (found.isEmpty) line = 'No voice found.';
    } on ApiException catch (e) {
      line = e.message;
    }
    if (!mounted || turn != _turn) return;
    setState(() {
      _voices = found;
      _line = line;
    });
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal, list = _voices;
    Widget row(String title, String langs, bool on, VoidCallback? tap) => Tap(
      onTap: tap,
      builder: (context, hover) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
        decoration: BoxDecoration(
          color: on
              ? p.accentSoft
              : hover
              ? p.hover
              : null,
          border: Border(bottom: BorderSide(color: p.border)),
        ),
        child: Row(
          children: [
            Expanded(
              child: Text(title, style: TextStyle(fontSize: 13, color: tap == null ? p.muted : p.text)),
            ),
            if (langs.isNotEmpty) Faint(langs, size: 11.5),
          ],
        ),
      ),
    );
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Row(
          children: [
            Expanded(
              child: Field(
                controller: _q,
                focus: _focus,
                enabled: widget.ready,
                label: 'Search Fish Audio voices',
                hint: widget.ready ? 'Search voices or paste an id' : 'Needs a Fish Audio key',
                onChanged: (_) {
                  _soon?.cancel();
                  _soon = Timer(const Duration(milliseconds: 350), _find);
                },
              ),
            ),
            const SizedBox(width: 8),
            Btn(
              'My voices',
              sm: true,
              kind: _mine ? Kind.primary : Kind.plain,
              onTap: !widget.ready
                  ? null
                  : () {
                      _mine = !_mine;
                      unawaited(_find());
                    },
            ),
          ],
        ),
        if (list != null)
          Container(
            margin: const EdgeInsets.only(top: 8),
            constraints: const BoxConstraints(maxHeight: 240),
            clipBehavior: Clip.antiAlias,
            decoration: BoxDecoration(
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: p.border),
            ),
            child: SingleChildScrollView(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  if (widget.value.isNotEmpty) row(widget.none, '', false, () => _pick('')),
                  for (final v in list)
                    row(
                      asText(v['title']),
                      asStrings(v['languages']).join(', '),
                      v['id'] == widget.value,
                      () => _pick(asText(v['id'])),
                    ),
                  if (_line.isNotEmpty) row(_line, '', false, null),
                ],
              ),
            ),
          ),
      ],
    );
  }
}
