import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/models.dart';
import '../live/live_core.dart';
import 'common.dart';

class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  Json? _s;
  String? _error;
  final _key = TextEditingController();
  bool _busy = false;

  late final Api _api = AppScope.read(context).notifier!.api;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void dispose() {
    _key.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final s = await _api.get('/api/settings');
      if (mounted) {
        setState(() {
          _s = s;
          _error = null;
        });
      }
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
  }

  Future<void> _run(Future<void> Function() action, [String? done]) async {
    setState(() => _busy = true);
    final ok = await attempt(context, action);
    if (!mounted) return;
    setState(() => _busy = false);
    if (ok && done != null) say(context, done);
  }

  Future<void> _change(Json change) => _run(() async {
        final s = await _api.post('/api/settings', change);
        // Some servers answer with a short receipt only.
        if (s['voice'] is Map && mounted) {
          setState(() => _s = s);
        } else {
          await _load();
        }
      });

  Future<void> _saveKey() => _run(() async {
        final key = _key.text.trim();
        if (key.isEmpty) throw ApiException('Paste the key first.');
        await _api.post('/api/settings/fish-key', {'key': key});
        _key.clear();
        await _load();
        final t = await _api.post('/api/settings/fish-test', {});
        if (t['ok'] != true) throw ApiException('Key saved, but the test failed: ${asText(t['error'])}');
      }, 'Key saved. Fish Audio works.');

  Future<void> _removeKey() async {
    if (!await confirm(context, 'Remove the key?', 'Agents will speak with the local voice.', 'Remove')) return;
    if (!mounted) return;
    await _run(() async {
      await _api.post('/api/settings/fish-key', {'key': ''});
      await _load();
    }, 'Key removed.');
  }

  /// [agent] null: the voice of all agents without one of their own.
  Future<void> _pickVoice(String? agent, String current) async {
    final pick = await showDialog<String>(
        context: context, builder: (_) => _VoiceDialog(api: _api, current: current, forAgent: agent != null));
    if (pick == null || !mounted) return;
    await _change(agent == null
        ? {'voice': {'fish_voice': pick}}
        : {'agents': {agent: {'fish_voice': pick}}});
  }

  Future<void> _askText(String title, String value, Future<void> Function(String v) save) async {
    final v = await showDialog<String>(context: context, builder: (_) => _TextDialog(title: title, value: value));
    if (v != null && mounted) await save(v);
  }

  Widget _section(String title, List<Widget> children) => Padding(
        padding: const EdgeInsets.only(bottom: 20),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Padding(
            padding: const EdgeInsets.only(left: 4, bottom: 8),
            child: Text(title, style: Theme.of(context).textTheme.titleMedium),
          ),
          Card(
              clipBehavior: Clip.antiAlias,
              child: Padding(padding: const EdgeInsets.symmetric(vertical: 6), child: Column(children: children))),
        ]),
      );

  Widget _choice<T>(String title, String? help, T value, Map<T, String> options, void Function(T v)? pick) => ListTile(
        title: Text(title),
        subtitle: help == null ? null : Text(help),
        trailing: SizedBox(
          width: 150,
          child: DropdownButton<T>(
            isExpanded: true,
            value: options.containsKey(value) ? value : null,
            underline: const SizedBox.shrink(),
            items: [
              for (final e in options.entries)
                DropdownMenuItem(value: e.key, child: Text(e.value, overflow: TextOverflow.ellipsis)),
            ],
            onChanged: pick == null || _busy ? null : (v) => v == null ? null : pick(v),
          ),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final p = app.prefs;
    return RefreshIndicator(
      onRefresh: _load,
      child: ListView(padding: const EdgeInsets.all(16), children: [
        Padding(
          padding: const EdgeInsets.only(top: 8, bottom: 16),
          child: Text('Settings', style: Theme.of(context).textTheme.headlineSmall),
        ),
        if (_error != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 16),
            child: Row(children: [
              Expanded(child: Text(_error!)),
              TextButton(onPressed: _load, child: const Text('Try again')),
            ]),
          ),
        if (_s != null) ..._server(app.agents),
        _section('Live calls on this device', [
          _choice(
              'Pause that ends your turn',
              'Long if it cuts you off, Short if it feels slow.',
              p.pause,
              {for (final t in TurnPause.values) t.name: t.label},
              (v) => app.setPref((p) => p.pause = v)),
          SwitchListTile(
              title: const Text('Interrupt by talking'),
              subtitle: const Text(
                  'Turn off if the agent interrupts itself. On Linux and Windows use headphones with this. '
                  'Tapping the circle always works.'),
              value: p.talkOver,
              onChanged: (v) => app.setPref((p) => p.talkOver = v)),
        ]),
        _section('App', [
          _choice('Theme', null, p.theme, const {'dark': 'Dark', 'light': 'Light', 'system': 'Same as device'},
              (v) => app.setPref((p) => p.theme = v)),
          SwitchListTile(
              title: const Text('Play spoken answers to voice notes'),
              value: p.autoplay,
              onChanged: (v) => app.setPref((p) => p.autoplay = v)),
        ]),
        _section('Server', [
          ListTile(
              title: const Text('Address'),
              subtitle: Text('${app.api.base}${app.boot == null ? '' : '  ·  version ${app.boot!.version}'}')),
          ListTile(
              title: const Text('Signed-in devices'),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => showDialog<void>(context: context, builder: (_) => _DevicesDialog(_api))),
          ListTile(
              title: const Text('Change password'),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => showDialog<void>(context: context, builder: (_) => const _PasswordDialog())),
          ListTile(
              title: Text('Sign out', style: TextStyle(color: Theme.of(context).colorScheme.error)),
              onTap: () async {
                if (await confirm(context, 'Sign out?', 'You will need the password to come back.', 'Sign out')) {
                  await app.signOut();
                }
              }),
        ]),
      ]),
    );
  }

  List<Widget> _server(List<Agent> agents) {
    final s = _s!;
    final voice = asMap(s['voice']), options = asMap(s['options']), stt = asMap(s['stt']);
    final hasKey = asMap(voice['fish_key'])['set'] == true;
    final conf = asMap(s['agents']);
    const engines = {'auto': 'Automatic', 'fish': 'Fish Audio', 'piper': 'Local voice'};
    final piper = asMaps(options['piper_voices']);
    final piperNow = asText(voice['piper_voice']);
    final models = asStrings(stt['models']);
    return [
      if (_busy) const LinearProgressIndicator(),
      _section('Voice', [
        ListTile(
          title: const Text('Fish Audio API key'),
          subtitle: Text(hasKey
              ? 'A key is stored on your server. Paste a new one to replace it.'
              : 'Paste a key from fish.audio for natural voices. It is stored on your server only.'),
          trailing: hasKey
              ? TextButton(onPressed: _busy ? null : _removeKey, child: const Text('Remove'))
              : null,
        ),
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: Row(children: [
            Expanded(
              child: TextField(
                key: const Key('fish-key'),
                controller: _key,
                obscureText: true,
                autocorrect: false,
                enableSuggestions: false,
                decoration: const InputDecoration(hintText: 'Paste key', isDense: true),
              ),
            ),
            const SizedBox(width: 8),
            FilledButton(onPressed: _busy ? null : _saveKey, child: const Text('Save')),
          ]),
        ),
        _choice(
            'Speak with',
            'Automatic uses Fish Audio when it can and the local voice otherwise.',
            asText(voice['engine']),
            {for (final e in asStrings(options['engines'])) e: engines[e] ?? e},
            (v) => _change({'voice': {'engine': v}})),
        ListTile(
          title: const Text('Fish Audio voice'),
          subtitle: Text(asText(voice['fish_voice']).isEmpty ? 'Not chosen' : asText(voice['fish_voice'])),
          trailing: const Icon(Icons.chevron_right),
          onTap: () => _pickVoice(null, asText(voice['fish_voice'])),
        ),
        if (piper.isNotEmpty)
          _choice(
              'Local voice',
              'A voice that is not on the server yet is downloaded first.',
              piperNow,
              {
                '': 'Automatic',
                for (final v in piper)
                  asText(v['id']): '${asText(v['label'])}${v['installed'] == true ? '' : ' (download)'}',
              },
              (v) => _run(() async {
                    if (v.isNotEmpty && piper.any((x) => x['id'] == v && x['installed'] != true)) {
                      await _api.post('/api/settings/piper-voice', {'id': v}, timeout: const Duration(minutes: 5));
                    }
                    await _api.post('/api/settings', {'voice': {'piper_voice': v}});
                    await _load();
                  })),
        if (models.isNotEmpty)
          _choice(
              'Speech to text',
              'Larger models hear better but are slower.',
              asText(stt['model']),
              {for (final m in models) m: m},
              (v) => _run(() async {
                    await _api.post('/api/settings/stt', {'model': v}, timeout: const Duration(minutes: 5));
                    await _load();
                  })),
      ]),
      _section('Agents', [
        for (final a in agents)
          ExpansionTile(
            leading: AgentAvatar(a, size: 34),
            title: Text(a.label),
            shape: const Border(),
            children: [
              ListTile(
                title: const Text('Name'),
                subtitle: Text(a.label),
                trailing: const Icon(Icons.edit_outlined),
                onTap: () => _askText('Name of this agent', a.label,
                    (v) => _change({'agents': {a.id: {'label': v}}})),
              ),
              ListTile(
                title: const Text('Fish Audio voice'),
                subtitle: Text(asText(asMap(conf[a.id])['fish_voice']).isEmpty
                    ? 'Same as above'
                    : asText(asMap(conf[a.id])['fish_voice'])),
                trailing: const Icon(Icons.chevron_right),
                onTap: () => _pickVoice(a.id, asText(asMap(conf[a.id])['fish_voice'])),
              ),
            ],
          ),
      ]),
    ];
  }
}

