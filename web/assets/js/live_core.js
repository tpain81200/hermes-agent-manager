// Live talk mode, the parts without a microphone, speaker or DOM: voice activity detection, end-of-turn timing,
// cutting a streamed reply into speakable sentences, the echo check, and audio conversion.

export const FRAME_MS = 20;

/** Voice activity detection on 20 ms frames. Loudness above the rumble band is compared with a noise floor that
 *  adapts to the room. While the reply is playing the bar is higher and speech must last longer, because echo
 *  cancellation leaves some of the reply in the microphone. */
export class Vad {
  constructor(rate) {
    this.rate = rate; this.floor = 0.004; this.k = Math.exp(-2 * Math.PI * 180 / rate); this.lp = 0; this.level = 0;
    this.reset();
  }
  reset() { this.pre = []; this.frames = []; this.recent = []; this.speaking = false; this.silenceMs = 0; this.maybe = false; this.duringPlayback = false; }

  rms(f) {
    let sum = 0, lp = this.lp; const k = this.k;
    for (let i = 0; i < f.length; i++) { lp = f[i] + (lp - f[i]) * k; const v = f[i] - lp; sum += v * v; }
    this.lp = lp;
    return Math.sqrt(sum / f.length);
  }

  /** Returns 'maybe' (might be speech over the reply), 'cancel' (it was not), 'start', or null. */
  push(f, playing) {
    const r = this.level = this.rms(f);
    if (r < this.floor) this.floor += (r - this.floor) * 0.2;
    else if (this.speaking) this.floor += (r - this.floor) * 0.0015;
    else if (!playing) this.floor += (r - this.floor) * 0.01;
    this.floor = Math.min(0.05, Math.max(0.0005, this.floor));
    if (this.speaking) {
      this.frames.push(f);
      this.silenceMs = r < Math.max(0.007, this.floor * 2) ? this.silenceMs + FRAME_MS : 0;
      return null;
    }
    this.pre.push(f); if (this.pre.length > 35) this.pre.shift(); // 0.7 s, so the first syllable is not lost
    this.recent.push(r > (playing ? Math.max(0.028, this.floor * 4) : Math.max(0.011, this.floor * 3)) ? 1 : 0);
    const [need, win] = playing ? [12, 15] : [7, 11];
    while (this.recent.length > win) this.recent.shift();
    const hits = this.recent.reduce((a, b) => a + b, 0);
    if (hits >= need) {
      this.speaking = true; this.silenceMs = 0; this.maybe = false; this.duringPlayback = playing;
      this.frames = this.pre; this.pre = []; this.recent = [];
      return 'start';
    }
    if (playing && !this.maybe && hits >= 5) { this.maybe = true; return 'maybe'; }
    if (this.maybe && hits <= 1) { this.maybe = false; return 'cancel'; }
    return null;
  }
  get speechMs() { return this.frames.length * FRAME_MS; }
  snapshot() { return this.frames.slice(); }
  finish() { const f = this.frames; const p = this.duringPlayback; this.reset(); return { frames: f, duringPlayback: p }; }
}

