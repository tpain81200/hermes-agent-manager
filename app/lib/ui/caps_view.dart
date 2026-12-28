/// Capabilities: what each agent can do. Every change goes through Hermes and asks first.
library;

import 'dart:async';
import 'dart:convert';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/models.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';

const _sections = [
  ('overview', 'Overview', 'activity'),
  ('skills', 'Installed skills', 'book'),
  ('discover', 'Discover skills', 'search'),
  ('create', 'Create a skill', 'plus'),
  ('toolsets', 'Toolsets', 'tool'),
  ('mcp', 'MCP servers', 'cpu'),
  ('plugins', 'Plugins', 'layers'),
  ('platforms', 'Platforms', 'bubble'),
];

String _profile(AppState app) =>
    app.router.part(0) ?? app.prefs.get('caps.profile', app.profiles.firstOrNull?.id ?? 'default');

class CapsNav extends StatelessWidget {
  const CapsNav({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = _profile(app), sec = app.router.part(1);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const ListHead('Capabilities'),
        Expanded(
          child: ListView(
            padding: const EdgeInsets.fromLTRB(8, 6, 8, 18),
            children: [
              const GroupLabel('Agent'),
              for (final a in app.profiles)
                NavItem(
                  a.label,
                  lead: AgentAvatar(a.id, sm: true),
                  selected: p == a.id,
                  onTap: () => context.go('caps/${enc(a.id)}/${sec ?? 'overview'}'),
                ),
              GroupLabel(app.labelOf(p)),
              for (final (id, label, icon) in _sections)
                NavItem(label, icon: icon, selected: sec == id, onTap: () => context.go('caps/${enc(p)}/$id')),
            ],
          ),
        ),
      ],
    );
  }
}

class CapsMain extends StatelessWidget {
  const CapsMain({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, r = app.router, p = _profile(app), sec = r.part(1) ?? 'overview';
    app.prefs.set('caps.profile', p);
    if (r.part(1) != null) r.remember();
    final id = sec == 'discover' && r.parts.length > 2 ? r.parts.skip(2).join('/') : null;
    if (id != null) return _HubSkill(profile: p, id: id);
    Widget page(Widget Function(BuildContext, Json, VoidCallback) body, String Function(Json) sub) => Loader(
      keys: [p, sec],
      load: () => app.api.get('/api/caps/overview', {'profile': p}),
      waiting: _CapsPage(p, sec, null, const [SkeletonList(n: 4)]),
      builder: (context, d, again) => _CapsPage(p, sec, Text(sub(d)), [
        for (final e in asMap(d['errors']).entries)
          Notice('warn', 'alert', '${e.key}: ${e.value}', margin: const EdgeInsets.only(bottom: 10)),
        body(context, d, () => unawaited(again())),
      ]),
    );
    return switch (sec) {
      'skills' => page(
        (_, d, again) => _Skills(p, asMaps(d['skills']), again),
        (d) => '${asMaps(d['skills']).length} skills · disabled skills stay installed but the agent won’t load them',
      ),
      'discover' => _Discover(profile: p),
      'create' => _Create(profile: p),
      'toolsets' => page(
        (_, d, again) => _Toolsets(p, d, again),
        (_) => 'Which tool groups the agent gets on each platform. Saved through Hermes’ config API.',
      ),
      'mcp' => page(
        (_, d, again) => _Mcp(p, asMaps(d['mcp']), again),
        (_) => 'Model Context Protocol servers configured for this agent.',
      ),
      'plugins' => page((_, d, again) => _Plugins(p, asMaps(d['plugins']), again), (d) {
        final all = asMaps(d['plugins']);
        return '${all.where((x) => x['enabled'] == true).length} of ${all.length} enabled';
      }),
      'platforms' => page(
        (_, d, _) => _Platforms(asMaps(d['messaging'])),
        (_) => 'Messaging platforms this agent is connected to (read-only here; credentials are never shown).',
      ),
      _ => page((_, d, _) => _Overview(p, d), (_) => 'What this agent can do right now, read from Hermes.'),
    };
  }
}

class _CapsPage extends StatelessWidget {
  const _CapsPage(this.profile, this.section, this.sub, this.children, {this.actions = const []});
  final String profile, section;
  final Widget? sub;
  final List<Widget> children, actions;

  @override
  Widget build(BuildContext context) => Column(
    children: [
      PaneHead(
        title: '${_sections.firstWhere((s) => s.$1 == section).$2} · ${context.app.labelOf(profile)}',
        sub: sub,
        avatar: AgentAvatar(profile),
        actions: actions,
        onBack: () => context.go('caps'),
      ),
      Expanded(child: PaneScroll(children: children)),
    ],
  );
}

class CapRow extends StatelessWidget {
  const CapRow({
    super.key,
    required this.name,
    this.tags = const [],
    this.text = '',
    this.small,
    this.wrap = false,
    this.trailing,
    this.onTap,
    this.textColor,
  });
  final String name, text;
  final List<Widget> tags;
  final String? small;
  final bool wrap;
  final Widget? trailing;
  final VoidCallback? onTap;
  final Color? textColor;

