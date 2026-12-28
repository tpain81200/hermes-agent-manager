/// Manage: agents, skills, memory, config, system and logs.
library;

import 'dart:async';
import 'dart:convert';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'caps_view.dart' show Filtered, StatCard, byCategory;
import 'dialogs.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';

const manageSections = [
  ('agents', 'Agents', 'user'),
  ('skills', 'Skills', 'book'),
  ('memory', 'Memory', 'memory'),
  ('config', 'Config', 'file'),
  ('system', 'System & logs', 'activity'),
];
const _perProfile = {'skills', 'memory', 'config'};

String _profile(AppState app) =>
    app.router.part(1) ?? app.prefs.get('manage.profile', app.profiles.firstOrNull?.id ?? 'default');

class ManageNav extends StatelessWidget {
  const ManageNav({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, sec = app.router.part(0), p = _profile(app);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const ListHead('Manage'),
        Expanded(
          child: ListView(
            padding: const EdgeInsets.fromLTRB(8, 6, 8, 18),
            children: [
              const GroupLabel('Hermes'),
              for (final (id, label, icon) in manageSections)
                NavItem(
                  label,
                  icon: icon,
                  selected: sec == id,
                  onTap: () => context.go('manage/$id${_perProfile.contains(id) ? '/${enc(p)}' : ''}'),
                ),
              if (_perProfile.contains(sec)) ...[
                const GroupLabel('Profile'),
                for (final a in app.profiles)
                  NavItem(
                    a.label,
                    lead: AgentAvatar(a.id, sm: true),
                    selected: p == a.id,
                    onTap: () => context.go('manage/$sec/${enc(a.id)}'),
                  ),
              ],
            ],
          ),
        ),
      ],
    );
  }
}

class ManageMain extends StatelessWidget {
  const ManageMain({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, r = app.router, sec = r.part(0) ?? 'agents', p = _profile(app);
    if (r.part(0) != null) r.remember();
    if (r.part(1) != null) app.prefs.set('manage.profile', p);
    return switch (sec) {
      'skills' => _Skills(key: ValueKey('skills/$p'), profile: p),
      'memory' => _Memory(key: ValueKey('memory/$p'), profile: p),
      'config' => _Config(profile: p),
      'system' => const _System(),
      _ => const _Agents(),
    };
  }
}

class _Page extends StatelessWidget {
  const _Page(this.section, this.children, {this.profile, this.sub, this.actions = const []});
  final String section;
  final String? profile;
  final Widget? sub;
  final List<Widget> children, actions;

  @override
  Widget build(BuildContext context) {
    final label = manageSections.firstWhere((s) => s.$1 == section).$2;
    return Column(
      children: [
        PaneHead(
          title: profile == null ? label : '$label · ${context.app.labelOf(profile!)}',
          sub: sub,
          actions: actions,
          onBack: () => context.go('manage'),
        ),
        Expanded(child: PaneScroll(children: children)),
      ],
    );
  }
}

class _H3 extends StatelessWidget {
  const _H3(this.icon, this.text, {this.trailing});
  final String icon, text;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 10),
    child: Row(
      children: [
        Ico(icon),
        const SizedBox(width: 8),
        Expanded(
          child: Text(text, style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700)),
        ),
        ?trailing,
      ],
    ),
  );
}

class _Agents extends StatelessWidget {
  const _Agents();

  @override
  Widget build(BuildContext context) {
    final app = context.app;
    return Loader(
      waiting: const _Page('agents', [SkeletonList(n: 4)]),
      load: () async {
        final (a, b) = await (app.api.get('/api/manage/profiles'), app.api.get('/api/manage/system')).wait
            .onError<ParallelWaitError<(Json?, Json?), (AsyncError?, AsyncError?)>>(
              (e, _) => throw (e.errors.$1 ?? e.errors.$2)!.error,
            );
        return {'profiles': a['profiles'], 'gateway': b['gateway']};
      },
      builder: (context, d, _) {
        final gw = asMap(d['gateway']);
        return _Page(
          'agents',
          sub: Text(
            'Gateway ${gw['service']}${gw['uptime'] == null ? '' : ' · up ${duration(gw['uptime'])}'}'
            '${gw['version'] == null ? '' : ' · Hermes v${gw['version']}'}',
          ),
          [
            const SectionTitle('Agents', first: true),
            AutoGrid(min: 330, children: [for (final a in asMaps(d['profiles'])) _card(context, app, a)]),
            const Padding(
              padding: EdgeInsets.only(top: 18),
              child: Faint(
                'Read-only overview. Gateway state comes from the system’s service manager and the gateway’s state file; nothing here restarts or reconfigures it.',
              ),
            ),
          ],
        );
      },
    );
  }

