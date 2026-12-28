/// Sign in: the server's address and password. When a login page in front of the server asks for a code, that comes first.
library;

import 'package:flutter/services.dart';
import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import '../core/gate.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'parts.dart';
import 'scope.dart';

class _Frame extends StatelessWidget {
  const _Frame({required this.title, required this.note, required this.children});
  final String title, note;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Scaffold(
    body: DefaultTextStyle(
      style: TextStyle(fontSize: context.phone ? 15 : 14, height: 1.5, color: context.pal.text),
      child: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(20),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 380),
              child: Panel(
                padding: const EdgeInsets.all(26),
                child: AutofillGroup(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: [
                      Text(title, style: const TextStyle(fontSize: 26, height: 1.3, fontWeight: FontWeight.w700)),
                      const SizedBox(height: 14),
                      Text(note, style: TextStyle(color: context.pal.muted)),
                      const SizedBox(height: 14),
                      ...children,
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    ),
  );
}

Widget _error(BuildContext context, String? text) => Padding(
  padding: const EdgeInsets.only(top: 14),
  child: ConstrainedBox(
    constraints: const BoxConstraints(minHeight: 18),
    child: Semantics(
      liveRegion: true,
      child: Text(text ?? '', style: TextStyle(fontSize: 13, color: context.pal.red)),
    ),
  ),
);

class SignInPage extends StatefulWidget {
  const SignInPage({super.key});

  @override
  State<SignInPage> createState() => _SignInPageState();
}

class _SignInPageState extends State<SignInPage> {
  late final _address = TextEditingController(text: context.state.prefs.address);
  final _password = TextEditingController();
  bool _busy = false;
  String? _error_;
  GateRequired? _gate;
  Uri? _base;

  @override
  void dispose() {
    _address.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _go() async {
    if (_busy) return;
    final base = _base = parseServerAddress(_address.text);
    if (base == null) return setState(() => _error_ = 'Enter the address of your server.');
    if (_password.text.isEmpty) return setState(() => _error_ = 'Enter your password.');
    if (isUnprotected(base) &&
        !await confirm(
          context,
          title: 'This connection is not encrypted',
          text:
              'Your password and conversations could be read on the way to ${base.host}. '
              'Use an https address if you can.',
          yes: 'Connect anyway',
          danger: true,
        )) {
      return;
    }
    if (!mounted) return;
    setState(() {
      _busy = true;
      _error_ = null;
    });
    try {
      await context.state.signIn(base, _password.text);
      TextInput.finishAutofillContext();
    } on GateRequired catch (g) {
      if (mounted) setState(() => _gate = g);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error_ = e.message);
    }
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final gate = _gate;
    if (gate != null) {
      return GatePage(
        base: _base!,
        gate: gate,
        onDone: () {
          setState(() => _gate = null);
          _go();
        },
        onBack: () => setState(() => _gate = null),
      );
    }
    return _Frame(
      title: 'Hermes Agent Manager',
      note: context.app.notice ?? 'Sign in to your server.',
      children: [
        const Text('Server address', style: TextStyle(fontSize: 13)),
        const SizedBox(height: 6),
        Field(
          key: const Key('address'),
          controller: _address,
          label: 'Server address',
          hint: 'https://my-server.example.com',
          height: 44,
          keyboard: TextInputType.url,
          autofill: const [AutofillHints.url],
          next: true,
        ),
        const SizedBox(height: 14),
        const Text('Password', style: TextStyle(fontSize: 13)),
        const SizedBox(height: 6),
        Field(
          key: const Key('password'),
          controller: _password,
          label: 'Password',
          secret: true,
          height: 44,
          autofill: const [AutofillHints.password],
          onSubmitted: (_) => _go(),
        ),
        const SizedBox(height: 14),
        Btn(_busy ? 'Signing in…' : 'Sign in', kind: Kind.primary, height: 44, onTap: _busy ? null : _go),
        _error(context, _error_),
      ],
    );
  }
}

/// Shows the code form of a login page in front of the server, and fills it in there.
class GatePage extends StatefulWidget {
  const GatePage({super.key, required this.base, required this.gate, this.onDone, required this.onBack});
  final Uri base;
  final GateRequired gate;
  final VoidCallback? onDone;
  final VoidCallback onBack;

  @override
  State<GatePage> createState() => _GatePageState();
}

class _GatePageState extends State<GatePage> {
  final _code = TextEditingController(), _focus = FocusNode();
  GateForm? _form;
  String? _problem;
  bool _busy = false;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _code.dispose();
    _focus.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() => _problem = null);
    try {
      final f = await context.state.gateForm(widget.base, widget.gate);
      if (mounted) setState(() => _form = f);
    } on ApiException catch (e) {
      if (mounted) setState(() => _problem = e.message);
    }
  }

  Future<void> _send() async {
    final form = _form, code = _code.text.trim();
    if (_busy || form == null || code.isEmpty) return;
    setState(() {
      _busy = true;
      _problem = null;
    });
    String? no;
    try {
      no = await context.state.gateAnswer(widget.base, form, code);
    } on ApiException catch (e) {
      no = e.message;
    }
    if (!mounted) return;
    _code.clear();
    setState(() {
      _busy = false;
      _problem = no;
    });
    no == null ? widget.onDone?.call() : _focus.requestFocus();
  }

  @override
  Widget build(BuildContext context) {
    final form = _form;
    final label = form == null || form.label.isEmpty ? 'Code' : form.label;
    return _Frame(
      title: 'One more step',
      note:
          '${widget.base.host} is protected by a login page that asks for a code, '
          'for example from your authenticator app.',
      children: [
        if (form == null && _problem == null) const Center(child: Spinner(size: 18)),
        if (form != null) ...[
          Text(label, style: const TextStyle(fontSize: 13)),
          const SizedBox(height: 6),
          Field(
            key: const Key('gate-code'),
            controller: _code,
            focus: _focus,
            label: label,
            height: 44,
            autofocus: true,
            fixed: true,
            keyboard: form.digits == null ? null : TextInputType.number,
            autofill: const [AutofillHints.oneTimeCode],
            maxLength: form.digits,
            onSubmitted: (_) => _send(),
          ),
          const SizedBox(height: 14),
          Btn(_busy ? 'Checking…' : 'Continue', kind: Kind.primary, height: 44, onTap: _busy ? null : _send),
        ] else if (_problem != null)
          Btn('Try again', height: 44, onTap: _load),
        const SizedBox(height: 8),
        Btn('Back to sign in', kind: Kind.ghost, onTap: widget.onBack),
        _error(context, _problem),
      ],
    );
  }
}
