// Voice notes: MediaRecorder capture (hold-to-talk + tap-to-record, live waveform, cancel) and players.
import { el, icon, clear } from './util.js';

export const VOICE_MARKER = '[Voice note sent from the web app]';
export const VOICE_MARKER_RE = /\[Voice note sent from the (?:\w+ )?web app\]/; // also as earlier versions wrote it
const SPEEDS = [1, 1.25, 1.5, 2];

export function voiceSupported() {
  return !!(window.isSecureContext && navigator.mediaDevices?.getUserMedia && window.MediaRecorder);
}

export function voiceUnsupportedReason() {
  if (!window.isSecureContext) return 'Voice notes need HTTPS (use the https:// address) or localhost';
  if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) return 'This browser can’t record audio';
  return '';
}

function pickMime() {
  for (const m of ['audio/ogg;codecs=opus', 'audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']) {
    if (MediaRecorder.isTypeSupported?.(m)) return m;
  }
  return '';
}

/** A recorder bound to a mic button. onSend(blob, mime, seconds) receives the finished clip. */
export class VoiceRecorder {
  constructor({ button, host, onSend, onState }) {
    this.button = button; this.host = host; this.onSend = onSend; this.onState = onState || (() => {});
    this.active = false; this.mode = null;
    button.addEventListener('pointerdown', (e) => this.down(e));
    button.addEventListener('pointerup', (e) => this.up(e));
    button.addEventListener('pointercancel', () => this.active && this.mode === 'hold' && this.cancel());
    button.addEventListener('contextmenu', (e) => e.preventDefault());
    button.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); this.active ? this.finish() : this.start('tap'); } });
  }

  async down(e) {
    if (e.button !== 0 || this.button.disabled) return;
    e.preventDefault();
    if (this.active) { if (this.mode === 'tap') this.finish(); return; }
    this.pressedAt = performance.now();
    this.pressing = true;
    try { this.button.setPointerCapture?.(e.pointerId); } catch { /* ignore */ }
    await this.start('hold');
  }

  up() {
    if (!this.pressing) return;
    this.pressing = false;
    if (!this.active) return;
    const held = performance.now() - this.pressedAt;
    if (held < 350) { this.mode = 'tap'; this.renderBar(); return; } // a tap: keep recording until tapped again
    this.finish();
  }

  async start(mode) {
    if (this.active || this.starting) return;
    this.starting = true;
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (err) {
      this.starting = false;
      this.onState('error', err?.name === 'NotAllowedError' ? 'Microphone access was blocked. Allow it in the browser’s site settings.' : `Can’t use the microphone (${err?.name || err})`);
      return;
    }
    this.starting = false;
    this.mime = pickMime();
    this.chunks = [];
    this.rec = new MediaRecorder(this.stream, this.mime ? { mimeType: this.mime, audioBitsPerSecond: 48000 } : undefined);
    this.rec.ondataavailable = (ev) => { if (ev.data?.size) this.chunks.push(ev.data); };
    this.rec.start(250);
    this.startedAt = performance.now();
    this.active = true; this.mode = mode; this.cancelled = false;
    if (!this.pressing && mode === 'hold') this.mode = 'tap';
    this.button.classList.add('rec');
    this.setupMeter();
    this.renderBar();
    this.onState('recording');
    this.tick = setInterval(() => this.updateTime(), 200);
  }

  setupMeter() {
    try {
      this.ctx = new (window.AudioContext || window.webkitAudioContext)();
      const src = this.ctx.createMediaStreamSource(this.stream);
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 1024;
      src.connect(this.analyser);
      this.wave = new Uint8Array(this.analyser.fftSize);
      this.levels = [];
    } catch { this.analyser = null; }
  }

  renderBar() {
    clear(this.host);
    this.canvas = el('canvas', { 'aria-hidden': 'true' });
    this.timeEl = el('span', { class: 'rec-time', text: '0:00' });
    const cancel = el('button', { class: 'icon-btn', type: 'button', title: 'Cancel recording', 'aria-label': 'Cancel recording' }, icon('trash'));
    cancel.addEventListener('click', () => this.cancel());
    const parts = [el('span', { class: 'rec-dot' }), this.timeEl, this.canvas, cancel];
    if (this.mode === 'tap') {
      const send = el('button', { class: 'send-btn', type: 'button', title: 'Send voice note', 'aria-label': 'Send voice note' }, icon('send'));
      send.addEventListener('click', () => this.finish());
      parts.push(send);
    } else parts.push(el('span', { class: 'faint', style: { fontSize: '11.5px' }, text: 'Release to send' }));
    this.host.append(el('div', { class: 'recorder' }, ...parts));
    this.host.style.display = '';
    this.draw();
  }

  draw() {
    if (!this.active || !this.canvas) return;
    const c = this.canvas, dpr = window.devicePixelRatio || 1;
    const w = c.clientWidth * dpr, h = c.clientHeight * dpr;
    if (c.width !== w) c.width = w;
    if (c.height !== h) c.height = h;
    const g = c.getContext('2d');
    g.clearRect(0, 0, w, h);
    if (this.analyser) {
      this.analyser.getByteTimeDomainData(this.wave);
      let peak = 0;
      for (const v of this.wave) peak = Math.max(peak, Math.abs(v - 128));
      this.levels.push(peak / 128);
      const bar = 3 * dpr, gap = 2 * dpr, n = Math.floor(w / (bar + gap));
      if (this.levels.length > n) this.levels = this.levels.slice(-n);
      g.fillStyle = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#d97757';
      this.levels.forEach((lv, i) => {
        const bh = Math.max(2 * dpr, Math.min(h, lv * h * 1.8));
        g.fillRect(w - (this.levels.length - i) * (bar + gap), (h - bh) / 2, bar, bh);
      });
    }
    this.raf = requestAnimationFrame(() => this.draw());
  }

  updateTime() {
    const s = Math.floor((performance.now() - this.startedAt) / 1000);
    if (this.timeEl) this.timeEl.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    if (s >= 300) this.finish(); // 5-minute cap
  }

  stopAll() {
    clearInterval(this.tick); cancelAnimationFrame(this.raf);
    this.stream?.getTracks().forEach(t => t.stop());
    try { this.ctx?.close(); } catch { /* ignore */ }
    this.active = false;
    this.button.classList.remove('rec');
    clear(this.host); this.host.style.display = 'none';
  }

  cancel() {
    if (!this.active) return;
    this.cancelled = true;
    try { this.rec.stop(); } catch { /* ignore */ }
    this.stopAll();
    this.onState('cancelled');
  }

  finish() {
    if (!this.active) return;
    const seconds = (performance.now() - this.startedAt) / 1000;
    const rec = this.rec;
    rec.onstop = () => {
      const blob = new Blob(this.chunks, { type: (rec.mimeType || this.mime || 'audio/webm') });
      if (this.cancelled) return;
      if (seconds < 0.6 || blob.size < 800) { this.onState('error', 'That recording was too short'); return; }
      this.onSend(blob, blob.type.split(';')[0], seconds);
    };
    try { rec.requestData?.(); rec.stop(); } catch { /* ignore */ }
    this.stopAll();
    this.onState('stopped');
  }
}