  Widget _card(BuildContext context, AppState app, Json a) {
    final id = asText(a['id']), chat = asMap(a['chat']), u = asMap(a['usage']), u7 = asMap(a['usage_7d']);
    final sets = asMap(a['toolsets']), plats = asStrings(a['platforms']);
    final tools = asStrings(
      sets[chat['platform']] ?? sets.entries.where((e) => app.isChatApp(e.key)).firstOrNull?.value ?? sets['cli'],
    );
    String tokens(Json u) =>
        u['input_tokens'] == null ? '—' : '${compact(u['input_tokens'])} in · ${compact(u['output_tokens'])} out';
    final cached = u['cache_read_tokens'];
    Widget link(String t, String i, String to) => Btn(t, icon: i, sm: true, onTap: () => context.go(to));
    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              AgentAvatar(id, label: asText(a['label'])),
              const SizedBox(width: 8),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Row(
                      children: [
                        Flexible(
                          child: Text(
                            asText(a['label']),
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(fontWeight: FontWeight.w700),
                          ),
                        ),
                        if (a['is_agent'] != true) ...[const SizedBox(width: 8), const Tag('launch profile')],
                      ],
                    ),
                    Faint(asText(a['home']), size: 11.5, fixed: true),
                  ],
                ),
              ),
              const SizedBox(width: 8),
              Tag(a['served'] == true ? 'served' : 'not served', tone: a['served'] == true ? 'running' : 'amber'),
            ],
          ),
          const SizedBox(height: 14),
          KV([
            (
              'Model',
              asText(a['model']).isEmpty ? '—' : '${a['model']}${a['provider'] == null ? '' : '  (${a['provider']})'}',
            ),
            (
              'Platforms',
              plats.isEmpty
                  ? '—'
                  : Wrap(
                      spacing: 4,
                      runSpacing: 4,
                      children: [for (final x in plats) Tag(x, tone: app.isChatApp(x) ? 'chatapp' : null)],
                    ),
            ),
            (
              'Chat app',
              chat.isEmpty
                  ? '—'
                  : Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Dot(chat['state'] == 'connected' ? 'green' : 'red'),
                        const SizedBox(width: 6),
                        Flexible(
                          child: Text(
                            '${app.platformLabel(asText(chat['platform']))} ${chat['state']} · ${chat['at']}',
                          ),
                        ),
                      ],
                    ),
            ),
            (
              'Last chat',
              a['last_chat_activity'] == null
                  ? '—'
                  : '${ago(a['last_chat_activity'])} (${fullStamp(a['last_chat_activity'])})',
            ),
            ('Sessions', asMap(a['sessions_by_source']).entries.map((e) => '${e.key} ${e.value}').join(' · ')),
            ('Tokens (all)', '${tokens(u)}${cached is num && cached > 0 ? ' · ${compact(cached)} cached' : ''}'),
            ('Tokens (7 days)', tokens(u7)),
            ('Approvals', a['approvals']),
            ('Skills · cron', '${a['skills_count']} skills · ${a['cron_count']} cron jobs'),
          ]),
          const SectionTitle('Toolsets', margin: EdgeInsets.fromLTRB(0, 16, 0, 8)),
          Wrap(spacing: 5, runSpacing: 5, children: [for (final t in tools) Tag(t, fixed: true)]),
          const SizedBox(height: 14),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              if (a['is_agent'] == true) link('Open chat', 'chat', 'chats/${enc(id)}'),
              link('Skills', 'book', 'manage/skills/${enc(id)}'),
              link('Memory', 'memory', 'manage/memory/${enc(id)}'),
              link('Config', 'file', 'manage/config/${enc(id)}'),
            ],
          ),
        ],
      ),
    );
  }
}

class _Skills extends StatefulWidget {
  const _Skills({super.key, required this.profile});
  final String profile;

  @override
  State<_Skills> createState() => _SkillsState();
}

class _SkillsState extends State<_Skills> {
  late final AppState _app = context.state;
  String get p => widget.profile;
  Json? _open;
  TextEditingController? _editor;