  @override
  Widget build(BuildContext context) => Panel(
    radius: 11,
    margin: const EdgeInsets.only(bottom: 6),
    padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 11),
    onTap: onTap,
    child: Row(
      children: [
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Wrap(
                spacing: 7,
                runSpacing: 3,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text(name, style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w600)),
                  ...tags,
                ],
              ),
              if (text.isNotEmpty)
                Padding(
                  padding: const EdgeInsets.only(top: 3),
                  child: Text(
                    text,
                    maxLines: wrap ? null : 1,
                    overflow: wrap ? null : TextOverflow.ellipsis,
                    style: TextStyle(fontSize: 12.5, color: textColor ?? context.pal.muted),
                  ),
                ),
              if (small != null)
                Padding(
                  padding: const EdgeInsets.only(top: 3),
                  child: Text(
                    small!,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: mono(11, color: context.pal.faint),
                  ),
                ),
            ],
          ),
        ),
        if (trailing != null) ...[const SizedBox(width: 14), trailing!],
      ],
    ),
  );
}

class StatCard extends StatelessWidget {
  const StatCard(this.label, this.value, {super.key, this.foot = '', this.dot, this.size = 22, this.onTap});
  final String label, value, foot;
  final String? dot;
  final double size;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Panel(
    onTap: onTap,
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(label, style: TextStyle(fontSize: 11.5, color: context.pal.muted)),
        const SizedBox(height: 2),
        Row(
          children: [
            if (dot != null) ...[Dot(dot!), const SizedBox(width: 9)],
            Flexible(
              child: Text(
                value,
                style: TextStyle(fontSize: size, height: 1.5, fontWeight: FontWeight.w700, letterSpacing: -.2),
              ),
            ),
          ],
        ),
        if (foot.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Faint(foot)),
      ],
    ),
  );
}

class _Overview extends StatelessWidget {
  const _Overview(this.p, this.d);
  final String p;
  final Json d;

  @override
  Widget build(BuildContext context) {
    final app = context.app, skills = asMaps(d['skills']), sets = asMap(d['platform_toolsets']);
    final plugins = asMaps(d['plugins']), mcp = asMaps(d['mcp']);
    final chat = sets.keys.where(app.isChatApp).firstOrNull ?? 'cli';
    final on = asStrings(asMap(sets[chat])['enabled']);
    final plats = asMaps(d['messaging']).where((x) => x['enabled'] == true || x['configured'] == true);
    int count(List<Json> l) => l.where((x) => x['enabled'] == true).length;
    VoidCallback open(String s) =>
        () => context.go('caps/${enc(p)}/$s');
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        AutoGrid(
          children: [
            StatCard(
              'Skills',
              '${count(skills)} / ${skills.length}',
              foot: 'enabled / installed',
              onTap: open('skills'),
            ),
            StatCard(
              '${app.platformLabel(chat)} toolsets',
              '${on.length}',
              foot: on.take(6).join(', '),
              onTap: open('toolsets'),
            ),
            StatCard(
              'MCP servers',
              '${mcp.length}',
              foot: mcp.isEmpty ? 'none configured' : mcp.map((m) => m['name']).join(', '),
              onTap: open('mcp'),
            ),
            StatCard(
              'Plugins',
              '${count(plugins)} / ${plugins.length}',
              foot: 'enabled / available',
              onTap: open('plugins'),
            ),
            StatCard(
              'Platforms',
              '${plats.length}',
              foot: plats.isEmpty
                  ? 'none'
                  : plats
                        .map((x) {
                          final s = asText(x['state']);
                          return '${x['name']}${s.isEmpty || s == 'running' || s == 'connected' ? '' : ' (${s.replaceAll('_', ' ')})'}';
                        })
                        .join(', '),
              onTap: open('platforms'),
            ),
          ],
        ),
        const SectionTitle('Add capabilities'),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            Btn('Search the skills hub', icon: 'search', onTap: open('discover')),
            Btn('Create a skill', icon: 'plus', onTap: open('create')),
          ],
        ),
      ],
    );
  }
}

/// A search box that filters what is under it.
class Filtered extends StatefulWidget {
  const Filtered(this.hint, this.builder, {super.key});
  final String hint;
  final Widget Function(BuildContext context, String query) builder;

  @override
  State<Filtered> createState() => _FilteredState();
}

class _FilteredState extends State<Filtered> {
  String _q = '';

  @override
  Widget build(BuildContext context) => Column(
    crossAxisAlignment: CrossAxisAlignment.stretch,
    children: [
      Align(
        alignment: Alignment.centerLeft,
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 420),
          child: SearchBox(widget.hint, onChanged: (v) => setState(() => _q = v.trim().toLowerCase())),
        ),
      ),
      const SizedBox(height: 14),
      widget.builder(context, _q),
    ],
  );
}

