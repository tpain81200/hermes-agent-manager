/// Scheduled jobs of every agent, their runs, and the server's own schedules.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'chat_pane.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';

class _Jobs extends ChangeNotifier {
  List<Json>? all;
  String? error;

  Future<void> load(AppState app) async {
    try {
      all = asMaps((await app.api.get('/api/cron/jobs'))['jobs']);
      error = null;
    } on ApiException catch (e) {
      error = e.message;
    }
    notifyListeners();
  }
}

final _jobs = _Jobs();

String _of(Json j) => 'job/${enc(asText(j['profile']))}/${enc(asText(j['id']))}';

class CronList extends StatefulWidget {
  const CronList({super.key});

  @override
  State<CronList> createState() => _CronListState();
}

class _CronListState extends State<CronList> with Every {
  late final AppState _app = context.state;
  String _q = '';

  @override
  void initState() {
    super.initState();
    unawaited(_jobs.load(_app));
    every(const Duration(seconds: 30), () => _jobs.load(_app));
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, agent = app.prefs.get('cron.agent', 'all');
    void pick(String id) => setState(() {
      app.prefs.set('cron.agent', id);
    });
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        ListHead(
          'Cron',
          actions: [
            IconBtn(
              'refresh',
              'Refresh',
              sm: true,
              onTap: () async {
                await _jobs.load(_app);
                toast(_jobs.error ?? 'Refreshed', _jobs.error == null ? '' : 'err');
              },
            ),
          ],
          children: [
            SearchBox(
              'Search jobs',
              focus: listSearch,
              slash: !context.phone,
              onChanged: (v) => setState(() => _q = v.trim().toLowerCase()),
            ),
            Wrap(
              spacing: 6,
              runSpacing: 6,
              children: [
                ChipBtn('All agents', on: agent == 'all', onTap: () => pick('all')),
                for (final p in app.profiles) ChipBtn(p.label, on: agent == p.id, onTap: () => pick(p.id)),
              ],
            ),
          ],
        ),
        Expanded(
          child: ListenableBuilder(
            listenable: _jobs,
            builder: (context, _) {
              final all = _jobs.all;
              if (all == null) {
                return _jobs.error == null
                    ? const SingleChildScrollView(child: SkeletonList(n: 5))
                    : Empty('alert', 'Couldn’t load cron jobs', _jobs.error);
              }
              final jobs = all
                  .where(
                    (j) =>
                        (agent == 'all' || j['profile'] == agent) &&
                        (_q.isEmpty ||
                            '${j['name']} ${j['prompt']} ${j['schedule_text']} ${j['agent']} ${j['skills']}'
                                .toLowerCase()
                                .contains(_q)),
                  )
                  .toList();
              final by = <String, List<Json>>{};
              for (final j in jobs) {
                by.putIfAbsent(asText(j['agent']), () => []).add(j);
              }
              final r = app.router;
              final sel = r.part(0) == 'run'
                  ? 'job/${enc(r.part(1) ?? '')}/${enc(r.part(3) ?? '')}'
                  : r.parts.map(enc).join('/');
              listRows = [
                for (final g in by.values)
                  for (final j in g) 'cron/${_of(j)}',
                'cron/system',
              ];
              return ListView(
                padding: const EdgeInsets.fromLTRB(8, 6, 8, 18),
                children: [
                  if (jobs.isEmpty)
                    Padding(
                      padding: const EdgeInsets.symmetric(vertical: 30),
                      child: Text(
                        _q.isEmpty ? 'No Hermes cron jobs for this filter.' : 'No jobs match.',
                        textAlign: TextAlign.center,
                        style: TextStyle(fontSize: 13, color: context.pal.muted),
                      ),
                    ),
                  for (final MapEntry(key: name, value: g) in by.entries) ...[
                    GroupLabel(name, count: g.length),
                    for (final j in g)
                      Item(
                        selected: sel == _of(j),
                        onTap: () => context.go('cron/${_of(j)}'),
                        lead: Dot(
                          RegExp('error|fail').hasMatch(asText(j['last_status']))
                              ? 'red'
                              : switch (j['state']) {
                                  'scheduled' => 'green',
                                  'paused' || 'completed' => 'grey',
                                  'error' => 'red',
                                  _ => 'amber',
                                },
                        ),
                        title: asText(j['name']),
                        when: j['state'] == 'paused'
                            ? 'paused'
                            : j['next_run_at'] == null
                            ? '—'
                            : until(j['next_run_at']),
                        meta: [
                          Ell(asText(j['schedule_text'])),
                          if (asText(j['deliver']).isNotEmpty)
                            Tag(asText(j['deliver']), tone: app.isChatApp(asText(j['deliver'])) ? 'chatapp' : null),
                        ],
                      ),
                  ],
                  const GroupLabel('System (read-only)'),
                  NavItem(
                    'System schedules',
                    icon: 'terminal',
                    selected: sel == 'system',
                    onTap: () => context.go('cron/system'),
                  ),
                ],
              );
            },
          ),
        ),
      ],
    );
  }
}