  /// Reads everything again.
  int _turn = 0;

  @override
  void dispose() {
    _editor?.dispose();
    super.dispose();
  }

  void _stopEditing() {
    _editor?.dispose();
    _editor = null;
  }

  void _back() => setState(() {
    _stopEditing();
    _open = null;
    _turn++;
  });

  Future<void> _new() async {
    final v = await ask(
      context,
      title: 'New skill',
      yes: 'Review',
      fields: const [
        (
          name: 'name',
          label: 'Name',
          hint: 'e.g. weekly-report',
          help: 'Lowercase letters, digits, “-”, “_”, “.”',
          value: '',
        ),
        (name: 'category', label: 'Category (optional)', hint: 'e.g. productivity', help: '', value: ''),
        (name: 'description', label: 'Description', hint: 'When should the agent use this skill?', help: '', value: ''),
      ],
    );
    if (v == null || !mounted) return;
    final cat = v['category']!.trim();
    if (!await confirm(
      context,
      title: 'Create skill “${v['name']}”?',
      text:
          'A new SKILL.md will be added to the ${_app.labelOf(p)} profile${cat.isEmpty ? '' : ' under $cat/'}. '
          'The agent can start using it on its next turn.',
      yes: 'Create skill',
      icon: 'plus',
    )) {
      return;
    }
    if (await attempt(() async {
      final r = await _app.api.post('/api/manage/skill/create', {
        'profile': p, 'name': v['name']!.trim(), 'category': cat.isEmpty ? null : cat,
        'description': v['description'], 'confirm': true, //
      });
      toast('Created skills/${r['path']}', 'ok');
    })) {
      _back();
    }
  }

  @override
  Widget build(BuildContext context) => _open == null ? _list() : _skill(_open!);

