/// Live call: a hands-free talk with an agent, in its real conversation.
///
/// microphone -> [Vad] -> /api/live/transcribe -> live_send -> the conversation
/// the conversation's own live events -> [SentenceCutter] -> /api/live/speak -> [Speaker]
///
/// The call never answers a card: while an approval, a question or a private request is open, the microphone is ignored
/// and the card has to be tapped.
library;

import 'dart:async';

import 'package:flutter/foundation.dart';

import '../core/api.dart';
import '../core/chat_controller.dart';
import '../core/models.dart';
import 'audio_io.dart';
import 'live_core.dart';
import 'speaker.dart';

enum CallState {
  connecting('Connecting…'),
  listening('Listening'),
  hearing('Hearing you'),
  transcribing('Got it…'),
  thinking('Thinking'),
  working('Working'),
  speaking('Speaking'),
  waiting('Needs your tap'),
  reconnecting('Reconnecting…'),
  muted('Muted');

  const CallState(this.label);
  final String label;
}

class _Job {
  _Job(this.result);
  final Future<String> result;
  String? text;
}

/// Something said that was not handed over yet.
class _Said {
  _Said(this.job, {required this.over, required this.playing});
  final _Job job;
  final bool over, playing;
}

/// Push to talk: what is recorded while the button is down.
class _Hold {
  _Hold({required this.over});
  final bool over;
  final frames = <Float32List>[];
  final clock = Stopwatch()..start();
  int tail = 0;
  bool latched = false;
}

class LiveCall extends ChangeNotifier {
  LiveCall({
    required this.chat,
    required this.mic,
    required this.sound,
    required this.transcribe,
    required Speak speak,
    this.warm,
    this.privateRequestOpen,
    this.pause = TurnPause.normal,
    this.talkOver = true,
    this.ptt = false,
    this.hangUp,
  }) {
    speaker = Speaker(sound, speak, onChange: _refresh, onProblem: _note);
  }

  final ChatController chat;
  final Mic mic;
  final Sound sound;
  final Future<String> Function(Uint8List wav) transcribe;
  final Future<void> Function()? warm;

  /// Is a private request of this agent on the screen?
  final bool Function()? privateRequestOpen;
  final TurnPause pause;

  /// May talking interrupt the reply? Otherwise only a tap does.
  final bool talkOver;

  /// Push to talk: the microphone only counts while the button is held.
  bool ptt;

  /// Tells the server that the call is over, with words that were not delivered yet. True: the agent works on.
  final Future<bool> Function(String text, {required bool interrupted})? hangUp;

  /// For the page: the agent works on, or the last words were lost.
  void Function(String message, {required bool failed})? onHungUp;
  late final Speaker speaker;

  static const _speculateMs = 300; // transcribe this soon into a pause; thrown away when the person goes on
  static const _maxUtteranceMs = 90000;
  static const _tapMs = 300; // a shorter press keeps listening until the next tap
  static const _tailFrames = 10; // the last syllable after letting go still counts (0.2 s)

  final vad = Vad();
  final _framer = PcmFramer();
  final _cutter = SentenceCutter();
  final DateTime startedAt = DateTime.now();

  CallState state = CallState.connecting;
  bool muted = false, ended = false;

  /// Set when the call ended by itself.
  String? endMessage;
  String captionYou = '', captionAgent = '', note = '';
  String? tool;
  DateTime? busySince;

  StreamSubscription<Uint8List>? _micSub;
  StreamSubscription<ChatEvent>? _events;
  Timer? _timer, _settle;
  bool _ready = false, _awaiting = false, _drop = false, _talkedOver = false;
  int _transcribing = 0, _nudges = 0;
  final _unsent = <_Said>[];
  _Hold? _hold;
  bool get holding => _hold != null;
  bool get latched => _hold?.latched ?? false;
  _Job? _spec;
  String _segment = '', _spoken = '';
  DateTime _quietSince = DateTime.now(), _lastEvent = DateTime.now();
  int _sentAfter = 0;
  Future<void> _chain = Future.value();

  /// Loudness between 0 and 1, for the circle.
  double get level => state == CallState.speaking
      ? speaker.loudness
      : muted || !_ready || (ptt && _hold == null)
      ? 0
      : (vad.level * 9).clamp(0, 1).toDouble();

  // ------------------------------------------------------------------------------------------ start / end

