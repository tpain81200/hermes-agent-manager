/// Cards that only a tap answers: approvals, questions, and private requests of an agent.
library;

import 'dart:async';

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/chat_controller.dart';
import '../core/fmt.dart';
import '../core/models.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'md.dart';
import 'parts.dart';
import 'scope.dart';

class PromptCard extends StatefulWidget {
  const PromptCard({super.key, required this.chat, required this.prompt});
  final ChatController chat;
  final Prompt prompt;

  @override
  State<PromptCard> createState() => _PromptCardState();
}

class _PromptCardState extends State<PromptCard> {
  final _answer = TextEditingController();
  bool _busy = false;

  @override
  void dispose() {
    _answer.dispose();
    super.dispose();
  }

  Future<void> _respond(String answer) async {
    if (answer.isEmpty) return;
    if (widget.prompt.isApproval && answer != 'deny') {
      final ok = await confirm(
        context,
        title: 'Approve this action?',
        text: 'This lets the agent run the command above on your server.',
        yes: answer == 'always' ? 'Always allow' : 'Allow',
        danger: true,
      );
      if (!ok) return;
    }
    if (!mounted) return;
    setState(() => _busy = true);
    await attempt(() => widget.chat.respond(widget.prompt, answer));
    if (mounted) setState(() => _busy = false);
  }

  static const _labels = {
    'once': 'Allow once',
    'session': 'Allow for this session',
    'always': 'Always allow',
    'deny': 'Deny',
  };