  Widget _list() => Loader(
    keys: [p, _turn],
    waiting: _Page('skills', profile: p, const [SkeletonList(n: 4)]),
    load: () => _app.api.get('/api/manage/skills', {'profile': p}),
    builder: (context, d, _) {
      final all = asMaps(d['skills']), can = context.app.canWrite;
      return _Page(
        'skills',
        profile: p,
        sub: Text(
          '${all.length} skills in ~/.hermes/${p == 'default' ? '' : 'profiles/$p/'}skills'
          '${can ? '' : ' · read-only deployment'}',
        ),
        actions: [Btn('New skill', icon: 'plus', sm: true, kind: Kind.primary, onTap: can ? _new : null)],
        [
          Filtered('Filter skills', (context, q) {
            final groups = byCategory(
              all.where((s) => q.isEmpty || '${s['name']} ${s['description']} ${s['path']}'.toLowerCase().contains(q)),
              'uncategorised',
            );
            if (groups.isEmpty) {
              return Empty(
                'book',
                'No skills',
                q.isEmpty ? 'This profile has no skills yet.' : 'Nothing matches your filter.',
              );
            }
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                for (final (i, e) in groups.entries.indexed) ...[
                  SectionTitle(e.key, count: '${e.value.length}', first: i == 0),
                  for (final s in e.value)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 6),
                      child: Item(
                        boxed: true,
                        lead: const Ico('book'),
                        title: asText(s['name']),
                        when: ago(s['mtime']),
                        onTap: () => setState(() => _open = s),
                        meta: [
                          if (s['readonly'] == true)
                            Tag('linked · read-only', tone: 'amber', tip: asText(s['readonly_reason'])),
                          Ell(asText(asText(s['description']).isEmpty ? s['path'] : s['description'])),
                        ],
                      ),
                    ),
                ],
              ],
            );
          }),
        ],
      );
    },
  );

  Widget _skill(Json s) => Loader(
    keys: [p, s['path'], _turn],
    failed: 'Couldn’t open this skill',
    waiting: _Page('skills', profile: p, const [SkeletonList(n: 3)]),
    load: () => _app.api.get('/api/manage/skill', {'profile': p, 'path': asText(s['path'])}),
    builder: (context, d, _) {
      final can = d['writable'] == true, why = asText(s['readonly_reason']), editor = _editor;
      final path = Text('skills/${s['path']}', style: mono(12, color: context.pal.muted));
      if (editor != null) {
        return _Page(
          'skills',
          profile: p,
          sub: path,
          actions: [
            Btn('Cancel', kind: Kind.ghost, sm: true, onTap: () => setState(_stopEditing)),
            Btn('Review changes', icon: 'eye', kind: Kind.primary, sm: true, onTap: () => _save(s, d, editor.text)),
          ],
          [
            const Notice(
              'info',
              'info',
              'Edits change how the agent behaves. You’ll see a diff and confirm before anything is written; a timestamped backup is kept in backups/.',
              margin: EdgeInsets.only(bottom: 12),
            ),
            Field(controller: editor, editor: true, label: 'SKILL.md', minHeight: 420, autofocus: true),
          ],
        );
      }
      final head = asMap(d['frontmatter']);
      return _Page(
        'skills',
        profile: p,
        sub: path,
        actions: [
          Btn(
            'Edit',
            icon: 'edit',
            sm: true,
            tip: can ? null : 'Read-only${why.isEmpty ? '' : ': $why'}',
            onTap: can ? () => setState(() => _editor = TextEditingController(text: asText(d['content']))) : null,
          ),
          Btn('Delete', icon: 'trash', kind: Kind.danger, sm: true, onTap: can ? () => _delete(s, d) : null),
        ],
        [
          Row(
            children: [
              Btn('All skills', icon: 'back', kind: Kind.ghost, sm: true, onTap: _back),
              if (s['readonly'] == true) ...[
                const SizedBox(width: 8),
                Flexible(child: Tag(why.isEmpty ? 'read-only' : why, tone: 'amber')),
              ],
            ],
          ),
          const SizedBox(height: 12),
          KV([for (final e in head.entries) (e.key, e.value)]),
          if (head.isNotEmpty) const SizedBox(height: 14),
          Panel(child: Md(asText(d['content']).replaceFirst(RegExp(r'^---[\s\S]*?\n---\s*\n?'), ''))),
        ],
      );
    },
  );

  Future<void> _save(Json s, Json d, String text) async {
    final body = {'profile': p, 'path': s['path'], 'content': text, 'base_sha256': d['sha256']};
    await attempt(() async {
      final pv = await _app.api.post('/api/manage/skill/preview', body);
      if (pv['changed'] != true) return toast('No changes');
      if (!mounted ||
          !await confirm(
            context,
            title: 'Save changes to “${s['name']}”?',
            body: DiffView(asText(pv['diff'])),
            yes: 'Save skill',
            wide: true,
            icon: 'edit',
          )) {
        return;
      }
      final r = await _app.api.post('/api/manage/skill/save', {...body, 'confirm': true});
      toast('Saved${r['backup'] == null ? '' : ' · backup ${r['backup']}'}', 'ok');
      setState(() {
        _stopEditing();
        _turn++;
      });
    });
  }

  Future<void> _delete(Json s, Json d) async {
    if (!await confirm(
      context,
      title: 'Delete skill “${s['name']}”?',
      text:
          'This changes what the agent can do. The skill folder is moved into backups/, not destroyed, so it can '
          'be put back by hand.',
      yes: 'Delete skill',
      danger: true,
      icon: 'trash',
      require: [asText(s['name'])],
    )) {
      return;
    }
    if (await attempt(() async {
      final r = await _app.api.post('/api/manage/skill/delete', {
        'profile': p,
        'path': s['path'],
        'base_sha256': d['sha256'],
        'confirm': true,
      });
      toast('Deleted. Moved to ${r['moved_to']}', 'ok');
    })) {
      _back();
    }
  }
}

class _Memory extends StatefulWidget {
  const _Memory({super.key, required this.profile});
  final String profile;

  @override
  State<_Memory> createState() => _MemoryState();
}

class _MemoryState extends State<_Memory> {
  late final AppState _app = context.state;
  final _editors = <String, TextEditingController>{};
  static final _mark = RegExp(r'^\s*§\s*$', multiLine: true);
  static List<String> _entries(String s) => s.split(_mark).map((x) => x.trim()).where((x) => x.isNotEmpty).toList();

  @override
  void dispose() {
    for (final c in _editors.values) {
      c.dispose();
    }
    super.dispose();
  }

  void _close(String target) => setState(() => _editors.remove(target)?.dispose());