/// Grouped by category, sorted by name.
Map<String, List<Json>> byCategory(Iterable<Json> all, String other) {
  final m = <String, List<Json>>{};
  for (final s in all) {
    final c = asText(s['category']);
    m.putIfAbsent(c.isEmpty ? other : c, () => []).add(s);
  }
  return {for (final k in m.keys.toList()..sort()) k: m[k]!};
}

class _Skills extends StatelessWidget {
  const _Skills(this.p, this.all, this.again);
  final String p;
  final List<Json> all;
  final VoidCallback again;

  Future<void> _set(BuildContext context, Json s, bool on) async {
    final app = context.state, name = s['name'], who = app.labelOf(p);
    if (!await confirm(
      context,
      title: '${on ? 'Enable' : 'Disable'} “$name”?',
      text: on
          ? '$who will be able to load this skill again.'
          : '$who will stop loading this skill. It stays installed and can be turned back on.',
      yes: on ? 'Enable' : 'Disable',
      danger: !on,
    )) {
      return;
    }
    if (await attempt(
      () => app.api.post('/api/caps/skill/toggle', {'profile': p, 'name': name, 'enabled': on, 'confirm': true}),
    )) {
      toast('$name ${on ? 'enabled' : 'disabled'}', 'ok');
      again();
    }
  }

  @override
  Widget build(BuildContext context) {
    final can = context.app.canWrite;
    return Filtered('Filter skills', (context, q) {
      final groups = byCategory(
        all.where((s) => q.isEmpty || '${s['name']} ${s['description']} ${s['category']}'.toLowerCase().contains(q)),
        'uncategorised',
      );
      return Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (groups.isEmpty) const Faint('No skills match.', size: 14),
          for (final (i, e) in groups.entries.indexed) ...[
            SectionTitle(e.key, count: '${e.value.length}', first: i == 0),
            for (final s in e.value)
              CapRow(
                name: asText(s['name']),
                tags: [
                  if (asText(s['provenance']).isNotEmpty) Tag(asText(s['provenance'])),
                  if (s['locked'] == true) const Tag('locked', tone: 'amber'),
                ],
                text: asText(s['description']),
                trailing: Toggle(
                  s['enabled'] == true,
                  label: asText(s['name']),
                  onChanged: !can || s['name'] == 'hermes-agent' ? null : (v) => _set(context, s, v),
                ),
              ),
          ],
        ],
      );
    });
  }
}

String? _trust(Object? t) => switch (t) {
  'builtin' || 'official' => 'running',
  'trusted' => 'accent',
  'community' => 'amber',
  _ => null,
};

class _Discover extends StatefulWidget {
  const _Discover({required this.profile});
  final String profile;

  @override
  State<_Discover> createState() => _DiscoverState();
}

class _DiscoverState extends State<_Discover> {
  late final AppState _app = context.state;
  late String _q = _app.prefs.get('caps.q', ''), _source = _app.prefs.get('caps.source', 'all');
  late String _asked = _q, _askedSource = _source;
  final _ident = TextEditingController();

  @override
  void dispose() {
    _ident.dispose();
    super.dispose();
  }

  void _search() {
    _app.prefs
      ..set('caps.q', _q)
      ..set('caps.source', _source);
    setState(() {
      _asked = _q;
      _askedSource = _source;
    });
  }

  void _open(String id) => id.isEmpty ? null : context.go('caps/${enc(widget.profile)}/discover/${enc(id)}');

  Widget _row(Json r) => CapRow(
    name: asText(r['name']),
    tags: [
      Tag(asText(r['trust_level'] ?? 'unknown trust'), tone: _trust(r['trust_level'])),
      Tag(asText(r['source'])),
      if (r['installed'] == true) const Tag('installed', tone: 'running'),
    ],
    text: asText(r['description']),
    small: asText(r['identifier']),
    trailing: const Ico('chev'),
    onTap: () => _open(asText(r['identifier'])),
  );