  @override
  Widget build(BuildContext context) {
    final c = context.pal, p = widget.prompt;
    final choices = p.isApproval && p.choices.isEmpty ? const ['once', 'session', 'deny'] : p.choices;
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
      decoration: BoxDecoration(
        color: Color.alphaBlend(c.amber.withValues(alpha: .06), c.bg),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: c.amber.withValues(alpha: .45)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            children: [
              Ico(p.isApproval ? 'alert' : 'info', color: c.amber),
              const SizedBox(width: 8),
              Text(
                p.isApproval ? 'Approval needed' : 'The agent has a question',
                style: TextStyle(fontWeight: FontWeight.w600, color: c.amber),
              ),
            ],
          ),
          if (p.description.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text(p.description)),
          if (p.command.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Out(p.command)),
          const SizedBox(height: 8),
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              for (final a in choices)
                Btn(
                  p.isApproval ? _labels[a] ?? a : a,
                  sm: true,
                  kind: !p.isApproval
                      ? Kind.plain
                      : a == 'deny'
                      ? Kind.danger
                      : a == 'once'
                      ? Kind.primary
                      : Kind.plain,
                  onTap: _busy ? null : () => _respond(a),
                ),
            ],
          ),
          if (!p.isApproval)
            Padding(
              padding: EdgeInsets.only(top: choices.isEmpty ? 0 : 6),
              child: Row(
                children: [
                  Expanded(
                    child: Field(
                      controller: _answer,
                      label: 'Answer',
                      hint: 'Type an answer',
                      onSubmitted: (v) => _respond(v.trim()),
                    ),
                  ),
                  const SizedBox(width: 6),
                  Btn(
                    'Answer',
                    sm: true,
                    kind: Kind.primary,
                    onTap: _busy ? null : () => _respond(_answer.text.trim()),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
  }
}

/// An agent asks for a password, a yes or no, or a command to run in a terminal. Nothing typed here is kept.
class OwnerCard extends StatefulWidget {
  const OwnerCard({super.key, required this.request});
  final OwnerRequest request;

  @override
  State<OwnerCard> createState() => _OwnerCardState();
}

class _OwnerCardState extends State<OwnerCard> with Every {
  final _text = TextEditingController();
  bool _busy = false, _show = false, _share = false;

  @override
  void initState() {
    super.initState();
    every(const Duration(seconds: 1), () => setState(() {}));
  }

  @override
  void dispose() {
    _text.dispose();
    super.dispose();
  }

  Future<void> _send(Json answer, [String? said, String kind = '']) async {
    final app = context.state;
    setState(() => _busy = true);
    final ok = await attempt(() => app.answerOwner(widget.request, answer));
    if (ok && said != null) toast(said, kind);
    if (!mounted) return;
    if (ok || widget.request.kind == 'secret') _text.clear();
    setState(() {
      _busy = false;
      _show = false;
    });
  }

  void _copy(String said) {
    unawaited(Clipboard.setData(ClipboardData(text: widget.request.command)));
    toast(said, 'ok');
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, p = context.pal, r = widget.request, phone = context.phone;
    final left = r.expires == 0
        ? double.infinity
        : r.expires - DateTime.now().millisecondsSinceEpoch / 1000 - app.clockSkew;
    final over = left <= 0, off = _busy || over;
    String two(int n) => n.toString().padLeft(2, '0');
    final time = over ? 'expired' : 'expires in ${left ~/ 60}:${two(left.toInt() % 60)}';
    Widget btn(String t, Kind k, VoidCallback f, [String? icon]) =>
        Btn(t, kind: k, icon: icon, height: phone ? 40 : 32, onTap: off ? null : f);
    Widget row(List<Widget> b) => Padding(
      padding: const EdgeInsets.only(top: 8),
      child: Wrap(alignment: WrapAlignment.end, spacing: 6, runSpacing: 6, children: b),
    );
    Widget cancel() => btn('Cancel', Kind.ghost, () => _send({'action': 'cancel'}, 'Request cancelled'));
    final term = app.terminalUrl.isNotEmpty;
    return Opacity(
      opacity: over
          ? .55
          : _busy
          ? .7
          : 1,
      child: Container(
        margin: const EdgeInsets.fromLTRB(3, 3, 3, 8),
        padding: EdgeInsets.symmetric(horizontal: phone ? 12 : 14, vertical: 12),
        decoration: BoxDecoration(
          color: Color.alphaBlend(p.accent.withValues(alpha: .07), p.panel),
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: left < 60 && !over ? p.amber.withValues(alpha: .6) : p.accentLine),
          boxShadow: over ? null : [BoxShadow(color: p.accentSoft, spreadRadius: 3)],
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            DefaultTextStyle.merge(
              style: TextStyle(fontSize: 12.5, color: p.muted),
              child: Row(
                children: [
                  AgentAvatar(r.profile, label: r.agentLabel, sm: true),
                  const SizedBox(width: 8),
                  Flexible(
                    child: Text(
                      r.agentLabel,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(fontWeight: FontWeight.w700, color: p.text),
                    ),
                  ),
                  if (!phone) ...[
                    const SizedBox(width: 8),
                    Container(
                      padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                      decoration: BoxDecoration(color: p.accentSoft, borderRadius: BorderRadius.circular(99)),
                      child: Text(switch (r.kind) {
                        'secret' => 'Private input',
                        'terminal' => 'Run in your terminal',
                        _ => r.approval ? 'Approval' : 'Question',
                      }, style: TextStyle(fontSize: 11, fontWeight: FontWeight.w600, color: p.accentFg)),
                    ),
                  ],
                  const Spacer(),
                  const Ico('clock', size: 14),
                  const SizedBox(width: 8),
                  if (left.isFinite) Text(time),
                ],
              ),
            ),
            const SizedBox(height: 8),
            Text(r.label, style: const TextStyle(fontSize: 14.5, fontWeight: FontWeight.w700)),
            if (r.purpose.isNotEmpty)
              Padding(
                padding: const EdgeInsets.only(top: 8),
                child: r.approval
                    ? Pre(r.purpose, wrap: true, maxHeight: 260)
                    : Text(r.purpose, style: TextStyle(fontSize: 13, color: p.text2)),
              ),
            ...switch (r.kind) {
              'secret' => [
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: Field(
                        controller: _text,
                        label: 'Value for: ${r.label}',
                        hint: 'Type it here — it goes only to the waiting command',
                        secret: !_show,
                        fixed: true,
                        enabled: !off,
                        height: phone ? 44 : 40,
                        onSubmitted: (_) => _secret(),
                      ),
                    ),
                    const SizedBox(width: 6),
                    IconBtn(
                      'eye',
                      _show ? 'Hide the value' : 'Show the value',
                      on: _show,
                      onTap: off ? null : () => setState(() => _show = !_show),
                    ),
                  ],
                ),
                row([cancel(), btn('Submit', Kind.primary, _secret, 'check')]),
                const SizedBox(height: 8),
                Row(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Ico('info', size: 13, color: p.faint),
                    const SizedBox(width: 6),
                    const Expanded(
                      child: Faint(
                        'Goes straight to the command that asked. It never enters the chat, the agent’s context or any log.',
                        size: 11.5,
                      ),
                    ),
                  ],
                ),
              ],
              'terminal' => [
                const SizedBox(height: 8),
                Stack(
                  children: [
                    Pre(r.command, wrap: true, maxHeight: 180),
                    Positioned(
                      top: 6,
                      right: 6,
                      child: Btn('Copy', icon: 'copy', sm: true, onTap: () => _copy('Command copied')),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                DefaultTextStyle.merge(
                  style: TextStyle(fontSize: 12.5, color: p.text2),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        term
                            ? '1.  Run in terminal opens your web terminal and copies the command.'
                            : '1.  Copy the command and open a terminal on the computer Hermes runs on.',
                      ),
                      const Text(
                        '2.  Paste it at the prompt, check it, press Enter. Type any password straight into that prompt.',
                      ),
                      Text(
                        r.watchFor.isNotEmpty
                            ? '3.  It is done when you see: “${r.watchFor}”. Then come back and press Done.'
                            : '3.  When it finishes, come back here and press Done or It failed.',
                      ),
                    ],
                  ),
                ),
                const SizedBox(height: 8),
                Tap(
                  onTap: () => setState(() => _share = !_share),
                  builder: (_, _) => Row(
                    children: [
                      Ico(_share ? 'chevDown' : 'chev', size: 12, color: p.muted),
                      const SizedBox(width: 6),
                      Text('Share some output (optional)', style: TextStyle(fontSize: 12.5, color: p.muted)),
                    ],
                  ),
                ),
                if (_share)
                  Padding(
                    padding: const EdgeInsets.only(top: 6),
                    child: Field(
                      controller: _text,
                      editor: true,
                      minHeight: 80,
                      label: 'Output',
                      hint: 'Optional: paste the last few lines of output to share with the agent. Never paste a password.',
                    ),
                  ),
                row([
                  cancel(),
                  btn(
                    'It failed',
                    Kind.danger,
                    () => _send({'action': 'done', 'ok': false, 'output': _text.text}, 'Told the agent it failed'),
                  ),
                  btn(term ? 'Run in terminal' : 'Copy command', Kind.primary, () {
                    _copy(term ? 'Command copied. Paste it into the terminal and press Enter.' : 'Command copied');
                    if (term) openLink(app.terminalUrl);
                  }, term ? 'terminal' : 'copy'),
                  btn(
                    'Done, it worked',
                    Kind.primary,
                    () => _send({'action': 'done', 'ok': true, 'output': _text.text}, 'Told the agent it worked', 'ok'),
                    'check',
                  ),
                ]),
              ],
              _ => [
                row([
                  btn(
                    r.approval ? 'Deny' : 'No',
                    r.approval ? Kind.danger : Kind.plain,
                    () => _send({'action': 'confirm', 'answer': false}),
                  ),
                  btn(
                    r.approval ? 'Approve' : 'Yes',
                    Kind.primary,
                    () => _send({'action': 'confirm', 'answer': true}, r.approval ? 'Approved, once' : null, 'ok'),
                  ),
                ]),
              ],
            },
          ],
        ),
      ),
    );
  }

  void _secret() {
    if (_text.text.isEmpty) return;
    unawaited(
      _send(
        {'action': 'secret', 'secret': _text.text},
        'Sent to the waiting command. It was not added to the chat.',
        'ok',
      ),
    );
  }
}