  Future<void> _save(String target, Json m, Future<void> Function() again) async {
    final body = {
      'profile': widget.profile, 'target': target, 'content': _editors[target]!.text, 'base_sha256': m['sha256'], //
    };
    await attempt(() async {
      final pv = await _app.api.post('/api/manage/memory/preview', body);
      if (pv['changed'] != true) return toast('No changes');
      if (pv['over_limit'] == true) {
        return toast(
          'Over the ${number(pv['limit'])}-character budget (${number(pv['chars'])}). Trim it first.',
          'err',
        );
      }
      if (!mounted ||
          !await confirm(
            context,
            title: 'Save ${m['file']}?',
            text: 'This changes what the agent remembers about you and your setup.',
            body: DiffView(asText(pv['diff'])),
            yes: 'Save memory',
            wide: true,
          )) {
        return;
      }
      final r = await _app.api.post('/api/manage/memory/save', {...body, 'confirm': true});
      toast('Saved${r['backup'] == null ? '' : ' · backup ${r['backup']}'}', 'ok');
      await again();
      _close(target);
    });
  }

  @override
  Widget build(BuildContext context) => Loader(
    keys: [widget.profile],
    waiting: _Page('memory', profile: widget.profile, const [SkeletonList(n: 4)]),
    load: () => _app.api.get('/api/manage/memory', {'profile': widget.profile}),
    builder: (context, d, again) => _Page(
      'memory',
      profile: widget.profile,
      sub: const Text('Core notes injected into every session’s system prompt (frozen at session start).'),
      [
        AutoGrid(
          min: 380,
          fit: true,
          children: [
            for (final t in const ['memory', 'user'])
              _editors[t] == null
                  ? _card(t, asMap(d[t]), d['writable'] == true)
                  : _edit(t, asMap(d[t]), _editors[t]!, again),
          ],
        ),
      ],
    ),
  );

  Widget _card(String target, Json m, bool can) {
    final p = context.pal, entries = _entries(asText(m['content'])), n = asInt(m['chars']) ?? 0;
    final limit = asInt(m['limit']) ?? 1;
    return Panel(
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          _H3(
            target == 'memory' ? 'memory' : 'user',
            asText(m['file']),
            trailing: Btn(
              'Edit',
              icon: 'edit',
              sm: true,
              onTap: can
                  ? () => setState(() => _editors[target] = TextEditingController(text: asText(m['content'])))
                  : null,
            ),
          ),
          Row(
            children: [
              Expanded(
                child: Text('${m['entries']} entries', style: TextStyle(fontSize: 12, color: p.muted)),
              ),
              Text('${number(n)} / ${number(limit)} chars', style: mono(12, color: p.muted)),
            ],
          ),
          const SizedBox(height: 6),
          Meter(n / limit * 100),
          const SizedBox(height: 12),
          if (entries.isEmpty) Faint(m['exists'] == true ? 'Empty.' : 'File does not exist yet.', size: 14),
          for (final e in entries)
            Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 9),
              decoration: BoxDecoration(
                color: p.panel2,
                borderRadius: BorderRadius.circular(9),
                border: Border.all(color: p.border),
              ),
              child: SelectableText(e, style: TextStyle(fontSize: 13, height: 1.5, color: p.text)),
            ),
        ],
      ),
    );
  }

  Widget _edit(String target, Json m, TextEditingController c, Future<void> Function() again) => Panel(
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        _H3('edit', 'Editing ${m['file']}'),
        const Faint(
          'Separate entries with a line containing only §. Running sessions keep the old snapshot until they restart.',
        ),
        const SizedBox(height: 8),
        Field(controller: c, editor: true, label: asText(m['file']), minHeight: 320),
        const SizedBox(height: 10),
        ListenableBuilder(
          listenable: c,
          builder: (context, _) {
            final n = _entries(c.text).join('\n§\n').length, limit = asInt(m['limit']) ?? 1;
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Expanded(child: Text('${number(n)} / ${number(limit)} chars', style: mono(12))),
                    Btn('Cancel', kind: Kind.ghost, sm: true, onTap: () => _close(target)),
                    const SizedBox(width: 8),
                    Btn('Review changes', kind: Kind.primary, sm: true, onTap: () => _save(target, m, again)),
                  ],
                ),
                const SizedBox(height: 6),
                Meter(n / limit * 100),
              ],
            );
          },
        ),
      ],
    ),
  );
}

class _Config extends StatelessWidget {
  const _Config({required this.profile});
  final String profile;