class CronMain extends StatelessWidget {
  const CronMain({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, r = app.router, kind = r.part(0);
    if (kind != null) r.remember();
    final profile = r.part(1) ?? '', id = r.part(2) ?? '', job = r.part(3);
    if (kind == 'run') {
      return ChatPane(
        key: ValueKey('$profile/$id'),
        profile: profile,
        sid: id,
        back: job == null ? 'cron' : 'cron/job/${enc(profile)}/${enc(job)}',
        onChanged: () => _jobs.load(app),
      );
    }
    if (kind == 'system') return const _System();
    return ListenableBuilder(
      listenable: _jobs,
      builder: (context, _) {
        final all = _jobs.all;
        if (kind != 'job') {
          final n = all?.length;
          return Empty(
            'calendar',
            'Scheduled jobs',
            '${n ?? 'All'} Hermes cron job${n == 1 ? '' : 's'}. Pick one to see its schedule, recent runs and output. Changes go through Hermes’ own cron interface and always ask first.',
          );
        }
        if (all == null) return const PaneScroll(children: [SkeletonList(n: 3)]);
        final j = all.where((j) => j['profile'] == profile && j['id'] == id).firstOrNull;
        return j == null
            ? const Empty('calendar', 'Job not found', 'It may have been removed.')
            : _Job(key: ValueKey(id), job: j);
      },
    );
  }
}

class _Job extends StatefulWidget {
  const _Job({super.key, required this.job});
  final Json job;

  @override
  State<_Job> createState() => _JobState();
}

class _JobState extends State<_Job> {
  late final AppState _app = context.state;
  bool _edit = false;

  /// Reads the runs again.
  int _turn = 0;

  Future<void> _act(String action) async {
    final j = widget.job, name = j['name'], to = asText(j['deliver']);
    final (title, text, yes) = switch (action) {
      'pause' => ('Pause this job?', '“$name” will not run until you resume it.', 'Pause'),
      'resume' => ('Resume this job?', '“$name” will run again on its schedule (${j['schedule_text']}).', 'Resume'),
      'trigger' => (
        'Run this job now?',
        '${j['agent']} will run “$name” right away${to.isEmpty ? '' : ' and deliver the result to $to'}.'
            '${j['enabled'] == true ? '' : ' Running a paused job through Hermes also resumes it.'}',
        'Run now',
      ),
      _ => (
        'Delete this job?',
        'Hermes removes “$name” and its saved run output. This can’t be undone from here.',
        'Delete job',
      ),
    };
    if (!await confirm(
      context,
      title: title,
      text: text,
      yes: yes,
      icon: 'calendar',
      danger: action == 'delete' || action == 'trigger',
      require: action == 'delete' ? [asText(name)] : const [],
    )) {
      return;
    }
    if (!await attempt(
      () => _app.api.post('/api/cron/$action', {'profile': j['profile'], 'job': j['id'], 'confirm': true}),
    )) {
      return;
    }
    toast(action == 'trigger' ? 'Started — the result arrives when the run finishes' : 'Done', 'ok');
    if (action == 'delete') _app.router.go('cron');
    await _jobs.load(_app);
    if (mounted) setState(() => _turn++);
  }