  Future<void> start() async {
    try {
      await sound.open(call: true);
      final pcm = await mic.start(call: true);
      if (ended) return unawaited(mic.stop());
      _micSub = pcm.listen(
        _onPcm,
        onDone: () => end('The microphone was disconnected.'),
        onError: (Object _) => end('The microphone stopped working.'),
      );
    } on MicException catch (e) {
      return end(e.message);
    } on Exception {
      return end('Could not start the sound output.');
    }
    unawaited(warm?.call().catchError((Object _) {}));
    unawaited(chat.ensureLoaded());
    _sentAfter = chat.lastRowId;
    _events = chat.events.listen(_onEvent);
    chat.addListener(_refresh);
    _timer = Timer.periodic(const Duration(milliseconds: 400), (_) => _tick());
    _ready = true;
    _refresh();
  }

  void end([String? message]) {
    if (ended) return;
    if (_ready) unawaited(_handOver());
    ended = true;
    endMessage = message;
    _timer?.cancel();
    _settle?.cancel();
    unawaited(_events?.cancel());
    chat.removeListener(_refresh);
    speaker.clear();
    unawaited(_micSub?.cancel());
    unawaited(mic.stop());
    notifyListeners();
  }

  /// The agent finishes its work after the call. What was said just before hanging up is still sent.
  Future<void> _handOver() async {
    _finishOpen();
    final waiting = [..._unsent];
    _unsent.clear();
    final tell = hangUp;
    if (tell == null) return;
    final said = <String>[];
    var over = false;
    for (final u in waiting) {
      var text = '';
      try {
        text = await u.job.result;
      } on ApiException {
        continue;
      }
      if (words(text).isEmpty || (u.playing && isEcho(text, _heard))) continue;
      said.add(text);
      over |= u.over;
    }
    try {
      if (await tell(said.join(' '), interrupted: over)) onHungUp?.call('', failed: false);
    } on ApiException catch (e) {
      if (said.isNotEmpty) onHungUp?.call('Your last words were not sent: ${e.message}', failed: true);
    }
  }

  /// Ends the turn that is being spoken, and sends it.
  void _finishOpen() {
    if (held) return;
    if (vad.speaking) {
      _finishUtterance();
    } else if (_hold != null) {
      _finishHold();
    }
  }

  @override
  void dispose() {
    end();
    super.dispose();
  }

  // ------------------------------------------------------------------------------------------ the person's side

  /// Something on the screen needs a tap: speech is ignored until that is dealt with.
  bool get held => chat.prompts.isNotEmpty || (privateRequestOpen?.call() ?? false);

  void _onPcm(Uint8List bytes) {
    for (final f in _framer.push(bytes)) {
      onFrame(f);
    }
  }

  @visibleForTesting
  void onFrame(Float32List f) {
    if (ended) return;
    if (ptt) return _onHoldFrame(f);
    if (muted || held) {
      if (vad.speaking || vad.maybe) _dropUtterance();
      return;
    }
    final playing = speaker.audible;
    if (playing && !talkOver) return vad.reset();
    switch (vad.push(f, playing: playing)) {
      case VadEvent.maybe:
        speaker.duck(true);
      case VadEvent.cancel:
        speaker.duck(false);
      case VadEvent.start:
        _spec = null;
        _talkedOver = speaker.busy;
        if (_talkedOver) speaker.pause();
        _refresh();
      case null:
    }
    if (!vad.speaking) return;
    final quiet = vad.silenceMs;
    if (quiet == 0) _spec = null; // the person went on talking
    if (quiet >= _speculateMs && _spec == null) _spec = _start(vad.snapshot());
    if (quiet >= pause.unfinishedMs ||
        (quiet >= pause.finishedMs && soundsFinished(_spec?.text)) ||
        vad.speechMs > _maxUtteranceMs) {
      _finishUtterance();
    }
  }

  /// Everything between press and release is sent, however noisy it is. No guessing about pauses.
  void _onHoldFrame(Float32List f) {
    vad.measure(f);
    final h = _hold;
    if (h == null) return;
    if (held) {
      _hold = null;
      return _refresh();
    }
    h.frames.add(f);
    if ((h.tail > 0 && --h.tail == 0) || h.frames.length * kFrameMs > _maxUtteranceMs) _finishHold();
  }

  void press() {
    if (!_ready || ended || held || !ptt) return;
    final h = _hold;
    if (h != null) {
      // The second tap of tap-to-talk.
      if (h.tail == 0) h.tail = _tailFrames;
      h.latched = false;
      return;
    }
    _hold = _Hold(over: speaker.busy);
    if (speaker.busy) speaker.pause();
    note = '';
    _refresh();
  }