  @override
  Widget build(BuildContext context) {
    final app = context.app;
    return Loader(
      keys: [profile],
      waiting: _Page('config', profile: profile, const [SkeletonList(n: 4)]),
      load: () => app.api.get('/api/manage/config', {'profile': profile}),
      builder: (context, d, _) {
        final s = asMap(d['summary']);
        String t(Object? v) => v is Map || v is List ? jsonEncode(v) : asText(v);
        return _Page(
          'config',
          profile: profile,
          sub: const Text('Read-only. Secrets are redacted; .env values are never shown.'),
          actions: [CopyBtn(() => asText(d['yaml']), label: 'Copy redacted YAML', button: true)],
          [
            Panel(
              margin: const EdgeInsets.only(bottom: 16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const _H3('sliders', 'Summary'),
                  KV([
                    for (final (k, v) in const [
                      ('Model', 'model'),
                      ('Provider', 'provider'),
                      ('Approvals', 'approvals'),
                      ('Timezone', 'timezone'),
                      ('Compression', 'compression'), ('TTS', 'tts'), ('STT', 'stt'), ('Memory', 'memory'), //
                    ])
                      (k, t(s[v])),
                    ('Platforms', asStrings(s['platforms']).join(', ')),
                    ('Webapp', t(s['webapp'])),
                  ]),
                ],
              ),
            ),
            Panel(
              margin: const EdgeInsets.only(bottom: 16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  const _H3('tool', 'Toolsets by platform'),
                  for (final e in asMap(s['toolsets']).entries) ...[
                    Text(
                      e.key.toUpperCase(),
                      style: TextStyle(
                        fontSize: 11,
                        letterSpacing: .77,
                        fontWeight: FontWeight.w600,
                        color: context.pal.faint,
                      ),
                    ),
                    const SizedBox(height: 6),
                    Wrap(
                      spacing: 5,
                      runSpacing: 5,
                      children: [for (final x in asStrings(e.value)) Tag(x, fixed: true)],
                    ),
                    const SizedBox(height: 10),
                  ],
                ],
              ),
            ),
            Fold(
              summary: const [Text('Full config.yaml (redacted, comments removed)')],
              body: (_) =>
                  Padding(padding: const EdgeInsets.only(top: 8), child: Pre(asText(d['yaml']), maxHeight: 700)),
            ),
          ],
        );
      },
    );
  }
}

class _System extends StatelessWidget {
  const _System();

  @override
  Widget build(BuildContext context) {
    final app = context.app;
    return Loader(
      waiting: const _Page('system', [SkeletonList(n: 4)]),
      load: () => app.api.get('/api/manage/system'),
      builder: (context, d, again) {
        final gw = asMap(d['gateway']), disk = asMap(d['disk']), br = asMap(d['bridge']), chat = asMap(gw['chat']);
        final up = gw['service'] == 'active' || gw['pid_alive'] == true, on = br['connected'] == true;
        return _Page(
          'system',
          sub: Text('Hermes gateway ${gw['service']}${gw['version'] == null ? '' : ' · v${gw['version']}'}'),
          actions: [Btn('Refresh', icon: 'refresh', sm: true, onTap: again)],
          [
            AutoGrid(
              children: [
                StatCard(
                  'Gateway',
                  up ? 'Running' : asText(gw['service']),
                  size: 19,
                  dot: up ? 'green' : 'red',
                  foot: '${gw['manager']}: ${gw['service']} · state: ${gw['state'] ?? '—'}',
                ),
                StatCard(
                  'Uptime',
                  duration(gw['uptime']),
                  size: 19,
                  foot: gw['updated_at'] == null ? '' : 'state updated ${ago(gw['updated_at'])}',
                ),
                StatCard(
                  'Web bridge',
                  on ? 'Connected' : 'Disconnected',
                  size: 19,
                  dot: on ? 'green' : 'amber',
                  foot: on
                      ? 'since ${ago(br['connected_at'])} · ${asStrings(br['capabilities']).length} capabilities'
                      : asText(br['error'] ?? (br['token_present'] == true ? 'reconnecting' : 'Hermes is not running')),
                ),
                StatCard(
                  '~/.hermes',
                  disk['hermes_bytes'] == null ? 'measuring…' : bytes(disk['hermes_bytes']),
                  size: 19,
                  foot:
                      'disk: ${bytes(disk['fs_used'])} used of ${bytes(disk['fs_total'])} · ${bytes(disk['fs_free'])} free',
                ),
              ],
            ),
            const SectionTitle('Chat apps'),
            if (chat.values.every((v) => v == null)) const Faint('No chat app is connected.', size: 14),
            AutoGrid(
              children: [
                for (final e in chat.entries)
                  if (e.value is Map)
                    () {
                      final s = asMap(e.value), ok = s['state'] == 'connected';
                      return StatCard(
                        '${app.labelOf(e.key)} · ${app.platformLabel(asText(s['platform']))}',
                        ok ? 'Connected' : 'Disconnected',
                        size: 19,
                        dot: ok ? 'green' : 'red',
                        foot: 'last change ${s['at']}',
                      );
                    }(),
              ],
            ),
            const SectionTitle('Logs', note: '· secrets and phone numbers redacted'),
            const _Logs(),
          ],
        );
      },
    );
  }
}