  @override
  Widget build(BuildContext context) {
    final j = widget.job, p = context.pal, phone = context.phone;
    if (_edit) return _EditJob(job: j, onDone: () => setState(() => _edit = false));
    final can = context.app.canWrite, on = j['enabled'] == true, state = asText(j['state']);
    final skills = asStrings(j['skills']);
    Widget btn(String t, String i, VoidCallback f, [Kind k = Kind.plain]) =>
        Btn(t, icon: i, sm: true, kind: k, onTap: can ? f : null);
    Widget colored(Object? t, Color c) => Text(asText(t), style: TextStyle(color: c));
    return Column(
      children: [
        PaneHead(
          title: asText(j['name']),
          onBack: () => context.go('cron'),
          sub: MetaLine(size: 12, gap: 8, [
            AgentAvatar(asText(j['profile']), label: asText(j['agent']), sm: true),
            Text(asText(j['agent'])),
            Tag(
              state,
              tone: state == 'scheduled'
                  ? 'running'
                  : state == 'error'
                  ? 'red'
                  : null,
            ),
            if (!phone) Tag(asText(j['id']), fixed: true),
          ]),
          actions: [
            on ? btn('Pause', 'stop', () => _act('pause')) : btn('Resume', 'restore', () => _act('resume')),
            btn('Run now', 'bolt', () => _act('trigger')),
            btn('Edit', 'edit', () => setState(() => _edit = true)),
            btn('Delete', 'trash', () => _act('delete'), Kind.danger),
          ],
        ),
        Expanded(
          child: PaneScroll(
            children: [
              Panel(
                child: KV([
                  (
                    'Schedule',
                    Text.rich(
                      TextSpan(
                        children: [
                          TextSpan(
                            text: asText(j['schedule_text']),
                            style: const TextStyle(fontWeight: FontWeight.w700),
                          ),
                          TextSpan(
                            text: '  ·  ${asText(j['schedule_raw'])}  ·  ${j['timezone']}',
                            style: TextStyle(color: p.faint),
                          ),
                        ],
                      ),
                      style: TextStyle(fontFamily: Theme.of(context).textTheme.bodyMedium?.fontFamily, fontSize: 13),
                    ),
                  ),
                  (
                    'Next run',
                    !on
                        ? 'paused'
                        : j['next_run_at'] == null
                        ? '—'
                        : '${fullStamp(j['next_run_at'])} (${until(j['next_run_at'])})',
                  ),
                  (
                    'Last run',
                    j['last_run_at'] == null
                        ? 'never'
                        : '${fullStamp(j['last_run_at'])} · ${j['last_status'] ?? 'no result recorded'}',
                  ),
                  if (j['last_error'] != null) ('Last error', colored(j['last_error'], p.red)),
                  if (j['last_delivery_error'] != null) ('Delivery error', colored(j['last_delivery_error'], p.amber)),
                  ('Delivers to', j['deliver']),
                  (
                    'Skills',
                    skills.isEmpty
                        ? '—'
                        : Wrap(spacing: 5, runSpacing: 5, children: [for (final s in skills) Tag(s, fixed: true)]),
                  ),
                  ('Model', asText(j['model']).isEmpty ? 'profile default' : j['model']),
                  if (j['workdir'] != null) ('Working dir', j['workdir']),
                  if (j['paused_reason'] != null) ('Paused because', j['paused_reason']),
                  if ((asInt(j['failure_streak']) ?? 0) > 0) ('Failure streak', j['failure_streak']),
                ]),
              ),
              const SizedBox(height: 14),
              Notice(
                'info',
                'info',
                'Cron runs have no one present to approve anything. Commands that need approval are refused (approvals.cron_mode: ${j['cron_mode']}).',
                margin: const EdgeInsets.only(bottom: 14),
              ),
              Fold(
                open: true,
                summary: const [Text('Prompt')],
                body: (_) => Panel(margin: const EdgeInsets.only(top: 8), child: Md(asText(j['prompt']))),
              ),
              const SectionTitle('Recent runs'),
              Loader(
                keys: [j['id'], _turn],
                waiting: const SkeletonList(n: 2),
                failed: 'Couldn’t load the runs',
                load: () => _app.api.get('/api/cron/runs', {'profile': asText(j['profile']), 'job': asText(j['id'])}),
                builder: (context, d, _) {
                  final runs = asMaps(d['runs']);
                  return Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      if (runs.isEmpty)
                        const Faint(
                          'No runs yet. Each run shows up here with its status, duration and result.',
                          size: 14,
                        ),
                      for (final r in runs) _Run(job: j, run: r),
                    ],
                  );
                },
              ),
            ],
          ),
        ),
      ],
    );
  }
}

class _Run extends StatelessWidget {
  const _Run({required this.job, required this.run});
  final Json job, run;