/** Audio player with label, playback speed and optional transcript. */
export function voiceNote({ src, label, transcript, onMissing, duration }) {
  const audio = el('audio', { controls: true, preload: 'metadata', src });
  const saved = parseFloat(localStorage.getItem('ham.voiceSpeed') || '1') || 1;
  audio.playbackRate = saved;
  const speed = el('button', { class: 'speed-btn', type: 'button', title: 'Playback speed', text: `${saved}×` });
  speed.addEventListener('click', () => {
    const next = SPEEDS[(SPEEDS.indexOf(audio.playbackRate) + 1) % SPEEDS.length] || 1;
    audio.playbackRate = next; speed.textContent = `${next}×`;
    localStorage.setItem('ham.voiceSpeed', String(next));
  });
  audio.addEventListener('ratechange', () => { speed.textContent = `${audio.playbackRate}×`; });
  const box = el('div', { class: 'voice-note' },
    el('div', { class: 'vn-label' }, icon('mic'), label || 'Voice note',
      duration ? el('span', { class: 'faint', style: { textTransform: 'none', letterSpacing: 0 }, text: `· ${Math.floor(duration / 60)}:${String(Math.round(duration % 60)).padStart(2, '0')}` }) : null),
    el('div', { class: 'vn-bar' }, audio, speed));
  audio.addEventListener('error', () => {
    box.querySelector('.vn-bar')?.replaceWith(el('div', { class: 'faint', style: { fontSize: '12px' }, text: onMissing || 'Audio file is no longer available' }));
  });
  if (transcript) box.append(el('div', { class: 'vn-transcript', text: transcript }));
  return box;
}

/** Strip Hermes' note format: '"<transcript>"' -> transcript. */
export function unquoteTranscript(text) {
  const t = String(text || '').replace(VOICE_MARKER_RE, '').trim();
  const m = t.match(/^"([\s\S]*)"$/);
  return (m ? m[1] : t).trim();
}

// ------------------------------------------------------------------------------------------------
// Auto-play of live voice replies (one at a time, queued), with a floating pause/stop control.
// Browsers block audio until the first user gesture: we "unlock" on the first tap/click/keypress
// (and whenever a message is sent). If playback is still refused, a "Tap to play" hint is shown.

const AUTOPLAY_KEY = 'ham.voiceAutoplay';

export function autoplayEnabled() {
  try { return localStorage.getItem(AUTOPLAY_KEY) !== 'false'; } catch { return true; }
}
export function setAutoplayEnabled(on) {
  try { localStorage.setItem(AUTOPLAY_KEY, on ? 'true' : 'false'); } catch { /* ignore */ }
  if (!on) autoPlayer.stop();
}

