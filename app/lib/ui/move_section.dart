/// Settings, "Move conversations from one app to another" (server/move_run.py), as web/assets/js/views/move.js.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/app_state.dart';
import '../core/models.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'parts.dart';
import 'scope.dart';
import 'settings_view.dart';

String _many(Object? n, String word) => '$n $word${n == 1 ? '' : 's'}';

class MoveSection extends StatefulWidget {
  const MoveSection({super.key});

  @override
  State<MoveSection> createState() => _MoveSectionState();
}

class _MoveSectionState extends State<MoveSection> {
  late final AppState _app = context.state;
  Json? _seen, _plan;
  String _source = '';
  final _chosen = <String>{};
  Timer? _again;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => unawaited(_load()));
  }

  @override
  void dispose() {
    _again?.cancel();
    super.dispose();
  }

  bool get _busy => asMap(_seen?['job'])['state'] == 'running';

  Future<void> _load() async {
    _again?.cancel();
    try {
      final seen = await _app.api.get('/api/platform-move');
      if (mounted) setState(() => _seen = seen);
    } catch (_) {
      // an older server has no such page; during a run the next look tries again
    }
    // goes on while the page is open; the run itself does not need the page
    if (mounted && _busy) _again = Timer(const Duration(seconds: 2), () => unawaited(_load()));
  }

  Future<void> _start(Json body, String title, String text, String yes) async {
    if (!await confirm(context, title: title, text: text, yes: yes) || !mounted) return;
    await attempt(() async {
      final seen = await _app.api.post('/api/platform-move/start', {...body, 'confirm': true});
      if (mounted) {
        setState(() {
          _seen = seen;
          _plan = null;
        });
      }
    });
    if (mounted) await _load();
  }

  Widget? _job() {
    final job = asMap(_seen?['job']);
    if (job.isEmpty) return null;
    final what = job['action'] == 'undo' ? 'Undo' : 'Move';
    const gap = EdgeInsets.only(bottom: 10);
    return switch (job['state']) {
      'running' => Notice('', 'info', '${job['step']}… Agents do not answer until Hermes is back.', margin: gap),
      'done' => Notice('', 'bubble', '$what done.', margin: gap),
      'interrupted' => Notice(
        'warn',
        'alert',
        job['can_recover'] == true
            ? 'The last run was ended before it finished.'
            : 'The last run was ended before it finished. Hermes is running; use Undo below if something is not right.',
        margin: gap,
        action: job['can_recover'] != true
            ? null
            : Btn(
                'Put everything back',
                sm: true,
                onTap: () => _start(
                  {'action': 'recover'},
                  'Put everything back?',
                  'The copies made before the run are restored and Hermes is started.',
                  'Put back',
                ),
              ),
      ),
      _ => Notice('warn', 'alert', '$what did not happen. ${job['step']} ${job['error'] ?? ''}', margin: gap),
    };
  }

  List<Widget> _planned(String label) {
    final rows = asMaps(_plan!['agents']), working = asText(_plan!['working']);
    final ready = _seen!['supported'] == true && working.isEmpty && rows.every((a) => a['blocker'] == null);
    final p = context.pal;
    return [
      const SizedBox(height: 10),
      const Text('What would change (nothing has changed yet)', style: TextStyle(fontWeight: FontWeight.w700)),
      for (final a in rows) ...[
        const SizedBox(height: 8),
        Text(asText(a['label']), style: const TextStyle(fontWeight: FontWeight.w600)),
        if (a['blocker'] != null)
          Text('Cannot be moved: ${a['blocker']}', style: TextStyle(color: p.red, fontSize: 13))
        else
          Faint(
            '${_many(a['conversations'], 'conversation')} with ${_many(a['messages'], 'message')}. '
            'Scheduled jobs that will report here: ${(a['jobs'] as List).isEmpty ? 'none' : (a['jobs'] as List).join(', ')}. '
            '$label is switched off for this agent.',
          ),
        if ((a['mentions'] as List).isNotEmpty)
          Text(
            'The instructions of these jobs still mention $label; have a look at them afterwards: '
            '${(a['mentions'] as List).join(', ')}',
            style: TextStyle(color: p.red, fontSize: 13),
          ),
      ],
      if (working.isNotEmpty) Text(working, style: TextStyle(color: p.red, fontSize: 13)),
      const SizedBox(height: 10),
      Align(
        alignment: Alignment.centerLeft,
        child: Btn(
          'Move now',
          kind: Kind.primary,
          onTap: !ready
              ? null
              : () => _start(
                  {
                    'action': 'move',
                    'source': _source,
                    'agents': [for (final a in rows) a['id']],
                  },
                  'Move from $label into this app?',
                  'Hermes is stopped for a minute or two, so no agent answers during that time. If anything goes wrong, '
                      'everything is put back. Undo brings the conversations back later.',
                  'Move',
                ),
        ),
      ),
    ];
  }

  @override
  Widget build(BuildContext context) {
    final seen = _seen;
    if (seen == null) return const SizedBox.shrink();
    final agents = asMaps(seen['agents']);
    final apps = {
      for (final a in agents)
        for (final x in asMaps(a['apps'])) asText(x['id']): asText(x['label']),
    };
    if (!apps.containsKey(_source)) _source = apps.keys.firstOrNull ?? '';
    final movable = [
      for (final a in agents)
        if (a['moved'] == null && asMaps(a['apps']).any((x) => x['id'] == _source)) a,
    ];
    _chosen.retainAll([for (final a in movable) asText(a['id'])]);
    final job = _job();
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        const SectionTitle('Move conversations from one app to another'),
        const Faint(
          'Takes a chat app’s conversation, with its history and scheduled jobs, into this app. Undo takes it back. '
          'Moving straight from one other chat app to another cannot be done safely, so it is not offered.',
        ),
        const SizedBox(height: 10),
        ?job,
        if (seen['supported'] != true) Notice('warn', 'alert', asText(seen['reason'])),
        if (!_busy && movable.isNotEmpty) ...[
          SetRow(
            'From',
            text: 'Into this app.',
            children: [
              Select<String>(
                width: double.infinity,
                label: 'Move from',
                value: _source,
                options: [for (final e in apps.entries) (e.key, e.value)],
                onChanged: (v) => setState(() {
                  _source = v;
                  _plan = null;
                }),
              ),
            ],
          ),
          for (final a in movable)
            CheckRow(
              asText(a['label']),
              _chosen.contains(a['id']),
              (on) => setState(() {
                on ? _chosen.add(asText(a['id'])) : _chosen.remove(a['id']);
                _plan = null;
              }),
            ),
          Align(
            alignment: Alignment.centerLeft,
            child: Btn(
              'Show what would change',
              onTap: _chosen.isEmpty
                  ? null
                  : () => attempt(() async {
                      final plan = await _app.api.post('/api/platform-move/plan', {
                        'source': _source,
                        'agents': _chosen.toList(),
                      });
                      if (mounted) setState(() => _plan = plan);
                    }),
            ),
          ),
          if (_plan != null) ..._planned(apps[_source] ?? _source),
        ] else if (!_busy && !agents.any((a) => a['moved'] != null))
          const Faint('No agent has a conversation in another chat app.'),
        for (final a in agents)
          if (a['moved'] != null)
            SetRow(
              asText(a['label']),
              text: 'Moved here from ${asMap(a['moved'])['label']}.',
              children: [
                Btn(
                  'Undo',
                  sm: true,
                  onTap: _busy || seen['supported'] != true
                      ? null
                      : () => _start(
                          {
                            'action': 'undo',
                            'source': asMap(a['moved'])['source'],
                            'agents': [a['id']],
                          },
                          'Take ${a['label']} back to ${asMap(a['moved'])['label']}?',
                          'Hermes is stopped for a minute or two. Everything said since the move goes back with the '
                              'conversation.',
                          'Undo the move',
                        ),
                ),
              ],
            ),
      ],
    );
  }
}