/// Every open request, and the last ones that are done.
Future<void> showOwnerRequests(BuildContext context) => showBox<void>(context, width: 860, (context) {
  final app = context.app, p = context.pal;
  return DialogFrame(
    title: 'Agent requests',
    icon: 'keyboard',
    onClose: () => Navigator.pop(context),
    body: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (app.ownerRequests.isEmpty)
          Padding(
            padding: const EdgeInsets.all(18),
            child: Text(
              'Nothing is waiting for you.',
              textAlign: TextAlign.center,
              style: TextStyle(fontSize: 13, color: p.muted),
            ),
          ),
        for (final r in app.ownerRequests) OwnerCard(key: ValueKey(r.id), request: r),
        if (app.ownerRecent.isNotEmpty) ...[
          const SizedBox(height: 10),
          Text(
            'RECENT',
            style: TextStyle(fontSize: 11.5, fontWeight: FontWeight.w700, color: p.muted),
          ),
          for (final x in app.ownerRecent.take(8))
            Padding(
              padding: const EdgeInsets.only(top: 4),
              child: DefaultTextStyle.merge(
                style: TextStyle(fontSize: 12.5, color: p.text2),
                child: Row(
                  children: [
                    Text(asText(x['label_profile']), style: const TextStyle(fontWeight: FontWeight.w700)),
                    const SizedBox(width: 8),
                    Expanded(child: Text(asText(x['label']), maxLines: 1, overflow: TextOverflow.ellipsis)),
                    const SizedBox(width: 8),
                    Text(
                      asText(x['status']),
                      style: TextStyle(
                        fontSize: 11,
                        color: switch (x['status']) {
                          'answered' || 'approved' || 'done' => p.green,
                          'failed' || 'expired' => p.amber,
                          _ => null,
                        },
                      ),
                    ),
                    const SizedBox(width: 8),
                    Faint(timeOfDay(x['finished'])),
                  ],
                ),
              ),
            ),
        ],
      ],
    ),
  );
});