class _Logs extends StatefulWidget {
  const _Logs();

  @override
  State<_Logs> createState() => _LogsState();
}

class _LogsState extends State<_Logs> {
  late final AppState _app = context.state;
  String _name = 'gateway', _level = '', _q = '', _file = '';
  List<String>? _lines;
  final _scroll = ScrollController();

  @override
  void initState() {
    super.initState();
    unawaited(_load());
  }

  @override
  void dispose() {
    _scroll.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final name = _name;
    List<String> lines;
    try {
      final d = await _app.api.get('/api/manage/logs', {'name': name, 'n': '200'});
      lines = asStrings(d['lines']);
      _file = asText(d['file']);
    } on ApiException catch (e) {
      lines = [e.message];
    }
    if (mounted && name == _name) setState(() => _lines = lines);
  }

  @override
  Widget build(BuildContext context) {
    final p = context.pal;
    final level = switch (_level) {
      'ERROR' => RegExp(' (ERROR|CRITICAL) '),
      'WARNING' => RegExp(' (WARNING|ERROR|CRITICAL) '),
      _ => null,
    };
    final shown = _lines
        ?.where((l) => (_q.isEmpty || l.toLowerCase().contains(_q)) && (level == null || level.hasMatch(l)))
        .toList();
    Color color(String l) => switch (RegExp(' (DEBUG|INFO|WARNING|ERROR|CRITICAL) ').firstMatch(l)?[1]) {
      'WARNING' => p.amber,
      'ERROR' || 'CRITICAL' => p.red,
      'DEBUG' => p.faint,
      _ => p.text2,
    };
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 8,
          crossAxisAlignment: WrapCrossAlignment.center,
          children: [
            Select(
              chip: true,
              label: 'Log',
              value: _name,
              options: const [('gateway', 'gateway.log'), ('errors', 'errors.log'), ('agent', 'agent.log')],
              onChanged: (v) {
                setState(() => _name = v);
                unawaited(_load());
              },
            ),
            Select(
              chip: true,
              label: 'Level',
              value: _level,
              options: const [('', 'All levels'), ('WARNING', 'Warnings+'), ('ERROR', 'Errors')],
              onChanged: (v) => setState(() => _level = v),
            ),
            SizedBox(
              width: context.phone ? double.infinity : 560,
              child: SearchBox('Filter lines', onChanged: (v) => setState(() => _q = v.toLowerCase())),
            ),
            Faint(_file, size: 11.5, fixed: true),
          ],
        ),
        const SizedBox(height: 10),
        Container(
          constraints: BoxConstraints(maxHeight: MediaQuery.sizeOf(context).height * .6),
          decoration: BoxDecoration(
            color: p.codeBg,
            borderRadius: BorderRadius.circular(10),
            border: Border.all(color: p.border),
          ),
          // Newest at the bottom, and that is where it starts.
          child: SingleChildScrollView(
            controller: _scroll,
            reverse: true,
            padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
            child: SizedBox(
              width: double.infinity,
              child: SelectableText.rich(
                TextSpan(
                  style: mono(11.5, color: p.text2, height: 1.6),
                  children: [
                    if (shown == null)
                      const TextSpan(text: 'Loading…')
                    else if (shown.isEmpty)
                      TextSpan(
                        text: 'No lines.',
                        style: TextStyle(color: p.faint),
                      )
                    else
                      for (final (i, l) in shown.indexed)
                        TextSpan(
                          text: i == 0 ? l : '\n$l',
                          style: TextStyle(color: color(l)),
                        ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }
}