class _TextDialog extends StatefulWidget {
  const _TextDialog({required this.title, required this.value});
  final String title, value;

  @override
  State<_TextDialog> createState() => _TextDialogState();
}

class _TextDialogState extends State<_TextDialog> {
  late final _c = TextEditingController(text: widget.value);

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: Text(widget.title),
        content: TextField(controller: _c, autofocus: true, onSubmitted: (v) => Navigator.pop(context, v.trim())),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.pop(context, _c.text.trim()), child: const Text('Save')),
        ],
      );
}

/// Search Fish Audio voices, or paste a voice id.
class _VoiceDialog extends StatefulWidget {
  const _VoiceDialog({required this.api, required this.current, required this.forAgent});
  final Api api;
  final String current;
  final bool forAgent;

  @override
  State<_VoiceDialog> createState() => _VoiceDialogState();
}

class _VoiceDialogState extends State<_VoiceDialog> {
  final _q = TextEditingController();
  List<Json> _voices = [];
  bool _mine = false, _busy = false;
  String? _error;
  static final _id = RegExp(r'^[0-9a-f]{32}$');

  @override
  void initState() {
    super.initState();
    unawaited(_search());
  }

  @override
  void dispose() {
    _q.dispose();
    super.dispose();
  }

  Future<void> _search() async {
    setState(() => _busy = true);
    try {
      final j = await widget.api.get('/api/settings/fish-voices', {'q': _q.text.trim(), if (_mine) 'mine': '1'});
      if (mounted) {
        setState(() {
          _voices = asMaps(j['voices']);
          _error = null;
        });
      }
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final typed = _q.text.trim();
    return AlertDialog(
      title: const Text('Choose a voice'),
      content: SizedBox(
        width: 460,
        height: 460,
        child: Column(children: [
          TextField(
            controller: _q,
            onChanged: (_) => setState(() {}),
            onSubmitted: (_) => _search(),
            decoration: InputDecoration(
                hintText: 'Search, or paste a voice id',
                suffixIcon: IconButton(tooltip: 'Search', onPressed: _search, icon: const Icon(Icons.search))),
          ),
          SwitchListTile(
              title: const Text('Only my own voices'),
              value: _mine,
              onChanged: (v) {
                _mine = v;
                unawaited(_search());
              }),
          if (_busy) const LinearProgressIndicator(),
          if (_error != null) Padding(padding: const EdgeInsets.all(8), child: Text(_error!)),
          Expanded(
            child: ListView(children: [
              if (_id.hasMatch(typed))
                ListTile(
                    leading: const Icon(Icons.tag),
                    title: const Text('Use this voice id'),
                    onTap: () => Navigator.pop(context, typed)),
              if (widget.current.isNotEmpty)
                ListTile(
                    leading: const Icon(Icons.restart_alt),
                    title: Text(widget.forAgent ? 'Same as the other agents' : 'No voice chosen'),
                    onTap: () => Navigator.pop(context, '')),
              for (final v in _voices)
                ListTile(
                  title: Text(asText(v['title'])),
                  subtitle: Text(asStrings(v['languages']).join(', ')),
                  trailing: v['id'] == widget.current ? const Icon(Icons.check) : null,
                  onTap: () => Navigator.pop(context, asText(v['id'])),
                ),
            ]),
          ),
        ]),
      ),
      actions: [TextButton(onPressed: () => Navigator.pop(context), child: const Text('Close'))],
    );
  }
}

class _DevicesDialog extends StatefulWidget {
  const _DevicesDialog(this.api);
  final Api api;

