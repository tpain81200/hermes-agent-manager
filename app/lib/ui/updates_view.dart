/// "A newer version is out": a card on Home, a pill at the top and a part of Settings.
library;

import 'dart:async';

import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/app_state.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import '../core/updates.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';
import 'settings_view.dart';

const _restart =
    'This version also needs a restart of the Hermes gateway afterwards. The app does not do that: run hermes gateway '
    'restart on the server when no agent is working.';

/// What the update of the server is doing, or why it did not work.
typedef _Now = ({String step, String problem});
final _now = ValueNotifier<_Now>((step: '', problem: ''));

/// For tests and on sign-out.
void clearUpdate() => _now.value = (step: '', problem: '');

Updates? updatesOf(AppState app) =>
    app.boot == null ? null : Updates(asMap(app.boot!.raw['update']), app.boot!.version);

bool _hidden(AppState app, Updates u) => app.prefs.get('update.hide', '') == u.key;

Future<void> _update(BuildContext context, Updates u) async {
  final app = context.state;
  final yes = await confirm(
    context,
    title: 'Update the server to ${u.latest.isEmpty ? 'the newest version' : u.latest}?',
    yes: 'Update server',
    body: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        const Text(
          'The app is away for a moment, usually less than a minute. Agents go on working. Live calls and Claude Code '
          'sessions that run in this app end.',
        ),
        const SizedBox(height: 8),
        const Text('If the new version does not start, the server goes back to the one it has now.'),
        if (u.gatewayRestart) ...[const SizedBox(height: 8), const Text(_restart)],
      ],
    ),
  );
  if (!yes || _now.value.step.isNotEmpty) return;
  _now.value = (step: 'Looking at the new version', problem: '');
  try {
    await _follow(app, await app.api.post('/api/updates/server', {'confirm': true}), u.gatewayRestart);
  } on ApiException catch (e) {
    _now.value = (step: '', problem: e.message);
  }
}

/// Until it is over, also while the server is away.
Future<void> _follow(AppState app, Json info, bool gatewayRestart) async {
  final api = app.api;
  for (var i = 0; i < 800 && app.phase == Phase.signedIn && identical(api, app.api); i++) {
    final u = Updates(info, '');
    if (u.job.isNotEmpty && !u.running) {
      final done = u.job['state'] == 'done';
      _now.value = (step: '', problem: done ? '' : asText(u.job['error']));
      if (done) {
        toast(
          'The server now runs ${u.job['to']}.${gatewayRestart ? ' Restart the Hermes gateway when no agent is working.' : ''}',
          'ok',
        );
      }
      app.socket.nudge();
      return app.refresh();
    }
    final step = asText(u.job['step']);
    if (step.isNotEmpty) _now.value = (step: step, problem: '');
    await Future<void>.delayed(const Duration(milliseconds: 1500));
    if (app.phase != Phase.signedIn) break;
    try {
      info = await api.get('/api/updates');
    } on ApiException {
      _now.value = (step: 'The server is starting again', problem: '');
      info = const {};
    }
  }
  _now.value = app.phase == Phase.signedIn
      ? (step: '', problem: 'The server did not come back. Look at it on the computer it runs on: ./ham logs')
      : (step: '', problem: '');
}

class _Buttons extends StatelessWidget {
  const _Buttons(this.u, {this.more = const []});
  final Updates u;
  final List<Widget> more;

  @override
  Widget build(BuildContext context) {
    final busy = _now.value.step.isNotEmpty || u.running;
    return Wrap(
      spacing: 8,
      runSpacing: 8,
      children: [
        if ((u.serverBehind && !u.tooOld) || busy)
          Btn(
            busy ? 'Updating…' : 'Update server',
            sm: true,
            kind: Kind.primary,
            onTap: busy ? null : () => _update(context, u),
          ),
        if (u.appBehind && u.download.isNotEmpty)
          Btn('Download the app', sm: true, kind: Kind.primary, onTap: () => openLink(u.download)),
        if (u.changelog.isNotEmpty)
          Btn(
            'See changelog on GitHub',
            icon: 'external',
            sm: true,
            kind: Kind.ghost,
            onTap: () => openLink(u.changelog),
          ),
        if (!busy) ...more,
      ],
    );
  }
}

class _Note extends StatelessWidget {
  const _Note(this.u);
  final Updates u;

  @override
  Widget build(BuildContext context) {
    final p = context.pal, step = _now.value.step.isNotEmpty ? _now.value.step : asText(u.running ? u.job['step'] : '');
    if (step.isEmpty && _now.value.problem.isEmpty) return const SizedBox.shrink();
    return Padding(
      padding: const EdgeInsets.only(top: 8),
      child: step.isNotEmpty
          ? Row(
              children: [
                const Dot('accent pulse'),
                const SizedBox(width: 7),
                Expanded(child: Text('$step…')),
              ],
            )
          : Text(_now.value.problem, style: TextStyle(color: p.red)),
    );
  }
}