  @override
  Widget build(BuildContext context) => _CapsPage(
    widget.profile,
    'discover',
    const Text(
      'Search Hermes’ public skills hub and the official optional-skills catalog. Searches run inside Hermes; '
      'nothing installs without your confirmation.',
    ),
    [
      Row(
        children: [
          Expanded(
            child: SearchBox(
              'Search skills, e.g. “calendar”, “pdf”, “home assistant”',
              value: _q,
              onChanged: (v) => _q = v.trim(),
              onSubmitted: (_) => _search(),
            ),
          ),
          const SizedBox(width: 8),
          Select(
            chip: true,
            label: 'Source',
            value: _source,
            options: [
              for (final s in const [
                'all', 'official', 'skills-sh', 'github', 'clawhub', 'lobehub', 'well-known', 'browse-sh',
                'anthropic', 'openai', 'huggingface', //
              ])
                (s, s == 'all' ? 'All sources' : s),
            ],
            onChanged: (v) => setState(() => _source = v),
          ),
          const SizedBox(width: 8),
          Btn('Search', kind: Kind.primary, onTap: _search),
        ],
      ),
      const SizedBox(height: 10),
      Row(
        children: [
          const Ico('external'),
          const SizedBox(width: 8),
          Expanded(
            child: Field(
              controller: _ident,
              label: 'Address or identifier',
              hint: 'GitHub URL, owner/repo/path, hub identifier, or https://…/SKILL.md',
              onSubmitted: (v) => _open(v.trim()),
            ),
          ),
          const SizedBox(width: 8),
          Btn('Review', icon: 'eye', onTap: () => _open(_ident.text.trim())),
        ],
      ),
      const SizedBox(height: 18),
      Loader(
        keys: [_asked, _askedSource, widget.profile],
        failed: 'The search did not work',
        waiting: const SkeletonList(n: 4),
        load: () => _asked.isEmpty
            ? _app.api.get('/api/caps/hub/official', {'profile': widget.profile})
            : _app.api.get('/api/caps/hub/search', {'profile': widget.profile, 'q': _asked, 'source': _askedSource}),
        builder: (context, d, _) {
          if (_asked.isEmpty) {
            final all = asMaps(d['skills']);
            return Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                SectionTitle('Official optional-skills catalog', count: '${all.length}', first: true),
                for (final e in byCategory(all, 'other').entries) ...[GroupLabel(e.key), ...e.value.map(_row)],
              ],
            );
          }
          final all = asMaps(d['results']);
          return Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              if (d['timed_out'] == true)
                const Notice(
                  'warn',
                  'clock',
                  'Some sources timed out; results may be incomplete.',
                  margin: EdgeInsets.only(bottom: 12),
                ),
              if (all.isEmpty) const Faint('No skills found.', size: 14),
              ...all.map(_row),
            ],
          );
        },
      ),
    ],
  );
}

class _HubSkill extends StatefulWidget {
  const _HubSkill({required this.profile, required this.id});
  final String profile, id;

  @override
  State<_HubSkill> createState() => _HubSkillState();
}

class _HubSkillState extends State<_HubSkill> {
  late final AppState _app = context.state;
  late String _into = widget.profile;
  bool _raw = false, _busy = false;
  String? _status, _log, _statusIcon;