  @override
  State<_DevicesDialog> createState() => _DevicesDialogState();
}

class _DevicesDialogState extends State<_DevicesDialog> {
  List<Json>? _devices;

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  Future<void> _load() async {
    List<Json> d = [];
    await attempt(context, () async => d = asMaps((await widget.api.get('/api/devices'))['devices']));
    if (mounted) setState(() => _devices = d);
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: const Text('Signed-in devices'),
        content: SizedBox(
          width: 420,
          child: _devices == null
              ? const Center(heightFactor: 2, child: CircularProgressIndicator())
              : SingleChildScrollView(
                  child: Column(mainAxisSize: MainAxisSize.min, children: [
                    for (final d in _devices!)
                      ListTile(
                        title: Text(asText(d['client']).isEmpty ? 'Unknown' : asText(d['client'])),
                        subtitle: Text(
                            d['current'] == true ? 'This device' : 'Last used ${shortTime(asTime(d['used']))}'),
                        trailing: d['current'] == true
                            ? null
                            : TextButton(
                                onPressed: () async {
                                  await attempt(context,
                                      () => widget.api.post('/api/devices/revoke', {'id': d['id']}));
                                  await _load();
                                },
                                child: const Text('Sign out')),
                      ),
                  ]),
                ),
        ),
        actions: [TextButton(onPressed: () => Navigator.pop(context), child: const Text('Close'))],
      );
}

class _PasswordDialog extends StatefulWidget {
  const _PasswordDialog();