  static String _took(num s) => s < 60
      ? '${s.round()} s'
      : s < 3600
      ? '${s ~/ 60} min ${(s % 60).round()} s'
      : '${s ~/ 3600} h ${(s % 3600 / 60).round()} min';

  @override
  Widget build(BuildContext context) {
    final p = context.pal, app = context.app, sid = run['session_id'], phone = context.phone;
    final status = asText(run['status'] ?? run['output_status'] ?? (sid != null ? 'finished' : 'unknown'));
    final bad = RegExp('fail|error|unknown|missed|cancel', caseSensitive: false).hasMatch(status);
    final ok = RegExp('^(completed|ok|complete|success)', caseSensitive: false).hasMatch(status);
    final file = run['output_file'], profile = asText(job['profile']), id = asText(job['id']);
    final took = run['duration_s'], cost = run['cost_usd'];
    return Panel(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          DefaultTextStyle.merge(
            style: const TextStyle(fontSize: 13),
            child: Wrap(
              spacing: 8,
              runSpacing: 4,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                Dot(
                  bad || run['error'] != null
                      ? 'red'
                      : ok
                      ? 'green'
                      : RegExp('running|claimed').hasMatch(status)
                      ? 'accent pulse'
                      : 'amber',
                ),
                Text(
                  run['at'] == null ? 'unknown time' : fullStamp(run['at']),
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
                Tag(status.replaceAll('_', ' '), tone: bad ? 'red' : null),
                if (took is num && took > 0) Faint('· ${_took(took)}', size: 13),
                if (run['delivery'] != null) Faint('· delivery ${run['delivery']}', size: 13),
                if (!phone && (asInt(run['messages']) ?? 0) > 0) Faint('· ${run['messages']} msgs', size: 13),
                if (!phone && cost is num) Faint('· ~\$${cost.toStringAsFixed(2)}', size: 13),
              ],
            ),
          ),
          if (run['error'] != null)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text(asText(run['error']), style: TextStyle(fontSize: 12.5, color: p.red)),
            ),
          if (asText(run['preview']).isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text(
                asText(run['preview']),
                maxLines: 3,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(fontSize: 13, color: p.text2),
              ),
            ),
          const SizedBox(height: 8),
          if (sid != null)
            Btn(
              'Open run',
              icon: 'eye',
              sm: true,
              onTap: () => context.go('cron/run/${enc(profile)}/${enc(asText(sid))}/${enc(id)}'),
            )
          else
            const Faint('Transcript not kept (the run’s session was deleted or never stored).'),
          if (file != null)
            Fold(
              margin: const EdgeInsets.only(top: 6),
              summary: const [Ico('file', size: 14), Text('Full output')],
              body: (_) => Padding(
                padding: const EdgeInsets.only(top: 8),
                child: Loader(
                  waiting: const SkeletonList(n: 1),
                  failed: 'Couldn’t load the output',
                  load: () => app.api.get('/api/cron/output', {'profile': profile, 'job': id, 'file': asText(file)}),
                  builder: (_, d, _) => Panel(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: [
                        Align(alignment: Alignment.centerRight, child: CopyBtn(() => asText(d['text']))),
                        Md(asText(d['text'])),
                      ],
                    ),
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

String simpleDiff(String before, String after) {
  final a = before.split('\n'), b = after.split('\n'), out = ['--- before', '+++ after'];
  var i = 0, k = 0;
  while (i < a.length || k < b.length) {
    if (i < a.length && k < b.length && a[i] == b[k]) {
      out.add(' ${a[i]}');
      i++;
      k++;
      continue;
    }
    final nb = i < a.length ? b.indexOf(a[i], k) : -1, na = k < b.length ? a.indexOf(b[k], i) : -1;
    if (nb != -1 && (na == -1 || nb - k <= na - i)) {
      while (k < nb) {
        out.add('+${b[k++]}');
      }
    } else if (na != -1) {
      while (i < na) {
        out.add('-${a[i++]}');
      }
    } else {
      if (i < a.length) out.add('-${a[i++]}');
      if (k < b.length) out.add('+${b[k++]}');
    }
  }
  return out.join('\n');
}

class _EditJob extends StatefulWidget {
  const _EditJob({required this.job, required this.onDone});
  final Json job;
  final VoidCallback onDone;

  @override
  State<_EditJob> createState() => _EditJobState();
}

class _EditJobState extends State<_EditJob> {
  Json get j => widget.job;
  late final _skills = asStrings(j['skills']);
  TextEditingController _c(Object? v) => TextEditingController(text: asText(v));
  late final _f = {
    'name': _c(j['name']),
    'schedule': _c(j['schedule_kind'] == 'cron' ? j['schedule_raw'] : ''),
    'timezone': _c(j['timezone']),
    'deliver': _c(j['deliver']),
    'skills': _c(_skills.join(', ')),
    'prompt': _c(j['prompt']),
  };

  @override
  void dispose() {
    for (final c in _f.values) {
      c.dispose();
    }
    super.dispose();
  }

  Future<void> _review() async {
    final app = context.state;
    String t(String k) => _f[k]!.text.trim();
    final up = <String, Object>{};
    if (t('name').isNotEmpty && t('name') != j['name']) up['name'] = t('name');
    if (t('schedule').isNotEmpty && t('schedule') != j['schedule_raw']) up['schedule'] = t('schedule');
    if (t('timezone').isNotEmpty && t('timezone') != j['timezone']) up['timezone'] = t('timezone');
    if (t('deliver') != asText(j['deliver'])) up['deliver'] = t('deliver');
    final skills = t('skills').split(',').map((s) => s.trim()).where((s) => s.isNotEmpty).toList();
    if (skills.join(',') != _skills.join(',')) up['skills'] = skills;
    if (_f['prompt']!.text != asText(j['prompt'])) up['prompt'] = _f['prompt']!.text;
    if (up.isEmpty) return toast('No changes');
    String show(Object? v) => v is List ? v.join(', ') : asText(v);
    if (!await confirm(
      context,
      title: 'Save job changes?',
      text: 'Hermes will save these changes to the job. It changes what the agent does when the job runs.',
      yes: 'Save',
      wide: true,
      icon: 'edit',
      body: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          for (final e in up.entries)
            if (e.key == 'prompt') ...[
              const SmallLabel2('Prompt'),
              DiffView(simpleDiff(asText(j['prompt']), asText(e.value))),
            ] else
              Padding(
                padding: const EdgeInsets.only(bottom: 8),
                child: KV([
                  (
                    e.key,
                    '${show(j[e.key == 'schedule' ? 'schedule_raw' : e.key]).isEmpty ? '—' : show(j[e.key == 'schedule' ? 'schedule_raw' : e.key])}'
                        '  →  ${show(e.value).isEmpty ? '(clear)' : show(e.value)}',
                  ),
                ]),
              ),
        ],
      ),
    )) {
      return;
    }
    if (await attempt(
      () => app.api.post('/api/cron/update', {'profile': j['profile'], 'job': j['id'], 'updates': up, 'confirm': true}),
    )) {
      toast('Saved', 'ok');
      await _jobs.load(app);
      widget.onDone();
    }
  }

  @override
  Widget build(BuildContext context) => Column(
    children: [
      PaneHead(title: 'Edit · ${j['name']}', sub: Text(asText(j['agent'])), onBack: widget.onDone),
      Expanded(
        child: PaneScroll(
          children: [
            Labeled('Name', Field(controller: _f['name']!, label: 'Name')),
            Labeled(
              'Schedule',
              Field(controller: _f['schedule']!, label: 'Schedule'),
              help:
                  'Cron expression (minute hour day month weekday), e.g. “0 8 * * 1”, or “every 2h”. Leave blank to keep: ${j['schedule_text']}.',
            ),
            Labeled('Timezone', Field(controller: _f['timezone']!, label: 'Timezone')),
            Labeled(
              'Deliver to',
              Field(controller: _f['deliver']!, label: 'Deliver to'),
              help: 'the chat app’s name (e.g. telegram), local or origin',
            ),
            Labeled('Skills (comma separated)', Field(controller: _f['skills']!, label: 'Skills')),
            Labeled('Prompt', Field(controller: _f['prompt']!, label: 'Prompt', editor: true, minHeight: 260)),
            Row(
              mainAxisAlignment: MainAxisAlignment.end,
              children: [
                Btn('Cancel', kind: Kind.ghost, onTap: widget.onDone),
                const SizedBox(width: 8),
                Btn('Review changes', icon: 'eye', kind: Kind.primary, onTap: _review),
              ],
            ),
          ],
        ),
      ),
    ],
  );
}

class SmallLabel2 extends StatelessWidget {
  const SmallLabel2(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) => Padding(
    padding: const EdgeInsets.only(bottom: 6),
    child: Text(
      text,
      style: TextStyle(fontSize: 12, fontWeight: FontWeight.w500, color: context.pal.muted),
    ),
  );
}

class _System extends StatelessWidget {
  const _System();

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal;
    return Column(
      children: [
        PaneHead(
          title: 'System schedules',
          sub: const Text('Read-only: this user’s crontab, and systemd timers on Linux'),
          onBack: () => context.go('cron'),
        ),
        Expanded(
          child: Loader(
            failed: 'Couldn’t read system schedules',
            load: () => app.api.get('/api/cron/system'),
            builder: (context, s, _) {
              final tab = asMaps(s['crontab']), raw = s['crontab_error'];
              final error = raw is Map ? asMap(raw) : {'message': raw};
              final timers = asMaps(s['timers'])
                ..sort((a, b) => ((a['next'] as num?) ?? 9e18).compareTo((b['next'] as num?) ?? 9e18));
              String us(Object? v) => v is num && v > 0 ? fullStamp(v / 1e6) : '—';
              Widget cell(String t, {bool fixed = false, bool faint = false, bool head = false}) => Padding(
                padding: const EdgeInsets.all(10),
                child: Text(
                  head ? t.toUpperCase() : t,
                  style: head
                      ? TextStyle(fontSize: 11, letterSpacing: .77, fontWeight: FontWeight.w600, color: p.faint)
                      : fixed
                      ? mono(13, color: faint ? p.faint : p.text)
                      : const TextStyle(fontSize: 13),
                ),
              );
              return PaneScroll(
                children: [
                  const SectionTitle('User crontab (server time)', first: true),
                  if (s['crontab_source'] != null)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 8),
                      child: Faint('source: ${s['crontab_source']}', size: 11.5, fixed: true),
                    ),
                  if (raw != null)
                    Notice(
                      'warn',
                      'alert',
                      '',
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            error['kind'] == 'refused'
                                ? 'The crontab can’t be read from inside the service'
                                : 'Crontab unavailable',
                            style: const TextStyle(fontWeight: FontWeight.w600),
                          ),
                          Text(asText(error['message'])),
                          if (error['hint'] != null) Faint(asText(error['hint']), size: 12.5),
                          const Faint(
                            'Hermes cron jobs are not affected; this only hides the system crontab context.',
                            size: 12.5,
                          ),
                        ],
                      ),
                    )
                  else if (tab.isEmpty)
                    const Faint('No crontab entries.', size: 14),
                  for (final c in tab)
                    if (c['env'] != null)
                      Padding(padding: const EdgeInsets.only(bottom: 12), child: Faint(asText(c['env']), fixed: true))
                    else
                      Panel(
                        margin: const EdgeInsets.only(bottom: 12),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.stretch,
                          children: [
                            Text(asText(c['text']), style: const TextStyle(fontWeight: FontWeight.w600)),
                            const SizedBox(height: 4),
                            Faint(asText(c['schedule']), fixed: true),
                            const SizedBox(height: 8),
                            Pre(asText(c['command']), wrap: true),
                          ],
                        ),
                      ),
                  if (app.gateway['manager'] != 'launchd') ...[
                    const SectionTitle('systemd timers'),
                    if (s['timers_error'] != null) Faint(asText(s['timers_error']), size: 14),
                    if (timers.isNotEmpty)
                      SingleChildScrollView(
                        scrollDirection: Axis.horizontal,
                        child: Table(
                          defaultColumnWidth: const IntrinsicColumnWidth(),
                          border: TableBorder(
                            horizontalInside: BorderSide(color: p.border),
                            bottom: BorderSide(color: p.border),
                          ),
                          children: [
                            TableRow(
                              children: [
                                for (final h in const ['Timer', 'Runs', 'Next', 'Last']) cell(h, head: true),
                              ],
                            ),
                            for (final t in timers)
                              TableRow(
                                children: [
                                  cell(asText(t['unit']), fixed: true),
                                  cell(asText(t['activates']), fixed: true, faint: true),
                                  cell(us(t['next'])),
                                  cell(us(t['last'])),
                                ],
                              ),
                          ],
                        ),
                      )
                    else if (asText(s['timers_text']).isNotEmpty)
                      Pre(asText(s['timers_text'])),
                  ],
                ],
              );
            },
          ),
        ),
      ],
    );
  }
}
