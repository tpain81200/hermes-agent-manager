/// A login page that a reverse proxy puts in front of the server, for example one that asks for an authenticator code.
///
/// The proxy answers every request with a redirect to its own page until a cookie proves that the code was right.
/// The app reads the form on that page, asks for the code itself, and keeps the cookies in secure storage.
library;

import 'dart:convert';

import 'package:html/dom.dart' show Element;
import 'package:html/parser.dart' as html;

import 'api.dart';

/// Thrown when such a page is in the way. [page] is its address, on the same host as the server.
class GateRequired extends ApiException {
  GateRequired(this.page) : super('This server asks for a code first.', status: 401);
  final Uri page;
}

/// Cookies of one server. They are never sent anywhere else.
class CookieJar {
  CookieJar(this.origin);
  final String origin;
  final _cookies = <String, ({String value, int until, bool secure})>{};

  bool get isEmpty => _cookies.isEmpty;

  static final _name = RegExp(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$");
  static final _value = RegExp(r'^[\x21-\x3A\x3C-\x7E]*$'); // visible characters without ;

  /// Takes one Set-Cookie header. True when something changed.
  bool take(String header) {
    final parts = header.split(';');
    final eq = parts.first.indexOf('=');
    if (eq < 1) return false;
    final name = parts.first.substring(0, eq).trim(), value = parts.first.substring(eq + 1).trim();
    if (!_name.hasMatch(name) || !_value.hasMatch(value) || value.length > 4096) return false;
    int? age;
    DateTime? expires;
    var secure = false;
    for (final p in parts.skip(1)) {
      final i = p.indexOf('=');
      final key = (i < 0 ? p : p.substring(0, i)).trim().toLowerCase(), v = i < 0 ? '' : p.substring(i + 1).trim();
      if (key == 'max-age') age = int.tryParse(v);
      if (key == 'expires') expires = _httpDate(v);
      if (key == 'secure') secure = true;
    }
    final now = DateTime.now().millisecondsSinceEpoch;
    // Without an end the cookie lasts as long as a browser stays open; here 30 days. The proxy decides anyway.
    final until = age != null
        ? now + age * 1000
        : expires?.millisecondsSinceEpoch ?? now + const Duration(days: 30).inMilliseconds;
    if (until <= now) return _cookies.remove(name) != null;
    if (_cookies.length >= 30 && !_cookies.containsKey(name)) return false;
    final changed = _cookies[name]?.value != value;
    _cookies[name] = (value: value, until: until, secure: secure);
    return changed;
  }

  /// The Cookie header for a request to [to], or null.
  String? header(Uri to) {
    if (to.replace(scheme: to.scheme.replaceFirst('ws', 'http')).origin != origin) return null;
    final now = DateTime.now().millisecondsSinceEpoch;
    _cookies.removeWhere((_, c) => c.until <= now);
    final open = isUnprotected(to.replace(scheme: to.scheme.replaceFirst('ws', 'http')));
    final use = _cookies.entries.where((e) => !(open && e.value.secure));
    return use.isEmpty ? null : use.map((e) => '${e.key}=${e.value.value}').join('; ');
  }

  String encode() => jsonEncode({
    'origin': origin,
    'cookies': [
      for (final e in _cookies.entries) {'n': e.key, 'v': e.value.value, 'u': e.value.until, 's': e.value.secure},
    ],
  });

  /// Empty when [stored] belongs to another server or cannot be read.
  factory CookieJar.decode(String origin, String? stored) {
    final jar = CookieJar(origin);
    if (stored == null) return jar;
    try {
      final j = jsonDecode(stored);
      if (j is! Map || j['origin'] != origin) return jar;
      for (final c in j['cookies'] as List) {
        jar._cookies[c['n'] as String] = (value: c['v'] as String, until: c['u'] as int, secure: c['s'] == true);
      }
    } on Object {
      jar._cookies.clear();
    }
    return jar;
  }
}

DateTime? _httpDate(String s) {
  final m = RegExp(r'(\d{1,2})[ -](\w{3})[ -](\d{4}) (\d\d):(\d\d):(\d\d)').firstMatch(s);
  if (m == null) return null;
  const months = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'];
  final month = months.indexOf(m[2]!.toLowerCase()) + 1;
  if (month == 0) return null;
  int n(int i) => int.parse(m[i]!);
  return DateTime.utc(n(3), month, n(1), n(4), n(5), n(6));
}

/// The form of a gate page: where it goes, its hidden fields, and the one field the user fills in.
class GateForm {
  GateForm(
    this.action,
    this.hidden,
    this.field, {
    required this.title,
    required this.label,
    required this.error,
    required this.digits,
  });
  final Uri action;
  final Map<String, String> hidden;
  final String field;
  final String title, label, error;

  /// How many digits the code has, when the page says so.
  final int? digits;

  /// Null when the page is not a form with one code field that goes back to the same server.
  static GateForm? read(Uri page, String source) {
    final doc = html.parse(source);
    for (final form in doc.querySelectorAll('form')) {
      if ((form.attributes['method'] ?? 'get').toLowerCase() != 'post') continue;
      final action = page.resolve(form.attributes['action'] ?? '');
      if (action.origin != page.origin) continue;
      final hidden = <String, String>{};
      final open = <Element>[];
      for (final i in form.querySelectorAll('input')) {
        final type = (i.attributes['type'] ?? 'text').toLowerCase(), name = i.attributes['name'] ?? '';
        if (name.isEmpty || const {'submit', 'button', 'image', 'reset', 'checkbox', 'radio'}.contains(type)) continue;
        type == 'hidden' ? hidden[name] = i.attributes['value'] ?? '' : open.add(i);
      }
      if (open.length != 1) continue;
      final f = open.single, id = f.attributes['id'];
      final label = form.querySelectorAll('label').where((l) => l.attributes['for'] == id).firstOrNull;
      String clean(String? s) => (s ?? '').replaceAll(RegExp(r'\s+'), ' ').trim();
      return GateForm(
        action,
        hidden,
        f.attributes['name']!,
        title: clean(form.querySelector('h1, h2')?.text ?? doc.querySelector('title')?.text),
        label: clean(label?.text),
        error: clean(form.querySelector('.err, .error, [role=alert]')?.text),
        digits: int.tryParse(f.attributes['maxlength'] ?? ''),
      );
    }
    return null;
  }
}