  void release() {
    final h = _hold;
    if (h == null || h.tail > 0 || h.latched) return;
    h.clock.elapsedMilliseconds < _tapMs ? h.latched = true : h.tail = _tailFrames;
    _refresh();
  }

  void _finishHold() {
    final h = _hold!;
    _hold = null;
    if (h.frames.length * kFrameMs < 300) {
      if (speaker.paused) speaker.resume();
      return _refresh();
    }
    _submit(_Said(_start(h.frames), over: h.over, playing: false));
  }

  void setPtt(bool on) {
    _finishOpen();
    ptt = on;
    vad.reset();
    if (on && muted) setMuted(false);
    _refresh();
  }

  void _dropUtterance() {
    vad.reset();
    _spec = null;
    speaker.duck(false);
    if (speaker.paused) speaker.resume();
    _refresh();
  }

  _Job _start(List<Float32List> frames) {
    late final _Job job;
    job = _Job(transcribe(wavFromFrames(frames)).then((t) => job.text = t));
    job.result.ignore();
    return job;
  }

  void _finishUtterance() {
    final over = _talkedOver;
    final spec = _spec;
    _spec = null;
    _talkedOver = false;
    final u = vad.finish();
    _submit(_Said(spec ?? _start(u.frames), over: over, playing: u.duringPlayback));
  }

  void _submit(_Said s) {
    _unsent.add(s);
    _transcribing++;
    _refresh();
    // When the person speaks twice quickly, the second waits until the first was handed over.
    _chain = _chain.then((_) async {
      var text = '';
      try {
        text = await s.job.result;
      } on ApiException catch (e) {
        _note('Did not catch that: ${e.message}');
      }
      _transcribing--;
      // Hanging up takes over what is still here.
      if (_unsent.remove(s) && !ended) await _said(text, over: s.over, playing: s.playing);
    });
  }

  String get _heard => _spoken.length > 1500 ? _spoken.substring(_spoken.length - 1500) : _spoken;

  Future<void> _said(String text, {required bool over, required bool playing}) async {
    void carryOn() {
      if (speaker.paused && !vad.speaking) speaker.resume();
      _refresh();
    }

    if (words(text).isEmpty || (playing && isEcho(text, _heard))) return carryOn();
    captionYou = text;
    if (held) {
      note = 'Not sent. Tap an answer on the card first.';
      return carryOn();
    }
    final busy = chat.running || _awaiting;
    speaker.clear();
    _cutter.reset();
    if (over && !busy && isStopPhrase(text)) return _refresh(); // nothing left to stop but the voice
    // The rest of the text that was talked over is not read out; the text of the next step is.
    _drop = busy && _segment.isNotEmpty;
    _sentAfter = chat.lastRowId;
    _awaiting = true;
    _lastEvent = _quietSince = DateTime.now();
    _nudges = 0;
    captionAgent = '';
    note = '';
    _refresh();
    try {
      await chat.sendLive(text, interrupted: over && !busy);
    } on ApiException catch (e) {
      _awaiting = false;
      _drop = false;
      note = 'Not sent: ${e.message}';
    }
    _refresh();
  }

  // ------------------------------------------------------------------------------------------ the agent's side

  void _onEvent(ChatEvent ev) {
    if (ended) return;
    final text = ev.payload['text'] is String ? ev.payload['text'] as String : '';
    _lastEvent = DateTime.now();
    switch (ev.type) {
      case 'message.start':
        _boundary();
        _drop = false;
        tool = null;
        _nudges = 0;
        _quietSince = DateTime.now();
      case 'message.delta':
        _hear(text);
      case 'message.interim':
        if (text.isNotEmpty && _segment.isEmpty && !_drop) _hear(text);
        _boundary();
      case 'tool.start':
        _boundary();
        _drop = false;
        tool = asText(ev.payload['name']).isEmpty ? 'a tool' : asText(ev.payload['name']);
      case 'tool.complete':
        tool = null;
        _drop = false;
      case 'message.complete':
        if (!_drop && text.isNotEmpty) {
          // The part that was not streamed, or all of it when nothing was.
          if (_segment.isEmpty) {
            if (!_wasSpoken(text)) _hear(text);
          } else if (text.startsWith(_segment)) {
            _hear(text.substring(_segment.length));
          }
        }
        _boundary();
        _drop = false;
        tool = null;
        _awaiting = false;
        final status = ev.payload['status'];
        if (status is String && status != 'complete' && status != 'interrupted') {
          final w = asText(ev.payload['warning']);
          note = w.isEmpty ? 'The agent stopped with a problem. See the chat.' : w;
        }
    }
    _refresh();
  }