  Future<void> _install(Json d, Json scan, String verdict) async {
    final target = _into, who = _app.labelOf(target);
    if (!await confirm(
      context,
      title: 'Install this skill?',
      text:
          'Hermes will download “${d['name'] ?? widget.id}” from ${d['source'] ?? 'its source'} and install it '
          'into $who. The agent can use it from its next turn.',
      yes: 'Install',
      danger: scan['verdict'] != 'safe',
      icon: 'plus',
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          KV([
            ('Identifier', d['identifier']),
            ('Trust', d['trust_level'] ?? '?'),
            ('Scan', '$verdict · policy ${scan['policy'] ?? '?'}'),
          ]),
          if (scan['verdict'] != 'safe')
            const Notice(
              'warn',
              'alert',
              'The scan did not mark this skill safe. Read the findings and SKILL.md above before installing.',
              margin: EdgeInsets.only(top: 12),
            ),
        ],
      ),
    )) {
      return;
    }
    setState(() => _busy = true);
    Json? r;
    if (!await attempt(
      () async => r = await _app.api.post('/api/caps/hub/install', {
        'profile': target,
        'identifier': d['identifier'],
        'reviewed': true,
        'confirm': true,
      }),
    )) {
      if (mounted) setState(() => _busy = false);
      return;
    }
    setState(() => _status = 'Installing…');
    for (var i = 0; i < 180 && mounted; i++) {
      await Future<void>.delayed(const Duration(milliseconds: 1500));
      final Json s;
      try {
        s = await _app.api.get('/api/caps/hub/action', {'name': asText(r!['action'])});
      } on ApiException {
        continue;
      }
      if (!mounted) return;
      setState(() => _log = asStrings(s['lines']).join('\n'));
      if (s['running'] == true) continue;
      final stop = asText(s['blocked'] == false ? null : s['blocked']), ok = s['exit_code'] == 0 && stop.isEmpty;
      setState(() {
        _statusIcon = ok ? 'check' : 'alert';
        _status = ok
            ? 'Installed into $who.'
            : stop.isEmpty
            ? 'Install failed (exit ${s['exit_code']}).'
            : stop;
      });
      return toast(ok ? 'Skill installed' : 'Install did not complete', ok ? 'ok' : 'err');
    }
    if (mounted) {
      setState(() {
        _statusIcon = 'clock';
        _status = 'Still running; check the skills list later.';
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    final p = widget.profile;
    final back = Align(
      alignment: Alignment.centerLeft,
      child: Btn(
        'Results',
        icon: 'back',
        kind: Kind.ghost,
        sm: true,
        onTap: () => context.go('caps/${enc(p)}/discover'),
      ),
    );
    return Loader(
      keys: [widget.id, p],
      failed: 'Couldn’t load this skill',
      load: () => _app.api.get('/api/caps/hub/preview', {'profile': p, 'identifier': widget.id}),
      waiting: _CapsPage(p, 'discover', null, [
        back,
        const Padding(
          padding: EdgeInsets.symmetric(vertical: 14),
          child: Faint('Fetching the skill and running Hermes’ security scan…', size: 14),
        ),
        const SkeletonList(n: 3),
      ]),
      builder: (context, d, _) {
        final app = context.app, scan = asMap(d['scan']), blocked = scan['policy'] == 'block', err = scan['error'];
        final verdict = asText(scan['verdict'] ?? (err != null ? 'scan failed' : 'unknown'));
        final n = asMap(scan['severity_counts']), found = asMaps(scan['findings']), files = asStrings(d['files']);
        final md = asText(d['skill_md']), safe = scan['verdict'] == 'safe';
        final tone = switch (scan['verdict']) {
          'safe' => 'running',
          'dangerous' => 'red',
          _ => 'amber',
        };
        return _CapsPage(
          p,
          'discover',
          Text(asText(d['identifier']), style: mono(12, color: context.pal.muted)),
          actions: [
            Select(
              chip: true,
              label: 'Install into profile',
              value: _into,
              options: [for (final a in app.profiles) (a.id, a.label)],
              onChanged: (v) => setState(() => _into = v),
            ),
            Btn(
              'Install into ${app.labelOf(_into)}',
              icon: 'plus',
              kind: Kind.primary,
              onTap: blocked || !app.canWrite || err != null || _busy ? null : () => _install(d, scan, verdict),
            ),
          ],
          [
            if (_status != null)
              Panel(
                margin: const EdgeInsets.only(bottom: 14),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(
                      children: [
                        _statusIcon == null ? const Spinner() : Ico(_statusIcon!),
                        const SizedBox(width: 8),
                        Expanded(child: Text(_status!)),
                      ],
                    ),
                    if (_log != null) ...[const SizedBox(height: 8), Pre(_log!, maxHeight: 260)],
                  ],
                ),
              ),
            Panel(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Wrap(
                    spacing: 8,
                    runSpacing: 6,
                    crossAxisAlignment: WrapCrossAlignment.center,
                    children: [
                      Text(
                        asText(d['name'] ?? widget.id),
                        style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w700),
                      ),
                      Tag('trust: ${d['trust_level'] ?? 'unknown'}', tone: _trust(d['trust_level'])),
                      Tag(asText(d['source'])),
                      Tag('scan: $verdict', tone: tone),
                      if (scan['policy'] != null)
                        Tag(
                          'policy: ${scan['policy']}',
                          tone: switch (scan['policy']) {
                            'allow' => 'running',
                            'block' => 'red',
                            _ => 'amber',
                          },
                        ),
                    ],
                  ),
                  const SizedBox(height: 10),
                  Text(asText(d['description']), style: TextStyle(fontSize: 12.5, color: context.pal.muted)),
                  if (d['repo'] != null)
                    Padding(
                      padding: const EdgeInsets.only(top: 6),
                      child: Faint(asText(d['repo']), size: 11.5, fixed: true),
                    ),
                ],
              ),
            ),
            Notice(
              safe
                  ? 'info'
                  : blocked || scan['verdict'] == 'dangerous'
                  ? 'err'
                  : 'warn',
              safe ? 'check' : 'alert',
              '',
              margin: const EdgeInsets.symmetric(vertical: 14),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    err != null
                        ? 'Security scan unavailable: $err'
                        : 'Security scan: $verdict${scan['summary'] == null ? '' : ' — ${scan['summary']}'}',
                    style: const TextStyle(fontWeight: FontWeight.w600),
                  ),
                  if (scan['policy_reason'] != null) Text(asText(scan['policy_reason'])),
                  if (n.isNotEmpty)
                    Faint(
                      'critical ${n['critical'] ?? 0} · high ${n['high'] ?? 0} · medium ${n['medium'] ?? 0} · low ${n['low'] ?? 0}',
                      size: 12.5,
                    ),
                  if (blocked)
                    const Text(
                      'Hermes’ install policy blocks this skill, so it can’t be installed from here.',
                      style: TextStyle(fontWeight: FontWeight.w600),
                    ),
                ],
              ),
            ),
            if (found.isNotEmpty)
              Fold(
                open: true,
                margin: const EdgeInsets.only(bottom: 14),
                summary: [Text('Findings (${found.length})')],
                body: (_) => Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    for (final f in found)
                      Padding(
                        padding: const EdgeInsets.only(top: 4),
                        child: Wrap(
                          spacing: 8,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Tag(
                              asText(f['severity']),
                              tone: switch (f['severity']) {
                                'critical' || 'high' => 'red',
                                'medium' => 'amber',
                                _ => null,
                              },
                            ),
                            Faint('${f['file']}${f['line'] == null ? '' : ':${f['line']}'}', size: 12.5, fixed: true),
                            Text('${f['category']}: ${f['description']}', style: const TextStyle(fontSize: 12.5)),
                          ],
                        ),
                      ),
                  ],
                ),
              ),
            if (files.isNotEmpty)
              Fold(
                margin: const EdgeInsets.only(bottom: 14),
                summary: [Text('Files (${files.length})')],
                body: (_) => Pre(files.join('\n')),
              ),
            SectionTitle(
              'SKILL.md',
              trailing: Btn(
                _raw ? 'Show rendered' : 'Show raw',
                kind: Kind.ghost,
                sm: true,
                onTap: () => setState(() => _raw = !_raw),
              ),
            ),
            _raw
                ? Pre(md, wrap: true, maxHeight: 700)
                : Panel(child: Md(md.isEmpty ? '(no SKILL.md content returned)' : md)),
          ],
        );
      },
    );
  }
}

