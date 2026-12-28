// Live talk mode: a hands-free call with the agent of the open chat (README, "Live talk mode").
//
// microphone -> Vad (live_core.js) -> /api/live/transcribe -> ChatView.sendLive() -> the real chat session
// the session's own live events -> SentenceCutter -> /api/live/speak (streamed) -> Speaker
//
// The call never answers a card: while an approval, a question or an owner-input request is open, the microphone is
// ignored and the card is shown to be tapped.
import { el, icon, clear, toast, storage, api, avatarFor } from './util.js';
import { on, live, state } from './app.js';
import { askForNotices, noticesWanted } from './notices.js';
import { autoPlayer } from './voice.js';
import { mountFor as mountOwnerInput } from './owner_input.js';
import { Vad, toWav, PcmStream, SentenceCutter, speakable, words, isEcho, isStopPhrase, soundsFinished, PAUSES } from './live_core.js';

const SPECULATE_MS = 300;       // start transcribing this soon into a pause; thrown away if the person goes on talking
const MAX_UTTERANCE_MS = 90000;
const TAP_MS = 300;             // push to talk: a shorter press keeps listening until the next tap
const TAIL_FRAMES = 10;         // and the last syllable after letting go still counts (0.2 s)
const STILL_WORKING_MS = [20000, 60000]; // first and later "still working" during a silent long turn

export const liveCallSupported = () => !!(window.isSecureContext && navigator.mediaDevices?.getUserMedia && window.AudioWorkletNode);
export const newAudioContext = () => new (window.AudioContext || window.webkitAudioContext)({ latencyHint: 'interactive' });
export const livePrefs = {
  get pause() { const p = storage.get('live.pause', 'normal'); return PAUSES[p] ? p : 'normal'; },
  set pause(v) { storage.set('live.pause', v); },
  get talkOver() { return storage.get('live.talkOver', true) !== false; },
  set talkOver(v) { storage.set('live.talkOver', !!v); },
  /** Push to talk: the microphone only counts while the button is held. */
  get ptt() { return storage.get('live.ptt', false) === true; },
  set ptt(v) { storage.set('live.ptt', !!v); },
  get face() { return storage.get('live.face', true) !== false; },
  set face(v) { storage.set('live.face', !!v); },
};

/** Two eyes and a mouth on the circle. The mouth follows the voice (--mouth), the look follows data-state (app.css). */
export function face() {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 100 100'); svg.setAttribute('class', 'lc-face'); svg.setAttribute('aria-hidden', 'true');
  svg.innerHTML = '<g class="eyes"><ellipse cx="36" cy="43" rx="4.6" ry="6.6"/><ellipse cx="64" cy="43" rx="4.6" ry="6.6"/></g>'
    + '<path class="smile" d="M38 62 Q50 71 62 62"/><ellipse class="mouth" cx="50" cy="64" rx="10.5" ry="9"/>'; // static markup
  return svg;
}

let current = null;
export const liveCallActive = () => !!current;

/** Plays sentences one after the other; each starts playing while it is still being made. */
class Speaker {
  constructor(ctx, profile, onChange) {
    this.ctx = ctx; this.profile = profile; this.onChange = onChange;
    this.gain = ctx.createGain(); this.meter = ctx.createAnalyser(); this.meter.fftSize = 512;
    this.gain.connect(this.meter); this.meter.connect(ctx.destination);
    this.queue = []; this.playing = []; this.at = 0; this.paused = false; this.fetching = null; this.failures = 0;
  }
  get audible() { const t = this.ctx.currentTime; return this.playing.some(p => p.start <= t + 0.02 && p.end + 0.15 > t); }
  get busy() { return !!(this.queue.length || this.fetching || this.playing.some(p => p.end > this.ctx.currentTime)); }
  get nowSaying() { const t = this.ctx.currentTime; return this.playing.find(p => p.start <= t && p.end > t)?.text || ''; }

  say(text) { this.queue.push(text); this.pump(); }

