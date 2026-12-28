/// Times, sizes and numbers, written like the web app writes them, in the server's time zone.
library;

import 'package:timezone/data/latest_10y.dart' as tzdata;
import 'package:timezone/timezone.dart' as tz;

tz.Location? _location;
bool _loaded = false;
tz.Location get _zone => _location ?? tz.UTC;

void setZone(String name) {
  if (!_loaded) {
    tzdata.initializeTimeZones();
    _loaded = true;
  }
  try {
    _location = tz.getLocation(name);
  } on tz.LocationNotFoundException {
    _location = null;
  }
}

List<String> zoneNames() {
  if (!_loaded) setZone('UTC');
  return tz.timeZoneDatabase.locations.keys.where((n) => n.contains('/') && !n.startsWith('Etc/')).toList()..sort();
}

DateTime? toDate(Object? t) {
  if (t is DateTime) return t.toUtc();
  if (t is num) return DateTime.fromMillisecondsSinceEpoch((t < 1e12 ? t * 1000 : t).round(), isUtc: true);
  if (t is String && t.isNotEmpty) return DateTime.tryParse(t)?.toUtc();
  return null;
}

const _months = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December', //
];
const _days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];

tz.TZDateTime _at(DateTime d) => tz.TZDateTime.from(d, _zone);
int _day(DateTime d) {
  final t = _at(d);
  return t.year * 10000 + t.month * 100 + t.day;
}

String _clock(DateTime d) {
  final t = _at(d);
  final h = t.hour % 12 == 0 ? 12 : t.hour % 12;
  return '$h:${t.minute.toString().padLeft(2, '0')} ${t.hour < 12 ? 'AM' : 'PM'}';
}

String dayBucket(Object? v) {
  final d = toDate(v);
  if (d == null) return 'Older';
  final now = DateTime.now().toUtc();
  if (_day(d) == _day(now)) return 'Today';
  if (_day(d) == _day(now.subtract(const Duration(days: 1)))) return 'Yesterday';
  return now.difference(d) < const Duration(days: 7) ? 'This week' : 'Older';
}

String timeShort(Object? v) {
  final d = toDate(v);
  if (d == null) return '';
  final t = _at(d);
  return switch (dayBucket(d)) {
    'Today' => _clock(d),
    'Yesterday' => 'Yesterday',
    'This week' => _days[t.weekday - 1].substring(0, 3),
    _ => '${_months[t.month - 1].substring(0, 3)} ${t.day}${t.year == _at(DateTime.now()).year ? '' : ', ${t.year}'}',
  };
}

String timeOfDay(Object? v) => switch (toDate(v)) {
  null => '',
  final d => _clock(d),
};

String dateLong(Object? v) {
  final d = toDate(v);
  if (d == null) return '';
  final b = dayBucket(d), t = _at(d);
  if (b == 'Today' || b == 'Yesterday') return b;
  return '${_days[t.weekday - 1]}, ${_months[t.month - 1]} ${t.day}';
}

String fullStamp(Object? v) {
  final d = toDate(v);
  if (d == null) return '';
  final t = _at(d);
  return '${_months[t.month - 1].substring(0, 3)} ${t.day}, ${t.year}, ${_clock(d)}';
}

bool sameDay(Object? a, Object? b) {
  final x = toDate(a), y = toDate(b);
  return x != null && y != null && _day(x) == _day(y);
}

String ago(Object? v) {
  final d = toDate(v);
  if (d == null) return '—';
  final s = DateTime.now().difference(d).inSeconds;
  if (s < 45) return 'just now';
  if (s < 3600) return '${(s / 60).round()}m ago';
  if (s < 86400) return '${(s / 3600).round()}h ago';
  return '${(s / 86400).round()}d ago';
}

/// "in 5m", for something planned.
String until(Object? v) {
  final d = toDate(v);
  if (d == null) return '';
  final s = d.difference(DateTime.now()).inSeconds;
  if (s < 0) return 'due';
  if (s < 3600) return 'in ${s < 90 ? 1 : (s / 60).round()}m';
  if (s < 86400) return 'in ${(s / 3600).round()}h';
  return 'in ${(s / 86400).round()}d';
}

String duration(Object? sec) {
  if (sec is! num) return '—';
  final s = sec < 0 ? 0 : sec.round();
  final d = s ~/ 86400, h = s % 86400 ~/ 3600, m = s % 3600 ~/ 60;
  if (d > 0) return '${d}d ${h}h';
  if (h > 0) return '${h}h ${m}m';
  return m > 0 ? '${m}m' : '${s}s';
}

String bytes(Object? v) {
  if (v is! num) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  var n = v.toDouble(), i = 0;
  while (n >= 1024 && i < u.length - 1) {
    n /= 1024;
    i++;
  }
  return '${n < 10 && i > 0 ? n.toStringAsFixed(1) : n.round()} ${u[i]}';
}

String number(Object? v) =>
    v is! num ? '—' : v.round().toString().replaceAllMapped(RegExp(r'\B(?=(\d{3})+$)'), (_) => ',');

String compact(Object? v) {
  if (v is! num) return '—';
  for (final (size, unit) in const [(1e9, 'B'), (1e6, 'M'), (1e3, 'K')]) {
    if (v >= size) return '${(v / size).toStringAsFixed(1).replaceFirst(RegExp(r'\.0$'), '')}$unit';
  }
  return '${v.round()}';
}
