/// Microphone and speaker behind small interfaces, so the call logic can be tested without either.
library;

import 'dart:async';
import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_soloud/flutter_soloud.dart';
import 'package:record/record.dart';

import '../core/native.dart';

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

/// A recording that is playing.
abstract interface class Track {
  Duration get length;
  Duration get position;
  bool get paused;
  set paused(bool v);
  set speed(double v);
  void seek(Duration to);

  /// Completes at the end or after [stop].
  Future<void> get done;
  void stop();
}

abstract interface class Sound {
  Future<void> open({required bool call});
  Clip clip(int rate);

  /// Plays a whole file (WAV, MP3, OGG, FLAC). Throws [MicException] with a message for the user.
  Future<Track> openFile(Uint8List bytes);
}

class DeviceMic implements Mic {
  DeviceMic({this.phoneRoutes});

  /// True when the phone's own call system decides where the sound goes (car, headset, loudspeaker).
  final bool Function()? phoneRoutes;
  AudioRecorder? _rec;

  @override
  Future<Stream<Uint8List>> start({required bool call}) async {
    await stop();
    final rec = _rec = AudioRecorder();
    try {
      if (!await rec.hasPermission()) {
        throw MicException('The app may not use the microphone. Allow it in the system settings, then try again.');
      }
      // The app itself decides where the sound goes (Native.audio); the plug-in would put it on the earpiece.
      final phone = phoneRoutes?.call() ?? false;
      await rec.ios?.manageAudioSession(false);
      await Native.audio(call ? 'call' : 'record', phone: phone);
      final pcm = await rec.startStream(
        RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: 16000,
          numChannels: 1,
          echoCancel: call,
          noiseSuppress: true,
          autoGain: call,
          androidConfig: call
              ? const AndroidRecordConfig(audioSource: AndroidAudioSource.voiceCommunication, manageBluetooth: false)
              : const AndroidRecordConfig(),
        ),
      );
      // Echo cancellation can move the sound to the earpiece when it starts.
      if (call) await Native.audio('call', phone: phone);
      return pcm;
    } on MicException {
      await stop();
      rethrow;
    } on Exception catch (e) {
      await stop();
      throw MicException(
        Platform.isLinux
            ? 'Could not start the microphone. On Linux the app needs the "parecord" and "pactl" programs '
                  '(package pulseaudio-utils).'
            : 'Could not start the microphone${e is PlatformException && e.message != null ? ': ${e.message}' : '.'}',
      );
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
    await Native.audio('end');
  }
}

class DeviceSound implements Sound {
  final _engine = SoLoud.instance;
  bool? _forCall;

  @override
  Future<void> open({required bool call}) async {
    // On iOS before the device opens: it takes over what the app has set. On Android the microphone does it for a call.
    if (!call || Platform.isIOS) await Native.audio(call ? 'call' : 'play');
    // Android removes the echo of sound marked as voice communication only, so a call opens the device that way. iOS can
    // stop a device when a call ends.
    if (_engine.isInitialized && (!Native.phone || _forCall == call)) return;
    if (_engine.isInitialized) await _engine.deinitAsync();
    await _engine.init(
      sampleRate: 24000,
      bufferSize: 1024,
      channels: Channels.mono,
      androidAAudioAttributes: call ? AndroidAAudioAttributes.voiceCommunication : AndroidAAudioAttributes.mediaMusic,
    );
    _forCall = call;
  }

  @override
  Clip clip(int rate) => _SoLoudClip(_engine, rate);

  @override
  Future<Track> openFile(Uint8List bytes) async {
    await open(call: false);
    try {
      final source = await _engine.loadMem('clip-${DateTime.now().microsecondsSinceEpoch}', bytes);
      return _SoLoudTrack(_engine, source, _engine.play(source));
    } on Exception {
      throw MicException('This device cannot play this kind of recording.');
    }
  }
}

class _SoLoudTrack implements Track {
  _SoLoudTrack(this._engine, this._source, this._handle) {
    // Also over when the engine is closed, for example because a call starts.
    _source.allInstancesFinished.first.then((_) => _finish(), onError: (_) => _finish());
  }

  final SoLoud _engine;
  final AudioSource _source;
  final SoundHandle _handle;
  final _done = Completer<void>();
  bool get _on => !_done.isCompleted && _engine.isInitialized;

  @override
  Duration get length => _on ? _engine.getLength(_source) : Duration.zero;
  @override
  Duration get position => _on ? _engine.getPosition(_handle) : Duration.zero;
  @override
  bool get paused => _on && _engine.getPause(_handle);
  @override
  set paused(bool v) {
    if (_on) _engine.setPause(_handle, v);
  }

  @override
  set speed(double v) {
    if (_on) _engine.setRelativePlaySpeed(_handle, v);
  }

  @override
  void seek(Duration to) {
    if (_on) _engine.seek(_handle, to);
  }

  @override
  Future<void> get done => _done.future;
  @override
  void stop() => _finish();

  void _finish() {
    if (_done.isCompleted) return;
    _done.complete();
    if (_engine.isInitialized) unawaited(_engine.disposeSource(_source));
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
