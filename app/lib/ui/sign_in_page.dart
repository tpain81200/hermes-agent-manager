import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import 'common.dart';

class SignInPage extends StatefulWidget {
  const SignInPage({super.key});

  @override
  State<SignInPage> createState() => _SignInPageState();
}

class _SignInPageState extends State<SignInPage> {
  late final _address = TextEditingController(text: AppScope.read(context).notifier!.prefs.address);
  final _password = TextEditingController();
  bool _busy = false, _show = false;
  String? _error;

  @override
  void dispose() {
    _address.dispose();
    _password.dispose();
    super.dispose();
  }

  Future<void> _go() async {
    final base = parseServerAddress(_address.text);
    if (base == null) return setState(() => _error = 'Enter the address of your server.');
    if (_password.text.isEmpty) return setState(() => _error = 'Enter your password.');
    if (isUnprotected(base) &&
        !await confirm(
            context,
            'This connection is not encrypted',
            'Your password and conversations could be read on the way to ${base.host}. Use an https address if you can.',
            'Connect anyway')) {
      return;
    }
    if (!mounted) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      await AppScope.read(context).notifier!.signIn(base, _password.text);
    } on ApiException catch (e) {
      if (mounted) setState(() => _error = e.message);
    }
    if (mounted) setState(() => _busy = false);
  }

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final t = Theme.of(context);
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 400),
              child: AutofillGroup(
                child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                  Icon(Icons.graphic_eq, size: 56, color: t.colorScheme.primary),
                  const SizedBox(height: 12),
                  Text('Hermes Agent Manager', textAlign: TextAlign.center, style: t.textTheme.headlineSmall),
                  const SizedBox(height: 6),
                  Text('Connect to the server your agents run on.',
                      textAlign: TextAlign.center, style: TextStyle(color: t.colorScheme.onSurfaceVariant)),
                  const SizedBox(height: 24),
                  if (app.notice != null) ...[
                    Text(app.notice!, textAlign: TextAlign.center),
                    const SizedBox(height: 12),
                  ],
                  TextField(
                    key: const Key('address'),
                    controller: _address,
                    keyboardType: TextInputType.url,
                    autocorrect: false,
                    textInputAction: TextInputAction.next,
                    decoration:
                        const InputDecoration(labelText: 'Server address', hintText: 'https://my-server.example.com'),
                  ),
                  const SizedBox(height: 12),
                  TextField(
                    key: const Key('password'),
                    controller: _password,
                    obscureText: !_show,
                    autofillHints: const [AutofillHints.password],
                    onSubmitted: (_) => _busy ? null : _go(),
                    decoration: InputDecoration(
                      labelText: 'Password',
                      suffixIcon: IconButton(
                          tooltip: _show ? 'Hide' : 'Show',
                          onPressed: () => setState(() => _show = !_show),
                          icon: Icon(_show ? Icons.visibility_off : Icons.visibility)),
                    ),
                  ),
                  if (_error != null) ...[
                    const SizedBox(height: 12),
                    Text(_error!, style: TextStyle(color: t.colorScheme.error)),
                  ],
                  const SizedBox(height: 18),
                  FilledButton(
                    onPressed: _busy ? null : _go,
                    style: FilledButton.styleFrom(padding: const EdgeInsets.all(16)),
                    child: _busy
                        ? const SizedBox.square(dimension: 20, child: CircularProgressIndicator(strokeWidth: 2))
                        : const Text('Connect'),
                  ),
                ]),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