class _Create extends StatefulWidget {
  const _Create({required this.profile});
  final String profile;

  @override
  State<_Create> createState() => _CreateState();
}

class _CreateState extends State<_Create> {
  final _name = TextEditingController(), _cat = TextEditingController(), _desc = TextEditingController();
  final _body = TextEditingController();

  @override
  void dispose() {
    for (final c in [_name, _cat, _desc, _body]) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _review() async {
    final app = context.state, n = _name.text.trim(), c = _cat.text.trim(), body = _body.text.trim();
    final d = _desc.text.trim().replaceAll(RegExp(r'\s+'), ' ');
    if (!RegExp(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$').hasMatch(n)) {
      return toast('Name: letters, digits, “-”, “_”, “.”', 'err');
    }
    if (c.isNotEmpty && !RegExp(r'^[a-z0-9][a-z0-9._-]{0,63}$').hasMatch(c)) {
      return toast('Category: lowercase letters, digits, “-”, “_”, “.”', 'err');
    }
    if (d.isEmpty) return toast('Add a description', 'err');
    final content =
        '---\nname: $n\ndescription: ${jsonEncode(d)}\n---\n\n'
        '${body.isEmpty ? '# $n\n\nDescribe the steps.' : body}\n';
    if (!await confirm(
      context,
      title: 'Create “$n” for ${app.labelOf(widget.profile)}?',
      text: 'The agent can start using it on its next turn.',
      body: Pre(content, wrap: true),
      yes: 'Create skill',
      wide: true,
      icon: 'plus',
    )) {
      return;
    }
    if (await attempt(
      () => app.api.post('/api/caps/skill/create', {
        'profile': widget.profile, 'name': n, 'category': c.isEmpty ? null : c, 'content': content, 'confirm': true, //
      }),
    )) {
      toast('Skill created', 'ok');
      app.router.go('caps/${enc(widget.profile)}/skills');
    }
  }

  @override
  Widget build(BuildContext context) =>
      _CapsPage(widget.profile, 'create', const Text('A new SKILL.md, created through Hermes’ own skills API.'), [
        Labeled(
          'Name',
          Field(controller: _name, label: 'Name', hint: 'e.g. weekly-summary'),
          help: 'Letters, digits, “-”, “_”, “.”',
        ),
        Labeled('Category', Field(controller: _cat, label: 'Category', hint: 'optional, e.g. productivity')),
        Labeled(
          'Description',
          Field(controller: _desc, label: 'Description', hint: 'When should the agent use this skill? (one line)'),
        ),
        Labeled(
          'Instructions (Markdown)',
          Field(controller: _body, label: 'Instructions', editor: true, minHeight: 260, hint: '# Steps\n\n1. …'),
        ),
        Align(
          alignment: Alignment.centerRight,
          child: Btn('Review & create', icon: 'eye', kind: Kind.primary, onTap: context.app.canWrite ? _review : null),
        ),
      ]);
}

class _Toolsets extends StatelessWidget {
  const _Toolsets(this.p, this.d, this.again);
  final String p;
  final Json d;
  final VoidCallback again;

  @override
  Widget build(BuildContext context) {
    final app = context.app, sets = asMap(d['platform_toolsets']);
    final meta = {for (final t in asMaps(d['toolsets'])) t['name']: t};
    int rank(String k) => app.isChatApp(k)
        ? 0
        : k == 'cron'
        ? 1
        : 2;
    final names = sets.keys.toList()..sort((a, b) => rank(a) != rank(b) ? rank(a) - rank(b) : a.compareTo(b));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (final k in names)
          () {
            final known = asStrings(asMap(sets[k])['known']), on = asStrings(asMap(sets[k])['enabled']);
            if (known.isEmpty && on.every((x) => x.startsWith('hermes-'))) return const SizedBox.shrink();
            return _PlatformTools(
              key: ValueKey('$p/$k/${on.join()}'),
              profile: p,
              platform: k,
              known: known,
              on: on,
              meta: meta,
              again: again,
            );
          }(),
      ],
    );
  }
}

