/// A picture for an agent: chosen here, cut square and drawn again (so that place and camera details of a photo do not
/// leave the device), kept on the server.
library;

import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:file_selector/file_selector.dart';
import 'package:material_ui/material_ui.dart';

import '../core/api.dart';
import 'dialogs.dart';
import 'kit.dart';
import 'scope.dart';
import 'settings_view.dart';

/// PNG, 512 x 512 at most. Throws [ApiException] with a message for the user.
Future<Uint8List> squarePicture(Uint8List file) async {
  if (file.length > 40 * 1024 * 1024) throw ApiException('That picture is too large.');
  final ui.Image img;
  try {
    img = (await (await ui.instantiateImageCodec(file)).getNextFrame()).image;
  } on Object {
    throw ApiException('This file is not a picture the app can open.');
  }
  final side = math.min(img.width, img.height), size = math.min(512, side);
  final rec = ui.PictureRecorder();
  Canvas(rec).drawImageRect(
    img,
    Rect.fromLTWH((img.width - side) / 2, (img.height - side) / 2, side.toDouble(), side.toDouble()),
    Rect.fromLTWH(0, 0, size.toDouble(), size.toDouble()),
    Paint()..filterQuality = FilterQuality.medium,
  );
  final small = await rec.endRecording().toImage(size, size);
  final png = await small.toByteData(format: ui.ImageByteFormat.png);
  img.dispose();
  small.dispose();
  return png!.buffer.asUint8List();
}

class PictureRow extends StatefulWidget {
  const PictureRow(this.profile, {super.key});
  final String profile;

  /// Replaced in tests.
  static Future<Uint8List?> Function() pick = () async {
    final f = await openFile(
      acceptedTypeGroups: const [
        XTypeGroup(
          label: 'Pictures',
          extensions: ['png', 'jpg', 'jpeg', 'webp'],
          mimeTypes: ['image/png', 'image/jpeg', 'image/webp'],
          uniformTypeIdentifiers: ['public.image'],
        ),
      ],
    );
    return f?.readAsBytes();
  };

  @override
  State<PictureRow> createState() => _PictureRowState();
}

class _PictureRowState extends State<PictureRow> {
  SayLine? _say;

  Future<void> _send(Future<void> Function() action) async {
    setState(() => _say = (text: 'Saving…', kind: ''));
    SayLine? after;
    final app = context.state;
    try {
      await action();
      await app.loadBoot();
      toast('Saved', 'ok');
    } on ApiException catch (e) {
      after = (text: e.message, kind: 'err');
    }
    if (mounted) setState(() => _say = after);
  }

  Future<void> _choose() async {
    final file = await PictureRow.pick();
    if (file == null || !mounted) return;
    final api = context.state.api;
    await _send(
      () async => api.post('/api/agents/picture', {
        'profile': widget.profile,
        'data_b64': base64Encode(await squarePicture(file)),
      }),
    );
  }

  @override
  Widget build(BuildContext context) {
    final app = context.app, has = app.pictureVersion(widget.profile).isNotEmpty;
    return SetRow(
      'Picture',
      text: 'Shown wherever this agent appears, for everyone who uses this server.',
      say: _say,
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            Btn(has ? 'Change picture' : 'Choose a picture', sm: true, onTap: () => unawaited(_choose())),
            if (has)
              Btn(
                'Remove',
                sm: true,
                onTap: () => _send(() => app.api.post('/api/agents/picture/remove', {'profile': widget.profile})),
              ),
          ],
        ),
      ],
    );
  }
}