  @override
  State<_PasswordDialog> createState() => _PasswordDialogState();
}

class _PasswordDialogState extends State<_PasswordDialog> {
  final _old = TextEditingController(), _new = TextEditingController(), _again = TextEditingController();
  String? _error;
  bool _busy = false;

  @override
  void dispose() {
    _old.dispose();
    _new.dispose();
    _again.dispose();
    super.dispose();
  }

  Future<void> _save() async {
    if (_new.text != _again.text) return setState(() => _error = 'The new passwords are not the same.');
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await AppScope.read(context).notifier!.changePassword(_old.text, _new.text);
      if (!mounted) return;
      say(context, 'Password changed. Other devices were signed out.');
      Navigator.pop(context);
    } on ApiException catch (e) {
      if (mounted) {
        setState(() {
          _busy = false;
          _error = e.message;
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) => AlertDialog(
        title: const Text('Change password'),
        content: Column(mainAxisSize: MainAxisSize.min, children: [
          for (final (c, label) in [(_old, 'Current password'), (_new, 'New password'), (_again, 'New password again')])
            Padding(
              padding: const EdgeInsets.only(bottom: 10),
              child: TextField(controller: c, obscureText: true, decoration: InputDecoration(labelText: label)),
            ),
          if (_error != null) Text(_error!, style: TextStyle(color: Theme.of(context).colorScheme.error)),
        ]),
        actions: [
          TextButton(onPressed: () => Navigator.pop(context), child: const Text('Cancel')),
          FilledButton(onPressed: _busy ? null : _save, child: const Text('Change')),
        ],
      );
}