  async pump() {
    if (this.fetching || this.paused || !this.queue.length) return;
    const item = { text: this.queue.shift(), start: Infinity, end: 0, sources: [] };
    const abort = new AbortController();
    this.fetching = { item, abort };
    try {
      const res = await fetch('/api/live/speak', { method: 'POST', credentials: 'same-origin', signal: abort.signal,
        headers: { 'Content-Type': 'application/json', 'X-HAM-Request': '1' }, body: JSON.stringify({ profile: this.profile, text: item.text }) });
      if (!res.ok || !res.body) throw new Error(`speech failed (${res.status})`);
      this.engine = res.headers.get('X-Voice-Engine') || '';
      const pcm = new PcmStream(+res.headers.get('X-Sample-Rate') || 24000, this.ctx.sampleRate);
      const reader = res.body.getReader();
      let hold = []; let held = 0;
      const put = () => {
        if (!held) return;
        const buf = this.ctx.createBuffer(1, held, this.ctx.sampleRate); let o = 0;
        for (const h of hold) { buf.copyToChannel(h, 0, o); o += h.length; }
        hold = []; held = 0;
        const src = this.ctx.createBufferSource(); src.buffer = buf; src.connect(this.gain);
        const t = Math.max(this.at, this.ctx.currentTime + 0.04);
        src.start(t); this.at = t + buf.duration;
        if (item.start === Infinity) { item.start = t; this.playing.push(item); }
        item.end = this.at; item.sources.push(src);
        this.onChange();
      };
      for (;;) {
        const { done, value } = await reader.read();
        if (abort.signal.aborted) return;
        if (value) { const x = pcm.push(value); hold.push(x); held += x.length; }
        if (done || held >= this.ctx.sampleRate * 0.12) put();
        if (done) break;
      }
      this.at += 0.12; // a breath between sentences
      this.failures = 0;
    } catch (e) {
      if (abort.signal.aborted) return;
      this.failures++;
      if (this.failures === 1) toast('Could not speak that part. It is in the chat.', 'err');
    } finally {
      if (this.fetching?.abort === abort) this.fetching = null;
      const t = this.ctx.currentTime; this.playing = this.playing.filter(p => p.end + 0.5 > t || this.fetching?.item === p);
      this.onChange();
    }
    this.pump();
  }

  duck(yes) { this.gain.gain.setTargetAtTime(yes ? 0.15 : 1, this.ctx.currentTime, 0.02); }

  /** Silence now. What was not heard stays queued, so a cough does not lose the reply. */
  pause() {
    if (this.paused) return;
    this.paused = true;
    const t = this.ctx.currentTime, again = this.playing.filter(p => p.end > t).map(p => p.text);
    if (this.fetching) { const f = this.fetching; f.abort.abort(); this.fetching = null; if (f.item.start === Infinity) again.push(f.item.text); }
    for (const p of this.playing) for (const s of p.sources) { try { s.stop(); } catch { /* not started */ } }
    this.playing = []; this.at = 0; this.queue.unshift(...again); this.duck(false);
    this.onChange();
  }
  resume() { this.paused = false; this.pump(); this.onChange(); }
  clear() { this.pause(); this.queue = []; this.paused = false; this.onChange(); }
}

const LABEL = { connecting: 'Connecting…', listening: 'Listening', hearing: 'Hearing you', transcribing: 'Got it…', thinking: 'Thinking', working: 'Working',
  speaking: 'Speaking', waiting: 'Needs your tap', reconnecting: 'Reconnecting…', muted: 'Muted' };

export class LiveCall {
  constructor(view, label) {
    this.view = view; this.label = label; this.started = Date.now(); this.muted = false; this.ended = false; this.state = 'connecting';
    this.cutter = new SentenceCutter(); this.segment = ''; this.spoken = ''; this.drop = false;
    this.awaiting = false; this.transcribing = 0; this.lastEvent = Date.now(); this.quietSince = Date.now(); this.nudges = 0; this.sentAfter = view.maxRowId();
    this.unsubs = []; this.timings = {}; this.unsent = new Set(); this.hold = null; this.ptt = livePrefs.ptt;
  }

