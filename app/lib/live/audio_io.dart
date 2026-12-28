/// Microphone and speaker behind small interfaces, so the call logic can be tested without either.
library;

import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_soloud/flutter_soloud.dart';
import 'package:record/record.dart';

class MicException implements Exception {
  MicException(this.message);
  final String message;
  @override
  String toString() => message;
}

abstract interface class Mic {
  /// Raw 16-bit little-endian mono PCM at 16 kHz. Throws [MicException] with a message for the user.
  Future<Stream<Uint8List>> start({required bool call});
  Future<void> stop();
}

/// One piece of speech that plays while it is still arriving.
abstract interface class Clip {
  void add(Uint8List pcm);

  /// No more data will come.
  void end();

  /// Completes when everything was played, or after [stop].
  Future<void> get done;
  set volume(double v);
  void stop();
}

abstract interface class Sound {
  Future<void> open({required bool call});
  Clip clip(int rate);

  /// Plays a whole file (WAV, MP3, OGG, FLAC, M4A). Completes when it ends or [stopFile] is called.
  Future<void> playFile(Uint8List bytes);
  void stopFile();
}

class DeviceMic implements Mic {
  AudioRecorder? _rec;

  @override
  Future<Stream<Uint8List>> start({required bool call}) async {
    await stop();
    final rec = _rec = AudioRecorder();
    try {
      if (!await rec.hasPermission()) {
        throw MicException('The app may not use the microphone. Allow it in the system settings, then try again.');
      }
      return await rec.startStream(RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: 16000,
        numChannels: 1,
        echoCancel: call,
        noiseSuppress: true,
        autoGain: call,
        androidConfig: call
            ? const AndroidRecordConfig(
                audioSource: AndroidAudioSource.voiceCommunication,
                audioManagerMode: AudioManagerMode.modeInCommunication,
                speakerphone: true,
              )
            : const AndroidRecordConfig(),
      ));
    } on MicException {
      await stop();
      rethrow;
    } on Exception catch (e) {
      await stop();
      throw MicException(Platform.isLinux
          ? 'Could not start the microphone. On Linux the app needs the "parecord" and "pactl" programs '
              '(package pulseaudio-utils).'
          : 'Could not start the microphone${e is PlatformException && e.message != null ? ': ${e.message}' : '.'}');
    }
  }

  @override
  Future<void> stop() async {
    final r = _rec;
    _rec = null;
    if (r == null) return;
    try {
      await r.stop();
      await r.dispose();
    } on Exception {
      // It was not running.
    }
  }
}

class DeviceSound implements Sound {
  final _engine = SoLoud.instance;
  bool? _forCall;
  SoundHandle? _file;

  @override
  Future<void> open({required bool call}) async {
    // Android removes the echo of sound marked as voice communication only, so a call opens the device that way.
    if (_engine.isInitialized && (!Platform.isAndroid || _forCall == call)) return;
    if (_engine.isInitialized) await _engine.deinitAsync();
    await _engine.init(
      sampleRate: 24000,
      bufferSize: 1024,
      channels: Channels.mono,
      androidAAudioAttributes:
          call ? AndroidAAudioAttributes.voiceCommunication : AndroidAAudioAttributes.mediaMusic,
    );
    _forCall = call;
  }

  @override
  Clip clip(int rate) => _SoLoudClip(_engine, rate);

  @override
  Future<void> playFile(Uint8List bytes) async {
    await open(call: false);
    stopFile();
    final AudioSource source;
    try {
      source = await _engine.loadMem('clip-${DateTime.now().microsecondsSinceEpoch}', bytes);
    } on Exception {
      throw MicException('This device cannot play this kind of recording.');
    }
    try {
      // Also over when the engine is closed, for example because a call starts.
      final ended = source.allInstancesFinished.first.then((_) {}, onError: (Object _) {});
      _file = _engine.play(source);
      await ended;
    } finally {
      if (_engine.isInitialized) await _engine.disposeSource(source);
    }
  }

  @override
  void stopFile() {
    final f = _file;
    _file = null;
    if (f != null && _engine.isInitialized) unawaited(_engine.stop(f));
  }
}

class _SoLoudClip implements Clip {
  _SoLoudClip(this._engine, this._rate) {
    _source = _engine.setBufferStream(
      bufferingType: BufferingType.released,
      bufferingTimeNeeds: 0.12,
      sampleRate: _rate,
      channels: Channels.mono,
      format: BufferType.s16le,
      maxBufferSizeDuration: const Duration(minutes: 5),
    );
    _source.allInstancesFinished.first.then((_) => _finish(), onError: (_) => _finish());
  }

  final SoLoud _engine;
  final int _rate;
  late final AudioSource _source;
  final _done = Completer<void>();
  SoundHandle? _handle;
  DateTime? _began;
  int _bytes = 0;
  Timer? _late;
  double _volume = 1;

  @override
  void add(Uint8List pcm) {
    if (_done.isCompleted || pcm.isEmpty) return;
    _engine.addAudioDataStream(_source, pcm);
    _bytes += pcm.length;
    if (_handle == null) {
      _handle = _engine.play(_source, volume: _volume);
      _began = DateTime.now();
    }
  }

  @override
  void end() {
    if (_done.isCompleted) return;
    if (_handle == null) return _finish();
    _engine.setDataIsEnded(_source);
    // Should the engine never report the end, do not keep the next sentence waiting.
    final length = Duration(milliseconds: _bytes * 1000 ~/ (_rate * 2));
    final left = length - DateTime.now().difference(_began!);
    _late = Timer((left.isNegative ? Duration.zero : left) + const Duration(milliseconds: 1500), _finish);
  }

  @override
  Future<void> get done => _done.future;

  @override
  set volume(double v) {
    _volume = v;
    final h = _handle;
    if (h != null && !_done.isCompleted) _engine.setVolume(h, v);
  }

  @override
  void stop() => _finish();

  void _finish() {
    if (_done.isCompleted) return;
    _late?.cancel();
    _done.complete();
    if (_engine.isInitialized) unawaited(_engine.disposeSource(_source));
  }
}
