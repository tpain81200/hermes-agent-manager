/// Cards that only a tap answers: approvals, questions, and private requests.
library;

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/chat_controller.dart';
import '../core/models.dart';
import 'common.dart';

class _CardFrame extends StatelessWidget {
  const _CardFrame({required this.icon, required this.title, required this.children});
  final IconData icon;
  final String title;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) {
    final c = Theme.of(context).colorScheme;
    return Container(
      margin: const EdgeInsets.symmetric(vertical: 6),
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: c.surfaceContainerHigh,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: c.primary),
      ),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: [
        Row(children: [
          Icon(icon, color: c.primary, size: 20),
          const SizedBox(width: 8),
          Expanded(child: Text(title, style: const TextStyle(fontWeight: FontWeight.w600))),
        ]),
        const SizedBox(height: 8),
        ...children,
      ]),
    );
  }
}

class CommandBox extends StatelessWidget {
  const CommandBox(this.text, {super.key});
  final String text;

  @override
  Widget build(BuildContext context) => Container(
        width: double.infinity,
        constraints: const BoxConstraints(maxHeight: 180),
        margin: const EdgeInsets.symmetric(vertical: 8),
        padding: const EdgeInsets.all(10),
        decoration: BoxDecoration(
            color: Theme.of(context).colorScheme.surfaceContainerLowest, borderRadius: BorderRadius.circular(10)),
        child: SingleChildScrollView(
          child: SelectableText(text, style: const TextStyle(fontFamily: 'monospace', fontSize: 13)),
        ),
      );
}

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
    if (widget.prompt.isApproval && answer != 'deny') {
      final ok = await confirm(context, 'Approve this action?',
          'This lets the agent run the command above on your server.', answer == 'always' ? 'Always allow' : 'Allow');
      if (!ok) return;
    }
    if (!mounted) return;
    setState(() => _busy = true);
    await attempt(context, () => widget.chat.respond(widget.prompt, answer));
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
    final p = widget.prompt;
    final choices = p.isApproval && p.choices.isEmpty ? const ['once', 'session', 'deny'] : p.choices;
    return _CardFrame(
      icon: p.isApproval ? Icons.gpp_maybe_outlined : Icons.help_outline,
      title: p.isApproval ? 'Approval needed' : 'The agent has a question',
      children: [
        if (p.description.isNotEmpty) Text(p.description),
        if (p.command.isNotEmpty) CommandBox(p.command),
        const SizedBox(height: 8),
        Wrap(spacing: 8, runSpacing: 8, children: [
          for (final c in choices)
            c == 'once' && p.isApproval
                ? FilledButton(onPressed: _busy ? null : () => _respond(c), child: Text(_labels[c]!))
                : OutlinedButton(
                    onPressed: _busy ? null : () => _respond(c),
                    style: c == 'deny' && p.isApproval
                        ? OutlinedButton.styleFrom(foregroundColor: Theme.of(context).colorScheme.error)
                        : null,
                    child: Text(p.isApproval ? _labels[c] ?? c : c)),
        ]),
        if (!p.isApproval) ...[
          const SizedBox(height: 8),
          Row(children: [
            Expanded(
              child: TextField(
                controller: _answer,
                decoration: const InputDecoration(hintText: 'Type an answer', isDense: true),
                onSubmitted: (v) => v.trim().isEmpty ? null : _respond(v.trim()),
              ),
            ),
            const SizedBox(width: 8),
            FilledButton(
                onPressed: _busy ? null : () => _answer.text.trim().isEmpty ? null : _respond(_answer.text.trim()),
                child: const Text('Answer')),
          ]),
        ],
      ],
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

class _OwnerCardState extends State<OwnerCard> {
  final _text = TextEditingController();
  bool _busy = false, _show = false;

  @override
  void dispose() {
    _text.dispose();
    super.dispose();
  }

  Future<void> _send(Json answer) async {
    final app = AppScope.read(context).notifier!;
    setState(() => _busy = true);
    await attempt(context, () => app.answerOwner(widget.request, answer));
    if (!mounted) return;
    _text.clear();
    setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final r = widget.request;
    final who = r.agentLabel.isEmpty ? 'An agent' : r.agentLabel;
    Widget cancel() =>
        TextButton(onPressed: _busy ? null : () => _send({'action': 'cancel'}), child: const Text('Decline'));
    return _CardFrame(
      icon: switch (r.kind) { 'secret' => Icons.key, 'terminal' => Icons.terminal, _ => Icons.help_outline },
      title: switch (r.kind) {
        'secret' => '$who asks for something private',
        'terminal' => '$who asks you to run a command',
        _ => '$who asks for your OK',
      },
      children: [
        if (r.label.isNotEmpty) Text(r.label, style: const TextStyle(fontWeight: FontWeight.w500)),
        if (r.purpose.isNotEmpty) Text(r.purpose),
        if (r.command.isNotEmpty) CommandBox(r.command),
        const SizedBox(height: 8),
        switch (r.kind) {
          'secret' => Row(children: [
              Expanded(
                child: TextField(
                  controller: _text,
                  obscureText: !_show,
                  autocorrect: false,
                  enableSuggestions: false,
                  decoration: InputDecoration(
                    hintText: 'Goes straight to the agent',
                    isDense: true,
                    suffixIcon: IconButton(
                        tooltip: _show ? 'Hide' : 'Show',
                        onPressed: () => setState(() => _show = !_show),
                        icon: Icon(_show ? Icons.visibility_off : Icons.visibility)),
                  ),
                ),
              ),
              const SizedBox(width: 8),
              FilledButton(
                  onPressed: _busy
                      ? null
                      : () => _text.text.isEmpty ? null : _send({'action': 'secret', 'secret': _text.text}),
                  child: const Text('Send')),
              cancel(),
            ]),
          'terminal' => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              TextField(
                controller: _text,
                maxLines: 3,
                minLines: 1,
                decoration: const InputDecoration(hintText: 'Output, if the agent needs it', isDense: true),
              ),
              const SizedBox(height: 8),
              Wrap(spacing: 8, children: [
                FilledButton(
                    onPressed: _busy ? null : () => _send({'action': 'done', 'ok': true, 'output': _text.text}),
                    child: const Text('Done')),
                OutlinedButton(
                    onPressed: _busy ? null : () => _send({'action': 'done', 'ok': false, 'output': _text.text}),
                    child: const Text('It failed')),
                TextButton(
                    onPressed: () => Clipboard.setData(ClipboardData(text: r.command)),
                    child: const Text('Copy command')),
                cancel(),
              ]),
            ]),
          _ => Wrap(spacing: 8, children: [
              FilledButton(
                  onPressed: _busy ? null : () => _send({'action': 'confirm', 'answer': true}),
                  child: const Text('Yes')),
              OutlinedButton(
                  onPressed: _busy ? null : () => _send({'action': 'confirm', 'answer': false}),
                  child: const Text('No')),
              cancel(),
            ]),
        },
      ],
    );
  }
}