  void _hear(String delta) {
    if (delta.isEmpty) return;
    _segment += delta;
    _awaiting = false;
    if (_drop) return;
    tool = null;
    _say(_cutter.feed(delta));
    // Nothing follows the last sentence: say it once the stream pauses.
    _settle?.cancel();
    _settle = Timer(const Duration(milliseconds: 350), () {
      if (_cutter.settled) _say(_cutter.flush());
    });
  }

  void _boundary() {
    _settle?.cancel();
    final rest = _cutter.flush();
    if (!_drop) _say(rest);
    _segment = '';
  }

  void _say(List<String> pieces) {
    if (pieces.isEmpty || ended) return;
    for (final t in pieces) {
      _spoken = '$_spoken $t';
      if (_spoken.length > 20000) _spoken = _spoken.substring(_spoken.length - 20000);
      speaker.say(t);
    }
    _quietSince = DateTime.now();
  }

  bool _wasSpoken(String text) {
    final w = words(speakable(text)).take(12).join(' ');
    return w.isEmpty || words(_spoken).join(' ').contains(w);
  }

  void _tick() {
    if (ended) return;
    final now = DateTime.now();
    if (speaker.busy || vad.speaking || _hold != null) _quietSince = now;
    // A reply that came while the connection was down has no events left: read it from the stored messages.
    final silent = now.difference(_lastEvent);
    if (_awaiting && !chat.running && chat.socket.connected.value && silent.inSeconds >= 6) {
      final row = chat.rows.where((r) => r.kind == 'assistant' && r.text.isNotEmpty && r.id > _sentAfter).lastOrNull;
      if (row != null) {
        _awaiting = false;
        if (!_wasSpoken(row.text)) {
          _hear(row.text);
          _boundary();
        }
      } else if (silent.inSeconds >= 30) {
        _awaiting = false;
      }
    }
    if ((chat.running || _awaiting) && !held && now.difference(_quietSince).inSeconds >= (_nudges > 0 ? 60 : 20)) {
      _nudges++;
      _quietSince = now;
      speaker.say('Still working on it.');
    }
    _refresh();
  }

  // ------------------------------------------------------------------------------------------ screen

  CallState _compute() {
    if (!_ready) return CallState.connecting;
    if (!chat.socket.connected.value) return CallState.reconnecting;
    if (held) return CallState.waiting;
    if (vad.speaking || _hold != null) return CallState.hearing;
    if (_transcribing > 0) return CallState.transcribing;
    if (speaker.busy && !speaker.paused) return CallState.speaking;
    if (chat.running || _awaiting) return tool != null ? CallState.working : CallState.thinking;
    return muted ? CallState.muted : CallState.listening;
  }

  void _refresh() {
    if (ended) return;
    final s = _compute();
    if (s != state) {
      const busy = {
        CallState.working,
        CallState.speaking,
        CallState.transcribing,
        CallState.hearing,
        CallState.thinking,
      };
      if (s == CallState.transcribing || (s == CallState.thinking && !busy.contains(state))) busySince = DateTime.now();
      state = s;
      if (s == CallState.waiting) {
        // After the state is set: the speaker calls back here.
        speaker.clear();
        _cutter.reset();
        vad.reset();
        _spec = null;
        speaker.say('I need your answer on the screen. Please tap it.');
      }
    }
    final now = speaker.nowSaying;
    if (now.isNotEmpty) captionAgent = now;
    notifyListeners();
  }

  /// A remark under the captions.
  void say(String text) => _note(text);

  void _note(String text) {
    note = text;
    _refresh();
  }

  /// A tap on the circle: stop talking.
  void interruptSpeech() {
    if (!_ready || !speaker.busy) return;
    speaker.clear();
    _cutter.reset();
    _drop = chat.running && _segment.isNotEmpty;
    _refresh();
  }

  /// Muting ends the turn: what was already said is sent, not lost.
  void setMuted(bool m) {
    muted = m;
    if (m) vad.speaking && !held ? _finishUtterance() : _dropUtterance();
    _refresh();
  }
}