function silentWavUrl() {
  // 0.05 s of silence, built in memory (blob: URLs are allowed by the CSP; data: URIs are not).
  const rate = 8000, n = 400, buf = new ArrayBuffer(44 + n * 2), v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); w(8, 'WAVE'); w(12, 'fmt '); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, n * 2, true);
  return URL.createObjectURL(new Blob([buf], { type: 'audio/wav' }));
}

class AutoPlayer {
  constructor() {
    this.audio = new Audio();
    this.audio.preload = 'auto';
    this.queue = [];
    this.current = null;
    this.unlocked = false;
    this.ui = null;
    this.audio.addEventListener('ended', () => this.next());
    this.audio.addEventListener('error', () => this.next());
    this.audio.addEventListener('play', () => this.render());
    this.audio.addEventListener('pause', () => this.render());
    const unlock = () => this.unlock();
    for (const ev of ['pointerdown', 'keydown', 'touchend']) document.addEventListener(ev, unlock, { capture: true, passive: true });
  }

  /** Call from any user gesture (first tap, sending a message). Primes the shared <audio> element. */
  unlock() {
    if (this.unlocked || this.current) return;
    try {
      const url = silentWavUrl();
      this.audio.src = url;
      const p = this.audio.play();
      if (p && p.then) p.then(() => { this.unlocked = true; this.audio.pause(); URL.revokeObjectURL(url); this.hideHint(); if (this.queue.length) this.next(); }).catch(() => {});
    } catch { /* ignore */ }
  }

  enqueue(item) {
    if (!autoplayEnabled()) return;
    if (this.queue.some(q => q.src === item.src) || this.current?.src === item.src) return;
    this.queue.push(item);
    if (!this.current) this.next();
    else this.render();
  }

  next() {
    this.current = this.queue.shift() || null;
    if (!this.current) { this.audio.removeAttribute('src'); this.render(); return; }
    this.audio.src = this.current.src;
    this.audio.playbackRate = parseFloat(localStorage.getItem('ham.voiceSpeed') || '1') || 1;
    const p = this.audio.play();
    if (p && p.catch) {
      p.catch((err) => {
        if (err && err.name === 'NotAllowedError') {
          // Blocked until a gesture: keep it at the head of the queue and ask for a tap.
          this.queue.unshift(this.current); this.current = null; this.showHint();
        } else this.next();
      });
    }
    this.render();
  }

  pauseToggle() { if (!this.current) return; this.audio.paused ? this.audio.play().catch(() => {}) : this.audio.pause(); }
  stop() { this.queue = []; this.current = null; try { this.audio.pause(); } catch { /* ignore */ } this.audio.removeAttribute('src'); this.hideHint(); this.render(); }
  /** Drop queued items for a conversation that is no longer on screen. */
  dropFor(key) { this.queue = this.queue.filter(q => q.key !== key); if (!this.current && !this.queue.length) this.hideHint(); this.render(); }

  showHint() {
    this.hint?.remove();
    this.hint = el('button', { class: 'voice-hint', type: 'button' }, icon('mic'), 'Tap to play voice reply');
    this.hint.addEventListener('click', () => { this.hideHint(); this.unlocked = true; this.next(); });
    document.body.append(this.hint);
  }
  hideHint() { this.hint?.remove(); this.hint = null; }

  render() {
    if (!this.current) { this.ui?.remove(); this.ui = null; return; }
    if (!this.ui) { this.ui = el('div', { class: 'now-playing', role: 'status', 'aria-live': 'polite' }); document.body.append(this.ui); }
    const pause = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': this.audio.paused ? 'Play' : 'Pause', title: this.audio.paused ? 'Play' : 'Pause' }, icon(this.audio.paused ? 'play' : 'pause'));
    pause.addEventListener('click', () => this.pauseToggle());
    const stop = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': 'Stop voice playback', title: 'Stop' }, icon('stop'));
    stop.addEventListener('click', () => this.stop());
    clear(this.ui).append(el('span', { class: `eq ${this.audio.paused ? 'paused' : ''}` }, el('i'), el('i'), el('i')),
      el('span', { class: 'np-label', text: this.current.label || 'Voice reply' }),
      this.queue.length ? el('span', { class: 'faint', text: `+${this.queue.length}` }) : null, pause, stop);
  }
}

export const autoPlayer = new AutoPlayer();
// Read-only introspection for UI tests (no controls are exposed beyond what the page already has).
Object.defineProperty(window, '__hamVoice', { value: { state: () => ({ unlocked: autoPlayer.unlocked, playing: !!autoPlayer.current && !autoPlayer.audio.paused, current: autoPlayer.current?.src || null, queued: autoPlayer.queue.length, hint: !!autoPlayer.hint }) } });