class _PlatformTools extends StatefulWidget {
  const _PlatformTools({
    super.key,
    required this.profile,
    required this.platform,
    required this.known,
    required this.on,
    required this.meta,
    required this.again,
  });
  final String profile, platform;
  final List<String> known, on;
  final Map<Object?, Json> meta;
  final VoidCallback again;

  @override
  State<_PlatformTools> createState() => _PlatformToolsState();
}

class _PlatformToolsState extends State<_PlatformTools> {
  late final _chosen = widget.on.toSet();
  late final _all = {...widget.known, ...widget.on}.toList()..sort();

  Future<void> _save() async {
    final app = context.state, next = _all.where(_chosen.contains).toList();
    final add = next.where((n) => !widget.on.contains(n)), gone = widget.on.where((n) => !next.contains(n));
    if (!await confirm(
      context,
      title: 'Change ${widget.platform} toolsets for ${app.labelOf(widget.profile)}?',
      yes: 'Save',
      danger: true,
      icon: 'tool',
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (add.isNotEmpty) Text('Enable: ${add.join(', ')}'),
          if (gone.isNotEmpty) Text('Disable: ${gone.join(', ')}'),
          const SizedBox(height: 12),
          const Faint(
            'This changes what the agent is allowed to do on this platform. Running sessions may need a new turn or a gateway restart to pick it up.',
            size: 13.5,
          ),
        ],
      ),
    )) {
      return;
    }
    if (await attempt(
      () => app.api.post('/api/caps/toolsets/platform', {
        'profile': widget.profile,
        'platform': widget.platform,
        'toolsets': next,
        'confirm': true,
      }),
    )) {
      toast('Saved', 'ok');
      widget.again();
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, k = widget.platform;
    final same = _chosen.length == widget.on.length && widget.on.every(_chosen.contains);
    return Panel(
      margin: const EdgeInsets.only(bottom: 14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Ico(
                app.isChatApp(k)
                    ? 'bubble'
                    : k == 'cron'
                    ? 'calendar'
                    : 'terminal',
              ),
              const SizedBox(width: 8),
              Text(k, style: const TextStyle(fontSize: 13.5, fontWeight: FontWeight.w700)),
              const SizedBox(width: 8),
              Expanded(child: Faint('${widget.on.length} enabled', size: 13.5)),
              Btn('Save', sm: true, kind: Kind.primary, onTap: same || !app.canWrite ? null : _save),
            ],
          ),
          const SizedBox(height: 10),
          AutoGrid(
            min: 190,
            gap: 14,
            rowGap: 6,
            children: [
              for (final n in _all)
                Tooltip(
                  message: asText(widget.meta[n]?['description']),
                  child: Row(
                    children: [
                      Expanded(
                        child: CheckRow(
                          n,
                          _chosen.contains(n),
                          !app.canWrite ? null : (v) => setState(() => v ? _chosen.add(n) : _chosen.remove(n)),
                          size: 12.5,
                          fixed: true,
                        ),
                      ),
                      if (widget.meta[n]?['available'] == false) const Tag('unavailable', tone: 'amber'),
                    ],
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }
}

Future<void> _toggle(
  BuildContext context,
  String profile,
  String title,
  String path,
  Json what,
  VoidCallback again,
) async {
  final app = context.state;
  if (!await confirm(
    context,
    title: title,
    text: 'This changes what the agent can do. Hermes applies it on its next turn or restart.',
    danger: true,
  )) {
    return;
  }
  if (await attempt(() => app.api.post(path, {'profile': profile, 'confirm': true, ...what}))) {
    toast('Saved', 'ok');
    again();
  }
}

class _Mcp extends StatefulWidget {
  const _Mcp(this.p, this.all, this.again);
  final String p;
  final List<Json> all;
  final VoidCallback again;

  @override
  State<_Mcp> createState() => _McpState();
}

class _McpState extends State<_Mcp> {
  /// Per server: null while connecting, else the answer.
  final _tools = <String, Json?>{};

  Future<void> _list(String name) async {
    final app = context.state;
    setState(() => _tools[name] = null);
    Json r;
    try {
      r = await app.api.post('/api/caps/mcp/tools', {'profile': widget.p, 'name': name});
    } on ApiException catch (e) {
      r = {'error': e.message};
    }
    if (mounted) setState(() => _tools[name] = r);
  }

  @override
  Widget build(BuildContext context) {
    final can = context.app.canWrite, p = context.pal;
    if (widget.all.isEmpty) {
      return const Empty('cpu', 'No MCP servers', 'This profile has no MCP servers configured.');
    }
    return Column(
      children: [
        for (final m in widget.all)
          () {
            final name = asText(m['name']), r = _tools[name], asked = _tools.containsKey(name);
            return Panel(
              margin: const EdgeInsets.only(bottom: 12),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Wrap(
                          spacing: 8,
                          runSpacing: 4,
                          crossAxisAlignment: WrapCrossAlignment.center,
                          children: [
                            Text(name, style: const TextStyle(fontWeight: FontWeight.w700)),
                            Tag(asText(m['transport'])),
                            if (m['source'] == 'plugin') Tag('plugin ${asText(m['plugin'])}'),
                          ],
                        ),
                      ),
                      Btn('List tools', icon: 'tool', sm: true, onTap: asked && r == null ? null : () => _list(name)),
                      const SizedBox(width: 8),
                      Toggle(
                        m['enabled'] != false,
                        label: name,
                        onChanged: !can
                            ? null
                            : (v) => _toggle(
                                context,
                                widget.p,
                                '${v ? 'Enable' : 'Disable'} MCP server “$name”?',
                                '/api/caps/mcp/toggle',
                                {'name': name, 'enabled': v},
                                widget.again,
                              ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 6),
                  Faint(asText(m['target']), size: 11.5, fixed: true),
                  const SizedBox(height: 4),
                  Faint(
                    m['tools'] is List ? 'Allowed tools: ${asStrings(m['tools']).join(', ')}' : 'All tools allowed',
                  ),
                  if (asked && r == null)
                    const Padding(
                      padding: EdgeInsets.only(top: 10),
                      child: Row(
                        children: [Spinner(), SizedBox(width: 8), Faint('Connecting to the server…', size: 14)],
                      ),
                    ),
                  if (r != null && r['ok'] != true)
                    Notice(
                      'err',
                      'alert',
                      asText(r['error'] ?? 'Connection failed'),
                      margin: const EdgeInsets.only(top: 10),
                    ),
                  for (final t in asMaps(r?['tools']))
                    Padding(
                      padding: const EdgeInsets.only(top: 6),
                      child: Text.rich(
                        TextSpan(
                          children: [
                            TextSpan(
                              text: asText(t['name']),
                              style: mono(13, color: p.accent),
                            ),
                            TextSpan(
                              text: '  ${asText(t['description'])}',
                              style: TextStyle(color: p.faint),
                            ),
                          ],
                        ),
                      ),
                    ),
                ],
              ),
            );
          }(),
      ],
    );
  }
}

class _Plugins extends StatelessWidget {
  const _Plugins(this.p, this.all, this.again);
  final String p;
  final List<Json> all;
  final VoidCallback again;

  @override
  Widget build(BuildContext context) {
    final can = context.app.canWrite;
    return Filtered('Filter plugins', (context, q) {
      final list =
          all
              .where((x) => q.isEmpty || '${x['name']} ${x['key']} ${x['description']}'.toLowerCase().contains(q))
              .toList()
            ..sort(
              (a, b) => a['enabled'] != b['enabled']
                  ? (a['enabled'] == true ? -1 : 1)
                  : asText(a['name']).compareTo(asText(b['name'])),
            );
      return Column(
        children: [
          for (final x in list)
            () {
              final tools = asStrings(x['tools']);
              return CapRow(
                name: asText(x['name']),
                tags: [
                  Tag(asText(x['source'])),
                  if (x['version'] != null) Faint('v${x['version']}', size: 11, fixed: true),
                ],
                text: asText(x['description']).split('\n').first,
                small: tools.isEmpty ? null : tools.take(10).join(', ') + (tools.length > 10 ? '…' : ''),
                trailing: Toggle(
                  x['enabled'] == true,
                  label: asText(x['name']),
                  onChanged: !can
                      ? null
                      : (v) => _toggle(
                          context,
                          p,
                          '${v ? 'Enable' : 'Disable'} plugin “${x['name']}”?',
                          '/api/caps/plugin/toggle',
                          {'key': x['key'], 'enabled': v},
                          again,
                        ),
                ),
              );
            }(),
        ],
      );
    });
  }
}

class _Platforms extends StatelessWidget {
  const _Platforms(this.all);
  final List<Json> all;

  @override
  Widget build(BuildContext context) {
    bool used(Json x) => x['enabled'] == true || x['configured'] == true;
    Widget card(Json x) {
      final s = asText(x['state']), on = x['enabled'] == true;
      return CapRow(
        name: asText(x['name']),
        tags: [
          Tag(on ? 'enabled' : 'off', tone: on ? 'running' : null),
          if (s.isNotEmpty)
            Tag(
              s.replaceAll('_', ' '),
              tone: RegExp('error|fail').hasMatch(s)
                  ? 'red'
                  : s.contains('pending')
                  ? 'amber'
                  : null,
            ),
        ],
        text: asText(x['error_message']),
        textColor: context.pal.red,
      );
    }

    final off = all.where((x) => !used(x)).toList();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SectionTitle('Connected', first: true),
        if (off.length == all.length) const Faint('None.', size: 14),
        for (final x in all.where(used)) card(x),
        Fold(
          margin: const EdgeInsets.only(top: 16),
          summary: [Text('Not connected (${off.length})')],
          body: (_) => Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Column(children: [for (final x in off) card(x)]),
          ),
        ),
      ],
    );
  }
}
