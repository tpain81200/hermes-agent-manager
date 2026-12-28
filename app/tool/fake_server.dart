// A demo server to try the app without Hermes:  dart run tool/fake_server.dart
// Then sign in at http://127.0.0.1:9199 with the password "demo-password".
// ignore_for_file: avoid_print
import '../test/support/fake_server.dart';

Future<void> main(List<String> args) async {
  final s = await FakeServer.start(
    port: args.isEmpty ? 9199 : int.parse(args.first),
    speed: const Duration(milliseconds: 60),
  );
  print('Demo server: ${s.address}  password: ${FakeServer.password}');
}