/** 16 kHz mono 16-bit WAV from Float32 frames (area average, so nothing above 8 kHz folds back loudly). */
export function toWav(frames, rate, outRate = 16000) {
  const n = frames.reduce((a, f) => a + f.length, 0);
  const all = new Float32Array(n); let o = 0; for (const f of frames) { all.set(f, o); o += f.length; }
  const step = rate / outRate, m = Math.floor(n / step);
  const buf = new ArrayBuffer(44 + m * 2), v = new DataView(buf);
  const w = (p, s) => { for (let i = 0; i < s.length; i++) v.setUint8(p + i, s.charCodeAt(i)); };
  w(0, 'RIFF'); v.setUint32(4, 36 + m * 2, true); w(8, 'WAVEfmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, outRate, true); v.setUint32(28, outRate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, m * 2, true);
  for (let i = 0; i < m; i++) {
    const a = Math.floor(i * step), b = Math.max(a + 1, Math.min(n, Math.floor((i + 1) * step)));
    let s = 0; for (let j = a; j < b; j++) s += all[j];
    v.setInt16(44 + i * 2, Math.max(-1, Math.min(1, s / (b - a))) * 32767, true);
  }
  return buf;
}

/** Streaming s16le PCM -> Float32 at the output rate. Keeps its position across chunks, so there are no clicks. */
export class PcmStream {
  constructor(inRate, outRate) { this.step = inRate / outRate; this.pos = 1; this.last = 0; this.odd = null; }
  push(bytes) {
    if (this.odd !== null) { const j = new Uint8Array(bytes.length + 1); j[0] = this.odd; j.set(bytes, 1); bytes = j; this.odd = null; }
    if (bytes.length % 2) { this.odd = bytes[bytes.length - 1]; bytes = bytes.subarray(0, bytes.length - 1); }
    const n = bytes.length / 2; if (!n) return new Float32Array(0);
    const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
    const x = new Float32Array(n + 1); x[0] = this.last;
    for (let i = 0; i < n; i++) x[i + 1] = v.getInt16(i * 2, true) / 32768;
    const out = []; let p = this.pos;
    while (p <= n) { const i = Math.floor(p), f = p - i; out.push(f ? x[i] + (x[i + 1] - x[i]) * f : x[i]); p += this.step; }
    this.pos = p - n; this.last = x[n];
    return Float32Array.from(out);
  }
}

// ------------------------------------------------------------------------------------------------ reply -> speech

/** Markdown to words worth saying. */
export function speakable(md) {
  let t = String(md || '');
  t = t.replace(/!\[[^\]]*\]\([^)]*\)/g, ' ').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1');
  t = t.replace(/https?:\/\/\S+/g, 'a link');
  t = t.replace(/^\s*MEDIA:.*$/gm, ' ');
  t = t.split('\n').filter(l => !/^\s*\|?[\s:|-]*-{3,}[\s:|-]*$/.test(l)).map(l => l.replace(/^\s*(#{1,6}\s+|>\s?|[-*+•]\s+)/, '').replace(/^\s*\|(.*)\|\s*$/, '$1').replace(/\s*\|\s*/g, ', ')).join('\n');
  t = t.replace(/`([^`]*)`/g, '$1').replace(/(\*\*|__|~~)/g, '').replace(/(^|[\s(])[*_](?=\S)/g, '$1').replace(/(\S)[*_](?=[\s).,;:!?]|$)/g, '$1');
  t = t.replace(/[\p{Extended_Pictographic}\u{FE0F}\u{200D}]/gu, '');
  t = t.replace(/\s+/g, ' ').trim();
  return /[\p{L}\p{N}]/u.test(t) ? t : '';
}

const ABBR = /(?:\b(?:mr|mrs|ms|dr|st|vs|etc|e\.g|i\.e|no|approx|jr|sr|inc)|\b[A-Z]|(?:^|\n)\s*\d{1,2})\.$/i;

/** Cuts streamed text into pieces to speak: at sentence ends and line ends, and for a long opening clause also at a
 *  comma. Code blocks are left out. */
export class SentenceCutter {
  constructor() { this.reset(); }
  reset() { this.buf = ''; this.code = false; }
  feed(delta) {
    this.buf += delta;
    const out = [];
    for (;;) {
      if (this.code) {
        const e = this.buf.indexOf('```');
        if (e < 0) { this.buf = this.buf.slice(-2); break; }
        this.buf = this.buf.slice(e + 3); this.code = false; continue;
      }
      const cut = this.find();
      if (!cut) break;
      const piece = speakable(this.buf.slice(0, cut.at));
      this.buf = this.buf.slice(cut.at + (cut.fence ? 3 : 0));
      if (cut.fence) this.code = true;
      if (piece) out.push(...split(piece));
    }
    return out;
  }
  find() {
    const b = this.buf, fence = b.indexOf('```');
    const re = /[.!?…]+["'”’)\]*_]*\s+|\n+/g; let m;
    while ((m = re.exec(b)) && (fence < 0 || m.index < fence)) {
      const end = m.index + m[0].length, head = b.slice(0, m.index + 1);
      if (!m[0].startsWith('\n') && ABBR.test(head)) continue;
      if (head.trim().length < 12 && !m[0].includes('\n') && end < b.length) { // "Yes. " waits for its neighbour if that is already here
        const nx = /[.!?…]["'”’)\]]*\s|\n/.exec(b.slice(end)); if (nx) continue;
      }
      return { at: end };
    }
    if (fence >= 0) return { at: fence, fence: true };
    if (b.length > 160) { const c = b.lastIndexOf(', ', 150); if (c > 50) return { at: c + 2 }; }
    return null;
  }
  /** Does what is left look like a finished sentence (the stream has just gone quiet)? */
  get settled() { return !this.code && /[.!?…]["'”’)\]*_]*\s*$/.test(this.buf) && !ABBR.test(this.buf.trim()); }
  flush() { const t = this.code ? '' : speakable(this.buf); this.buf = ''; this.code = false; return t ? split(t) : []; }
}

/** The server takes up to 800 characters per piece. */
function split(t) {
  const out = [];
  while (t.length > 400) { let c = t.lastIndexOf(', ', 400); if (c < 100) c = t.lastIndexOf(' ', 400); if (c < 100) c = 400; out.push(t.slice(0, c + 1).trim()); t = t.slice(c + 1).trim(); }
  if (t) out.push(t);
  return out;
}

// ------------------------------------------------------------------------------------------------ what was said

export const words = (t) => String(t || '').toLowerCase().replace(/['’]/g, '').split(/[^\p{L}\p{N}]+/u).filter(Boolean);

/** Is this transcript just the reply coming back through the microphone? Only asked about speech heard while the
 *  reply was playing. One or two words count as theirs ("yes", "stop") unless they were being said. */
export function isEcho(transcript, spoken) {
  const a = words(transcript), b = words(spoken);
  if (a.length < 2 || !b.length) return false;
  const pairs = new Set(); for (let i = 1; i < b.length; i++) pairs.add(`${b[i - 1]} ${b[i]}`);
  let hit = 0; for (let i = 1; i < a.length; i++) if (pairs.has(`${a[i - 1]} ${a[i]}`)) hit++;
  return hit / (a.length - 1) >= (a.length < 4 ? 1 : 0.6);
}

const STOP = new Set(['stop', 'stop it', 'stop talking', 'ok stop', 'okay stop', 'be quiet', 'quiet', 'shut up', 'enough', 'thats enough', 'never mind', 'nevermind']);
export const isStopPhrase = (t) => STOP.has(words(t).join(' '));

const OPEN_END = new Set('a about after an and as at because before but by for from if in into is like my of on or our so than that the their then to uh um er unless until was when where which while with your'.split(' '));
/** Does it sound finished? A trailing "and", "the", "um" or comma means they are still thinking. */
export function soundsFinished(t) {
  const s = String(t || '').trim(), w = words(s);
  return !!w.length && !OPEN_END.has(w[w.length - 1]) && !/[,;:\-–—…]$|\.\.\.$/.test(s);
}

/** Silence that ends their turn: [when it sounds finished, when it does not]. */
export const PAUSES = { short: [500, 1100], normal: [750, 1600], long: [1300, 2600] };