/// On Home, until it is installed or put away.
class UpdateCard extends StatelessWidget {
  const UpdateCard({super.key});

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, u = updatesOf(app);
    return ValueListenableBuilder(
      valueListenable: _now,
      builder: (context, now, _) {
        final busy = now.step.isNotEmpty || (u?.running ?? false);
        if (u == null || (!busy && now.problem.isEmpty && (!u.any || _hidden(app, u)))) return const SizedBox.shrink();
        return Panel(
          margin: const EdgeInsets.only(bottom: 16),
          child: DefaultTextStyle.merge(
            style: TextStyle(fontSize: 13, color: p.text2),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Ico('refresh', color: p.accentFg),
                    const SizedBox(width: 10),
                    Expanded(
                      child: Text(
                        u.any ? u.title : 'Update',
                        style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: p.text),
                      ),
                    ),
                  ],
                ),
                if (u.any) ...[const SizedBox(height: 6), Text(u.words)],
                if (u.serverBehind && u.gatewayRestart) ...[const SizedBox(height: 6), const Text(_restart)],
                _Note(u),
                const SizedBox(height: 12),
                _Buttons(
                  u,
                  more: [
                    Btn(
                      'Later',
                      sm: true,
                      kind: Kind.ghost,
                      onTap: () {
                        clearUpdate();
                        app.setPref((x) => x.set('update.hide', u.key));
                      },
                    ),
                  ],
                ),
              ],
            ),
          ),
        );
      },
    );
  }
}

/// Should the pill at the top say it?
bool updateWaits(AppState app) {
  final u = updatesOf(app);
  return u != null && (u.running || (u.any && !_hidden(app, u)));
}

/// In Settings.
class UpdatesSection extends StatefulWidget {
  const UpdatesSection({super.key, required this.check, required this.onCheck});

  /// Null: an older server.
  final bool? check;
  final Future<bool> Function(bool on) onCheck;

  @override
  State<UpdatesSection> createState() => _UpdatesSectionState();
}

class _UpdatesSectionState extends State<UpdatesSection> {
  Json? _info;

  @override
  void initState() {
    super.initState();
    if (widget.check != null) unawaited(_load());
  }

  Future<void> _load([bool now = false]) async {
    final api = context.state.api;
    Future<void> get() async {
      final i = now ? await api.post('/api/updates/check', const {}) : await api.get('/api/updates');
      if (mounted) setState(() => _info = i);
    }

    if (now) return attempt(get).then((_) {});
    try {
      await get();
    } on ApiException {
      // The start-up data says the same.
    }
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, boot = app.boot;
    if (boot == null) return const SizedBox.shrink();
    return ValueListenableBuilder(
      valueListenable: _now,
      builder: (context, _, _) {
        // The start-up data is loaded again all the time; only the reason for a refusal is not in it.
        final u = updatesOf(app)!, info = u.info, j = u.job, blocked = asText(_info?['blocked']);
        final state = u.tooOld || u.any
            ? (u.any ? u.words : 'This server does not look for updates yet.')
            : !u.looks
            ? 'Not looking for updates.'
            : asText(info['error']).isNotEmpty
            ? asText(info['error'])
            : u.latest.isEmpty
            ? 'Not looked yet.'
            : 'Everything is up to date.';
        final last = j.isEmpty || u.running
            ? null
            : j['state'] == 'done'
            ? 'Last update of the server: ${j['from']} to ${j['to']}, ${ago(j['at'])}.'
            : 'The last update of the server (${j['from']} to ${j['to']}, ${ago(j['at'])}) did not work. ${j['error']}';
        return Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            const SectionTitle('Updates'),
            SetRow(
              'Server ${boot.version}, app ${u.app}',
              rich: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text('$state${u.looks && info['checked_at'] != null ? ' Looked ${ago(info['checked_at'])}.' : ''}'),
                  if (u.serverBehind && u.gatewayRestart) const Text(_restart),
                  if (u.serverBehind && blocked.isNotEmpty) Text(blocked, style: TextStyle(color: context.pal.red)),
                  if (last != null) Text(last),
                  _Note(u),
                ],
              ),
              children: [
                _Buttons(
                  u,
                  more: [if (u.looks) Btn('Check now', sm: true, onTap: () => _load(true).then((_) => app.loadBoot()))],
                ),
              ],
            ),
            if (widget.check != null)
              SetRow(
                'Look for updates',
                text:
                    'The server asks the place it was installed from (GitHub) at most every six hours whether there is a '
                    'newer version. Nothing about you, your agents or the server is sent.',
                children: [
                  Seg(const [(true, 'On'), (false, 'Off')], widget.check!, (v) => unawaited(widget.onCheck(v))),
                ],
              ),
          ],
        );
      },
    );
  }
}