  // ---------------------------------------------------------------- start / end
  /** ctx: an AudioContext made inside the tap that asked for the call, when that was not this one. */
  async start(ctx = null) {
    current?.end(); current = this;
    this.build();
    autoPlayer.stop();
    try {
      this.ctx = ctx || newAudioContext(); // created inside the tap, so sound is allowed
      const resumed = this.ctx.resume();
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
      if (this.ended) { this.stream.getTracks().forEach(t => t.stop()); return; }
      await resumed;
      await this.ctx.audioWorklet.addModule('/assets/js/live_worklet.js');
      if (this.ended) return;
    } catch (e) {
      if (this.ended) return;
      this.end(e?.name === 'NotAllowedError' ? 'Microphone access was blocked. Allow it in the browser’s site settings, then try again.'
        : e?.name === 'NotFoundError' ? 'No microphone found.' : `Could not start the call (${e?.message || e}).`);
      return;
    }
    this.speaker = new Speaker(this.ctx, this.view.profile, () => this.refresh());
    this.vad = new Vad(this.ctx.sampleRate);
    this.src = this.ctx.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.ctx, 'mic-frames', { numberOfInputs: 1, numberOfOutputs: 1 });
    this.node.port.onmessage = (e) => this.onFrame(e.data);
    const mute = this.ctx.createGain(); mute.gain.value = 0; // some browsers only run nodes that lead to the output
    this.src.connect(this.node); this.node.connect(mute); mute.connect(this.ctx.destination);
    this.stream.getAudioTracks()[0].addEventListener('ended', () => this.end('The microphone was disconnected.'));
    api('/api/live/warm', { body: { profile: this.view.profile } }).catch(() => {});
    if (state.boot?.voice && !state.boot.voice.ready) this.note('No voice is set up, so replies are only shown. Add one in Settings.');
    this.unsubs.push(on('ws:event', (m) => { if (this.view.mine(m)) this.onEvent(m.event || {}); }));
    this.unsubs.push(on('ws:watch', (m) => { if (this.view.mine(m)) this.refresh(); }));
    this.unsubs.push(on('live', () => this.refresh()));
    this.timer = setInterval(() => this.tick(), 400);
    this.keepAwake(); this.onVisible = () => { if (!document.hidden) { this.keepAwake(); this.ctx.resume(); } };
    document.addEventListener('visibilitychange', this.onVisible);
    this.onLeave = () => this.hangUp(true); window.addEventListener('pagehide', this.onLeave);
    this.ready = true; this.refresh();
  }

  async keepAwake() { try { this.wake = await navigator.wakeLock?.request('screen'); if (this.ended) this.wake?.release(); } catch { /* not allowed: the screen may sleep */ } }

  end(message) {
    if (this.ended) return;
    if (this.ready) this.hangUp();
    this.ended = true; if (current === this) current = null;
    clearInterval(this.timer); clearTimeout(this.settle);
    this.unsubs.forEach(u => u()); this.unOwner?.();
    document.removeEventListener('visibilitychange', this.onVisible); document.removeEventListener('keydown', this.onKey, true); document.removeEventListener('keyup', this.onKeyUp, true);
    window.removeEventListener('pagehide', this.onLeave);
    this.speaker?.clear();
    this.stream?.getTracks().forEach(t => t.stop());
    this.ctx?.close().catch(() => {});
    this.wake?.release().catch(() => {});
    this.root.remove();
    this.prevFocus?.focus?.();
    if (message) toast(message, 'err');
  }

  /** The agent finishes its work after the call, and the server tells when it is done. What was said just before hanging
   *  up is still sent. closing: the page is going away, so only a request that needs no answer is possible. */
  async hangUp(closing = false) {
    if (this.vad?.speaking && !this.held) this.finishUtterance(); else if (this.hold && !this.held) this.finishHold();
    const waiting = [...this.unsent]; this.unsent.clear();
    const { profile, sid } = this.view, body = { profile, session_id: sid };
    if (closing) { fetch('/api/live/hangup', { method: 'POST', keepalive: true, credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-HAM-Request': '1' }, body: JSON.stringify(body) }).catch(() => {}); return; }
    const said = [];
    for (const u of waiting) {
      const text = await u.job.done.catch(() => '');
      if (words(text).length && !(u.playing && isEcho(text, this.spoken.slice(-1500)))) { said.push(text); body.interrupted ||= u.over; }
    }
    if (said.length) body.text = said.join(' ');
    try {
      const r = await api('/api/live/hangup', { body });
      if (r.waiting && noticesWanted()) toast(`${this.label} keeps working. You will be told when it is done.`);
    } catch (e) { if (said.length) toast(`Your last words were not sent: ${e.message}`, 'err'); }
  }

  // ---------------------------------------------------------------- your side
  /** Something on the screen needs a tap: speech is ignored until it is dealt with. */
  get held() { return !!(this.view.watch?.prompts?.length || this.ownerHost?.childElementCount); }

  onFrame(f) {
    if (this.ended) return;
    if (this.ptt) { this.onHoldFrame(f); return; }
    if (this.muted || this.held) { if (this.vad.speaking || this.vad.maybe) this.dropUtterance(); return; }
    const playing = this.speaker.audible;
    if (playing && !livePrefs.talkOver) { this.vad.reset(); return; }
    const ev = this.vad.push(f, playing);
    if (ev === 'maybe') this.speaker.duck(true);
    else if (ev === 'cancel') this.speaker.duck(false);
    else if (ev === 'start') { this.spec = null; this.talkedOver = this.speaker.busy; if (this.talkedOver) this.speaker.pause(); this.refresh(); }
    if (!this.vad.speaking) return;
    const quiet = this.vad.silenceMs, [short, long] = PAUSES[livePrefs.pause];
    if (!quiet) this.spec = null; // still talking
    if (quiet >= SPECULATE_MS && !this.spec) this.spec = this.transcribe(this.vad.snapshot());
    if (quiet >= long || (quiet >= short && this.spec?.text !== undefined && soundsFinished(this.spec.text)) || this.vad.speechMs > MAX_UTTERANCE_MS) this.finishUtterance();
  }

  // Push to talk: everything between press and release is sent, however noisy it is. No guessing about pauses.
  onHoldFrame(f) {
    this.vad.level = this.vad.rms(f);
    const h = this.hold; if (!h) return;
    if (this.held) { this.hold = null; this.refresh(); return; }
    h.frames.push(f);
    if ((h.tail && !--h.tail) || h.frames.length * 20 > MAX_UTTERANCE_MS) this.finishHold();
  }
  press() {
    if (!this.ready || this.ended || this.held) return;
    if (this.hold) { this.hold.tail ||= TAIL_FRAMES; this.hold.latched = false; return; } // the second tap of tap-to-talk
    this.hold = { frames: [], over: this.speaker.busy, at: performance.now(), tail: 0, latched: false };
    if (this.hold.over) this.speaker.pause();
    this.note(''); this.refresh();
  }
  release() {
    const h = this.hold; if (!h || h.tail || h.latched) return;
    if (performance.now() - h.at < TAP_MS) h.latched = true; else h.tail = TAIL_FRAMES;
    this.refresh();
  }
  finishHold() {
    const h = this.hold; this.hold = null;
    if (h.frames.length * 20 < 300) { if (this.speaker.paused) this.speaker.resume(); this.refresh(); return; }
    this.submit({ frames: h.frames, over: h.over, playing: false, quietMs: 0 });
  }
  setPtt(yes) {
    if (this.vad?.speaking && !this.held) this.finishUtterance(); else if (this.hold && !this.held) this.finishHold();
    this.ptt = livePrefs.ptt = yes;
    if (yes && this.muted) this.setMuted(false);
    this.paintButtons(); this.refresh();
  }

  dropUtterance() { this.vad.reset(); this.spec = null; this.speaker.duck(false); if (this.speaker.paused) this.speaker.resume(); this.refresh(); }

  transcribe(frames) {
    const job = { at: performance.now() };
    job.done = (async () => {
      const res = await fetch(`/api/live/transcribe?profile=${encodeURIComponent(this.view.profile)}`, { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'audio/wav', 'X-HAM-Request': '1' }, body: toWav(frames, this.ctx.sampleRate) });
      const out = await res.json().catch(() => null);
      if (!res.ok || !out?.ok) throw new Error(out?.error || `speech to text failed (${res.status})`);
      job.text = out.transcript || '';
      return job.text;
    })();
    job.done.catch(() => {});
    return job;
  }

  async finishUtterance() {
    const quietMs = this.vad.silenceMs, spec = this.spec, over = this.talkedOver; this.spec = null; this.talkedOver = false;
    const u = this.vad.finish();
    return this.submit({ frames: u.frames, spec, over, playing: u.duringPlayback, quietMs });
  }

  async submit({ frames, spec = null, over, playing, quietMs }) {
    const heardAt = performance.now() - quietMs, job = spec || this.transcribe(frames);
    const mine = { job, over, playing }; this.unsent.add(mine);
    this.transcribing++; this.refresh();
    let text = '';
    try { text = await job.done; } catch (e) { if (!this.ended) toast(`Did not catch that: ${e.message}`, 'err'); }
    this.transcribing--;
    if (this.ended) return;
    // Order matters when someone speaks twice quickly: the second waits for the first to be handed over.
    this.chain = (this.chain || Promise.resolve()).then(() => { if (this.unsent.delete(mine)) return this.said(text, { over, playing, heardAt }); }).catch(() => {});
  }

  async said(text, { over, playing, heardAt }) {
    if (this.ended) return;
    const carryOn = () => { if (this.speaker.paused && !this.vad.speaking) this.speaker.resume(); this.refresh(); };
    if (!words(text).length || (playing && isEcho(text, this.spoken.slice(-1500)))) { carryOn(); return; }
    this.captionYou.textContent = text;
    if (this.held) { this.note('Not sent. Tap an answer on the card first.'); carryOn(); return; }
    const running = !!(this.view.watch?.running || this.awaiting);
    this.speaker.clear(); this.cutter.reset();
    if (over && !running && isStopPhrase(text)) { this.refresh(); return; } // nothing left to stop but the voice
    this.drop = running && !!this.segment; // the rest of the text that was talked over is not read out; the next step's text is
    this.sentAfter = this.view.maxRowId(); this.awaiting = true; this.lastEvent = this.quietSince = Date.now(); this.nudges = 0;
    this.timings = { heardAt, sentAt: performance.now() };
    this.captionAgent.textContent = ''; this.note(''); this.refresh();
    try { await this.view.sendLive(text, { interrupted: over && !running }); }
    catch (e) { this.awaiting = false; this.drop = false; this.note(`Not sent: ${e.message}`); }
    this.refresh();
  }

  // ---------------------------------------------------------------- the agent's side
  onEvent(ev) {
    const p = ev.payload || {};
    this.lastEvent = Date.now();
    switch (ev.type) {
      case 'message.start': this.boundary(); this.drop = false; this.tool = null; this.nudges = 0; this.quietSince = Date.now(); break;
      case 'message.delta': if (p.text) this.hear(p.text); break;
      case 'message.interim': if (p.text && !this.segment && !this.drop) this.hear(p.text); this.boundary(); break;
      case 'tool.start': this.boundary(); this.drop = false; this.tool = p.name || 'a tool'; break;
      case 'tool.complete': this.tool = null; this.drop = false; break;
      case 'message.complete': {
        const full = p.text || '';
        if (!this.drop && full) { // the part that was not streamed (or all of it, when nothing was)
          if (!this.segment) { if (!this.wasSpoken(full)) this.hear(full); }
          else if (full.startsWith(this.segment)) this.hear(full.slice(this.segment.length));
        }
        this.boundary(); this.drop = false; this.tool = null; this.awaiting = false;
        if (p.status && !['complete', 'interrupted'].includes(p.status)) this.note(p.warning || 'The agent stopped with a problem. See the chat.');
        break;
      }
    }
    this.refresh();
  }

  hear(delta) {
    this.segment += delta; this.awaiting = false;
    if (this.drop || !delta) return;
    this.tool = null;
    this.say(this.cutter.feed(delta));
    clearTimeout(this.settle); // the last sentence has nothing after it: say it once the stream pauses
    this.settle = setTimeout(() => { if (this.cutter.settled) this.say(this.cutter.flush()); }, 350);
  }
  boundary() { clearTimeout(this.settle); const rest = this.cutter.flush(); if (!this.drop) this.say(rest); this.segment = ''; }
  say(pieces) { for (const t of pieces) { this.spoken = `${this.spoken} ${t}`.slice(-20000); this.speaker.say(t); } if (pieces.length) this.quietSince = Date.now(); }
  wasSpoken(text) { const w = words(speakable(text)).slice(0, 12).join(' '); return !w || words(this.spoken).join(' ').includes(w); }

  tick() {
    if (this.ended) return;
    const running = !!this.view.watch?.running, now = Date.now();
    if (this.speaker.busy || this.vad.speaking || this.hold) this.quietSince = now;
    // A reply that arrived while the connection was down has no events left: read it from the stored messages.
    if (this.awaiting && !running && live.connected && now - this.lastEvent > 6000) {
      const row = this.view.rows.filter(r => r.kind === 'assistant' && r.text && r.id > this.sentAfter).at(-1);
      if (row && !this.wasSpoken(row.text)) { this.awaiting = false; this.hear(row.text); this.boundary(); }
      else if (row || now - this.lastEvent > 30000) this.awaiting = false;
    }
    if ((running || this.awaiting) && !this.held && now - this.quietSince > STILL_WORKING_MS[this.nudges ? 1 : 0]) { this.nudges++; this.quietSince = now; this.speaker.say('Still working on it.'); }
    this.refresh();
  }

  // ---------------------------------------------------------------- screen
  computeState() {
    if (!this.ready) return 'connecting';
    if (!live.connected) return 'reconnecting';
    if (this.held) return 'waiting';
    if (this.vad.speaking || this.hold) return 'hearing';
    if (this.transcribing) return 'transcribing';
    if (this.speaker.busy && !this.speaker.paused) return 'speaking';
    if (this.view.watch?.running || this.awaiting) return this.tool ? 'working' : 'thinking';
    return this.muted ? 'muted' : 'listening';
  }

  refresh() {
    if (this.ended) return;
    const s = this.computeState();
    if (s !== this.state) {
      if (s === 'thinking' && !['working', 'speaking', 'transcribing', 'hearing'].includes(this.state)) this.busySince = Date.now();
      if (s === 'transcribing') this.busySince = Date.now();
      this.state = s; this.root.dataset.state = s;
      if (s === 'waiting') this.askForTap(); // after the state is set: it stops the speaker, which calls refresh() again
    }
    const label = this.ptt && s === 'listening' ? 'Ready' : LABEL[s];
    if (this.stateEl.textContent !== label) this.stateEl.textContent = label;
    if (s === 'speaking') { const t = this.speaker.nowSaying; if (t && t !== this.captionAgent.textContent) { this.captionAgent.textContent = t;
      if (this.timings.sentAt && !this.timings.firstSoundAt) this.timings.firstSoundAt = performance.now(); } }
    const secs = Math.floor((Date.now() - (this.busySince || Date.now())) / 1000);
    const clock = (n) => `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`;
    const detail = s === 'working' ? `Using ${this.tool.replace(/^mcp_+/, '').replace(/_+/g, ' ')} · ${clock(secs)}` : s === 'thinking' ? (secs > 3 ? clock(secs) : '')
      : s === 'speaking' ? (this.ptt ? 'Hold to talk, or tap the circle to stop it' : livePrefs.talkOver ? 'Talk or tap the circle to interrupt' : 'Tap the circle to interrupt') : s === 'waiting' ? 'Voice cannot answer this. Tap below.' : s === 'listening' ? (this.ptt ? 'Hold the button while you talk' : 'Just talk') : s === 'hearing' && this.ptt ? (this.hold?.latched ? 'Tap again to send' : 'Let go to send') : s === 'muted' ? 'It cannot hear you' : '';
    if (this.detailEl.textContent !== detail) this.detailEl.textContent = detail;
    const time = clock(Math.floor((Date.now() - this.started) / 1000)); if (this.timeEl.textContent !== time) this.timeEl.textContent = time;
    const prompts = this.view.watch?.prompts || [], sig = JSON.stringify(prompts);
    if (sig !== this.promptSig) { this.promptSig = sig; clear(this.cards).append(...prompts.map(p => this.view.promptCard(p))); }
  }

  askForTap() {
    this.speaker.clear(); this.cutter.reset(); this.vad.reset(); this.spec = null;
    this.speaker.say('I need your answer on the screen. Please tap it.');
  }
  note(t) { this.noteEl.textContent = t || ''; }

  interruptSpeech() { if (!this.ready || !this.speaker.busy) return; this.speaker.clear(); this.cutter.reset(); this.drop = !!(this.view.watch?.running && this.segment); this.refresh(); }

  setMuted(m) {
    this.muted = m;
    this.stream?.getAudioTracks().forEach(t => { t.enabled = !m; });
    // Muting ends the turn: what was already said is sent, not lost.
    if (m && this.vad) { if (this.vad.speaking && !this.held) this.finishUtterance(); else this.dropUtterance(); }
    this.muteBtn.classList.toggle('on', m); this.muteBtn.setAttribute('aria-pressed', String(m));
    clear(this.muteBtn).append(icon(m ? 'micOff' : 'mic'), el('span', { text: m ? 'Unmute' : 'Mute' }));
    this.root.classList.toggle('is-muted', m); this.refresh();
  }

  paintButtons() {
    this.muteBtn.hidden = this.ptt; this.holdBtn.hidden = !this.ptt;
    clear(this.modeBtn).append(icon(this.ptt ? 'mic' : 'volume'), this.ptt ? 'Push to talk' : 'Hands-free');
    this.modeBtn.setAttribute('aria-pressed', String(this.ptt));
    (this.ptt ? this.holdBtn : this.endBtn).focus({ preventScroll: true });
  }

  animate() {
    if (this.ended) return;
    let v = 0;
    if (this.state === 'speaking') { const d = this.wave ||= new Uint8Array(512); this.speaker.meter.getByteTimeDomainData(d); for (const x of d) v = Math.max(v, Math.abs(x - 128) / 90); }
    else if (this.vad && !this.muted && (!this.ptt || this.hold)) v = this.vad.level * 9;
    this.lv = Math.max(Math.min(1, v), (this.lv || 0) * 0.86);
    this.orb.style.setProperty('--lv', this.lv.toFixed(3));
    const open = this.state === 'speaking' ? Math.min(1, v * 1.25) : 0; this.mouth = (this.mouth || 0) + (open - (this.mouth || 0)) * 0.45; // quick, so it looks like talking
    this.orb.style.setProperty('--mouth', this.mouth.toFixed(3));
    requestAnimationFrame(() => this.animate());
  }

  build() {
    this.prevFocus = document.activeElement;
    this.timeEl = el('span', { class: 'lc-time', text: '0:00' });
    this.stateEl = el('div', { class: 'lc-state', role: 'status', 'aria-live': 'polite', text: LABEL.connecting });
    this.detailEl = el('div', { class: 'lc-detail' });
    this.orb = el('button', { class: 'lc-orb', type: 'button', 'aria-label': 'Interrupt' }, el('i'), el('b'), livePrefs.face ? face() : null);
    this.orb.addEventListener('click', () => this.interruptSpeech());
    this.captionYou = el('div', { class: 'lc-you' }); this.captionAgent = el('div', { class: 'lc-agent' }); this.noteEl = el('div', { class: 'lc-note', role: 'alert' });
    this.cards = el('div'); this.ownerHost = el('div');
    this.muteBtn = el('button', { class: 'lc-btn', type: 'button', 'aria-pressed': 'false' }, icon('mic'), el('span', { text: 'Mute' }));
    this.muteBtn.addEventListener('click', () => this.setMuted(!this.muted));
    this.endBtn = el('button', { class: 'lc-btn lc-end', type: 'button' }, icon('phoneOff'), el('span', { text: 'End' }));
    this.endBtn.addEventListener('click', () => { if (this.ready && (this.view.watch?.running || this.awaiting || this.unsent.size || this.vad?.speaking) && noticesWanted()) askForNotices(); this.end(); });
    this.holdBtn = el('button', { class: 'lc-btn lc-hold', type: 'button', 'aria-label': 'Hold to talk, or tap to start and tap again to send' }, icon('mic'), el('span', { text: 'Hold to talk' }));
    this.holdBtn.addEventListener('pointerdown', (e) => { if (e.button) return; e.preventDefault(); this.holdBtn.setPointerCapture(e.pointerId); this.press(); });
    for (const t of ['pointerup', 'pointercancel']) this.holdBtn.addEventListener(t, () => this.release());
    this.holdBtn.addEventListener('contextmenu', (e) => e.preventDefault()); // a long press on a phone
    this.modeBtn = el('button', { class: 'lc-mode', type: 'button', title: 'Push to talk is for noisy places' });
    this.modeBtn.addEventListener('click', () => this.setPtt(!this.ptt));
    this.root = el('div', { class: 'live-call', role: 'dialog', 'aria-modal': 'true', 'aria-label': `Live call with ${this.label}` },
      el('div', { class: 'lc-head' }, avatarFor(this.view.profile, this.label, 'sm'), el('strong', { text: this.label }), this.timeEl, this.modeBtn),
      el('div', { class: 'lc-mid' }, this.orb, this.stateEl, this.detailEl, el('div', { class: 'lc-cards' }, this.ownerHost, this.cards), el('div', { class: 'lc-captions' }, this.captionYou, this.captionAgent, this.noteEl)),
      el('div', { class: 'lc-foot' }, this.muteBtn, this.holdBtn, this.endBtn));
    this.root.dataset.state = 'connecting';
    this.unOwner = mountOwnerInput(this.ownerHost, this.view.profile);
    document.body.append(this.root);
    this.onKey = (e) => { // shortcuts of the page underneath must not fire during a call
      if (document.getElementById('overlay-root')?.childElementCount || !this.root.contains(e.target) && e.target !== document.body) return;
      if (/^(INPUT|TEXTAREA)$/.test(e.target.tagName)) return;
      if (this.ptt && e.key === ' ') { e.preventDefault(); e.stopPropagation(); if (!e.repeat) this.press(); return; }
      if (e.key === 'm' && !this.ptt && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); this.setMuted(!this.muted); }
      if (e.key !== 'Tab' && e.key !== 'Enter' && e.key !== ' ') e.stopPropagation();
    };
    this.onKeyUp = (e) => { if (this.ptt && e.key === ' ') { e.preventDefault(); e.stopPropagation(); this.release(); } };
    document.addEventListener('keydown', this.onKey, true); document.addEventListener('keyup', this.onKeyUp, true);
    this.paintButtons();
    requestAnimationFrame(() => this.animate());
  }
}

// Read-only introspection for UI tests and for reading the measured delays in the browser console.
Object.defineProperty(window, '__hamLive', { value: { state: () => current && ({ state: current.state, muted: current.muted, ptt: current.ptt, mouth: current.mouth, saying: current.speaker?.nowSaying || '', queued: current.speaker?.queue.length || 0, busy: !!current.speaker?.busy, engine: current.speaker?.engine || '', timings: { ...current.timings }, ctx: current.ctx?.state, floor: current.vad?.floor, level: current.vad?.level }) } });
