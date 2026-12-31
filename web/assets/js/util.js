// Small DOM/time/API helpers. All untrusted text goes through textContent, never innerHTML.

export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(node.style, v);
      else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'dataset') Object.assign(node.dataset, v);
      else if (v === true) node.setAttribute(k, '');
      else node.setAttribute(k, String(v));
    }
  }
  append(node, children);
  return node;
}

export function append(node, children) {
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

export function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }

// --- icons (static, author-controlled SVG markup only) ---------------------------------------
const P = {
  home: '<path d="m3 11 9-8 9 8"/><path d="M5 9.5V21h5v-6h4v6h5V9.5"/>',
  chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z"/>',
  code: '<path d="m8 8-4 4 4 4"/><path d="m16 8 4 4-4 4"/><path d="m13.5 5-3 14"/>',
  sliders: '<path d="M4 6h10"/><path d="M18 6h2"/><circle cx="16" cy="6" r="2"/><path d="M4 12h4"/><path d="M12 12h8"/><circle cx="10" cy="12" r="2"/><path d="M4 18h12"/><path d="M20 18h0"/><circle cx="18" cy="18" r="2"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
  send: '<path d="M12 19V5"/><path d="m5 12 7-7 7 7"/>',
  stop: '<rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor"/>',
  play: '<path d="M8 5.5v13l10.5-6.5Z" fill="currentColor"/>',
  pause: '<rect x="7" y="5.5" width="3.5" height="13" rx="1" fill="currentColor"/><rect x="13.5" y="5.5" width="3.5" height="13" rx="1" fill="currentColor"/>',
  volume: '<path d="M4 9.5v5h4l5 4v-13l-5 4Z"/><path d="M16.5 8.5a5 5 0 0 1 0 7"/><path d="M19 6a8.5 8.5 0 0 1 0 12"/>',
  clip: '<path d="m21 11-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h8"/>',
  check: '<path d="m5 12 5 5 9-10"/>',
  chev: '<path d="m9 6 6 6-6 6"/>',
  chevDown: '<path d="m6 9 6 6 6-6"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  pin: '<path d="M12 17v5"/><path d="M8 3h8l-1 6 3 3v2H6v-2l3-3Z"/>',
  archive: '<rect x="3" y="4" width="18" height="4" rx="1"/><path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8"/><path d="M10 12h4"/>',
  restore: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
  bubble: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/><path d="M8 12h.01M12 12h.01M16 12h.01"/>',
  cpu: '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>',
  zap: '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  refresh: '<path d="M21 12a9 9 0 0 1-15.5 6.2L3 16"/><path d="M3 12A9 9 0 0 1 18.5 5.8L21 8"/><path d="M21 3v5h-5"/><path d="M3 21v-5h5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  trash: '<path d="M4 7h16"/><path d="M10 11v6M14 11v6"/><path d="M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12"/><path d="M9 7V4h6v3"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  moon: '<path d="M20 14.5A8 8 0 0 1 9.5 4 8 8 0 1 0 20 14.5Z"/>',
  command: '<path d="M9 6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3Z"/>',
  back: '<path d="m15 18-6-6 6-6"/>',
  bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7Z"/>',
  tool: '<path d="M14.7 6.3a4 4 0 0 0-5.4 5.2L3 17.8V21h3.2l6.3-6.3a4 4 0 0 0 5.2-5.4l-2.6 2.6-2.4-.6-.6-2.4Z"/>',
  brain: '<path d="M9 4a3 3 0 0 0-3 3v.5A3 3 0 0 0 4 10.4 3 3 0 0 0 5 16a3 3 0 0 0 4 3.5V4Z"/><path d="M15 4a3 3 0 0 1 3 3v.5a3 3 0 0 1 2 2.9 3 3 0 0 1-1 5.6 3 3 0 0 1-4 3.5V4Z"/>',
  alert: '<path d="M12 3 2 20h20Z"/><path d="M12 10v4M12 17h.01"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/>',
  book: '<path d="M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2Z"/><path d="M4 19V5"/>',
  memory: '<path d="M4 6h16v12H4z"/><path d="M8 10h8M8 14h5"/>',
  calendar: '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
  file: '<path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9Z"/><path d="M14 3v6h6"/>',
  activity: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
  eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  micOff: '<path d="M9 6a3 3 0 0 1 6 0v5M9 9.5V11a3 3 0 0 0 4.6 2.5"/><path d="M5 11a7 7 0 0 0 11.3 5.5M19 11a7 7 0 0 1-.6 2.8M12 18v3M4 3l16 18"/>',
  phone: '<path d="M5 4h4l2 5-2.5 1.5a11 11 0 0 0 5 5L15 13l5 2v4a2 2 0 0 1-2 2A16 16 0 0 1 3 6a2 2 0 0 1 2-2Z"/>',
  phoneOff: '<path d="M2.5 14.5c-.6-1-.6-2.300.3-3.200 5-4.700 13.400-4.700 18.400 0 .9.900.9 2.200.3 3.200l-.8 1.300c-.4.600-1.100.900-1.800.700l-2.800-.8a1.500 1.500 0 0 1-1.100-1.500l.1-1.700a10.500 10.500 0 0 0-6.200 0l.1 1.700c0 .7-.4 1.300-1.100 1.500l-2.800.8c-.7.200-1.400-.1-1.800-.7Z"/>',
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5Z"/><path d="m3 13 9 5 9-5"/>',
  disk: '<ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
  terminal: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3M13 15h4"/>',
  external: '<path d="M14 4h6v6"/><path d="M20 4 10 14"/><path d="M19 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h5"/>',
  filter: '<path d="M3 5h18l-7 8v6l-4 2v-8Z"/>',
  swap: '<path d="M4 8h14"/><path d="m15 4 4 4-4 4"/><path d="M20 16H6"/><path d="m9 12-4 4 4 4"/>',
  keyboard: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M7 14h10"/>',
};
export function icon(name, cls = 'icon') {
  const span = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  span.setAttribute('viewBox', '0 0 24 24');
  span.setAttribute('fill', 'none');
  span.setAttribute('stroke', 'currentColor');
  span.setAttribute('stroke-width', '1.8');
  span.setAttribute('stroke-linecap', 'round');
  span.setAttribute('stroke-linejoin', 'round');
  span.setAttribute('aria-hidden', 'true');
  span.setAttribute('class', cls);
  span.innerHTML = P[name] || P.info; // static, author-controlled markup
  return span;
}

// --- time -------------------------------------------------------------------------------------
export const TZ = { zone: 'UTC' };
const fmtCache = new Map();
function fmt(opts) {
  const key = JSON.stringify(opts) + TZ.zone;
  if (!fmtCache.has(key)) fmtCache.set(key, new Intl.DateTimeFormat(undefined, { timeZone: TZ.zone, ...opts }));
  return fmtCache.get(key);
}
export function toDate(t) {
  if (t === null || t === undefined || t === '') return null;
  if (typeof t === 'number') return new Date(t < 1e12 ? t * 1000 : t);
  const d = new Date(t);
  return isNaN(d) ? null : d;
}
function dayKey(d) { return fmt({ year: 'numeric', month: '2-digit', day: '2-digit' }).format(d); }
export function dayBucket(t) {
  const d = toDate(t); if (!d) return 'Older';
  const now = new Date();
  const today = dayKey(now);
  const yest = dayKey(new Date(now.getTime() - 86400000));
  const k = dayKey(d);
  if (k === today) return 'Today';
  if (k === yest) return 'Yesterday';
  if (now - d < 7 * 86400000) return 'This week';
  return 'Older';
}
export function timeShort(t) {
  const d = toDate(t); if (!d) return '';
  const b = dayBucket(d);
  if (b === 'Today') return fmt({ hour: 'numeric', minute: '2-digit' }).format(d);
  if (b === 'Yesterday') return 'Yesterday';
  if (b === 'This week') return fmt({ weekday: 'short' }).format(d);
  const sameYear = fmt({ year: 'numeric' }).format(d) === fmt({ year: 'numeric' }).format(new Date());
  return fmt(sameYear ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: 'numeric' }).format(d);
}
export function timeOfDay(t) { const d = toDate(t); return d ? fmt({ hour: 'numeric', minute: '2-digit' }).format(d) : ''; }
export function dateLong(t) {
  const d = toDate(t); if (!d) return '';
  const b = dayBucket(d);
  if (b === 'Today' || b === 'Yesterday') return b;
  return fmt({ weekday: 'long', month: 'long', day: 'numeric' }).format(d);
}
export function fullStamp(t) { const d = toDate(t); return d ? fmt({ dateStyle: 'medium', timeStyle: 'short' }).format(d) : ''; }
export function sameDay(a, b) { const x = toDate(a), y = toDate(b); return x && y && dayKey(x) === dayKey(y); }
export function ago(t) {
  const d = toDate(t); if (!d) return '—';
  const s = Math.max(0, (Date.now() - d) / 1000);
  if (s < 45) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}
export function duration(sec) {
  if (sec === null || sec === undefined) return '—';
  sec = Math.max(0, Math.round(sec));
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  if (m) return `${m}m`;
  return `${sec}s`;
}
export function bytes(n) {
  if (n === null || n === undefined) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n < 10 && i ? n.toFixed(1) : Math.round(n)} ${u[i]}`;
}
export function num(n) { return n === null || n === undefined ? '—' : new Intl.NumberFormat().format(n); }
export function compact(n) { return n === null || n === undefined ? '—' : new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n); }

// --- api ---------------------------------------------------------------------------------------
export class ApiError extends Error { constructor(msg, status, data) { super(msg); this.status = status; this.data = data; } }
export async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: { Accept: 'application/json' }, credentials: 'same-origin' };
  if (opts.body !== undefined) {
    init.method = opts.method || 'POST';
    init.headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(opts.body);
  }
  if (init.method !== 'GET') init.headers['X-HAM-Request'] = '1';
  let res;
  try { res = await fetch(path, init); } catch (e) { throw new ApiError('Network error: the server is unreachable', 0); }
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (res.status === 401) { location.replace('/login'); await new Promise(() => {}); }
  if (!res.ok) throw new ApiError((data && data.error) || `Request failed (${res.status})`, res.status, data);
  return data;
}

// --- misc ------------------------------------------------------------------------------------
export function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {
    const ta = el('textarea', { style: { position: 'fixed', opacity: '0' } }); ta.value = text; document.body.append(ta); ta.select();
    let ok = false; try { ok = document.execCommand('copy'); } catch { ok = false; } ta.remove(); return ok;
  }
}
export function copyButton(getText, cls = 'icon-btn sm', label = 'Copy') {
  const b = el('button', { class: cls, title: label, 'aria-label': label, type: 'button' }, icon('copy'));
  b.addEventListener('click', async (e) => {
    e.stopPropagation(); e.preventDefault();
    const ok = await copyText(typeof getText === 'function' ? getText() : getText);
    b.replaceChildren(icon(ok ? 'check' : 'x')); b.classList.add('on');
    setTimeout(() => { b.replaceChildren(icon('copy')); b.classList.remove('on'); }, 1200);
  });
  return b;
}
export function toast(msg, kind = '') {
  const t = el('div', { class: `toast ${kind}` }, icon(kind === 'err' ? 'alert' : kind === 'ok' ? 'check' : 'info'), el('div', { text: msg }));
  document.getElementById('toasts').append(t);
  keepClear();
  setTimeout(() => fadeOut(t), kind === 'err' ? 6000 : 3200);
}
const fadeOut = (t) => { t.style.transition = 'opacity .3s, transform .2s'; t.style.opacity = '0'; setTimeout(() => t.remove(), 320); };

/** A new message from an agent: one small card at the bottom, the newest wins. Swipe it down or sideways to put it away. */
export function popup({ title, text, profile, onTap }) {
  document.querySelectorAll('.toast.popup').forEach(x => x.remove());
  const x = el('button', { class: 'icon-btn sm', type: 'button', title: 'Close', 'aria-label': 'Close' }, icon('x'));
  const open = el('button', { class: 'pop-open', type: 'button' }, avatarFor(profile, title, 'sm'), el('span', null, el('b', { text: title }), text ? el('span', { class: 'pop-text', text }) : null));
  const t = el('div', { class: 'toast popup' }, open, x);
  const timer = setTimeout(() => fadeOut(t), 5000);
  const close = () => { clearTimeout(timer); t.remove(); };
  let from = null, moved = false;
  t.addEventListener('pointerdown', (e) => { from = [e.clientX, e.clientY]; moved = false; });
  t.addEventListener('pointermove', (e) => {
    if (!from) return;
    const dx = e.clientX - from[0], dy = Math.max(0, e.clientY - from[1]);
    if (!moved && Math.hypot(dx, dy) < 8) return;
    if (!moved) { moved = true; t.setPointerCapture(e.pointerId); }
    t.style.transform = Math.abs(dx) > dy ? `translateX(${dx}px)` : `translateY(${dy}px)`;
    t.style.opacity = String(Math.max(.3, 1 - Math.max(Math.abs(dx), dy) / 260));
  });
  const end = (e) => {
    if (!from) return;
    const dx = Math.abs(e.clientX - from[0]), dy = e.clientY - from[1];
    from = null;
    if (moved && e.type === 'pointerup' && (dx > 60 || dy > 36)) { close(); return; }
    t.style.transform = ''; t.style.opacity = '';
  };
  t.addEventListener('pointerup', end);
  t.addEventListener('pointercancel', end);
  open.addEventListener('click', () => { if (moved) { moved = false; return; } close(); onTap(); });
  x.addEventListener('click', close);
  document.getElementById('toasts').append(t);
  keepClear();
}

/** What lies over the page at the bottom stays above the navigation, the message box and the buttons of a call. */
const CONTROLS = ['#bottomnav, .composer-wrap, .oi-mount:not(:empty), .lc-foot, .now-playing, .voice-hint', '.oi-banner'];
let clearing = null;
export function keepClear() {
  const root = document.documentElement, h = root.clientHeight, shown = document.querySelector('.toast, .oi-banner');
  let top = h;
  CONTROLS.forEach((sel, i) => {
    for (const n of i && innerWidth > 820 ? [] : document.querySelectorAll(sel)) {
      const r = n.getBoundingClientRect();
      if (r.height && r.width && r.bottom > h / 3 && !n.closest('.scrim')) top = Math.min(top, r.top);
    }
    root.style.setProperty(`--clear-${i}`, `${Math.round(Math.min(h - top, h - 240))}px`);
  });
  if (shown && !clearing) clearing = setInterval(keepClear, 150);
  if (!shown && clearing) { clearInterval(clearing); clearing = null; }
}
export function fuzzy(q, text) {
  q = q.toLowerCase(); text = (text || '').toLowerCase();
  if (!q) return 1;
  const i = text.indexOf(q);
  if (i >= 0) return 100 - Math.min(i, 50) + (i === 0 ? 30 : 0);
  // Subsequence match, only when the letters sit close together (avoids matching scattered letters).
  let ti = 0, score = 0, first = -1;
  for (const ch of q) { const f = text.indexOf(ch, ti); if (f < 0) return 0; if (first < 0) first = f; score += f === ti ? 3 : 1; ti = f + 1; }
  if (ti - first > q.length * 2 + 2) return 0;
  return score;
}
/** Names from the server (start-up data): the assistant's name, the chat apps, the agents in order. */
export const app = { name: 'Hermes', platforms: {}, agents: [], pictures: {} };
export function setAppInfo(boot) {
  app.name = boot.name || 'Hermes'; app.platforms = boot.platforms || {}; app.agents = (boot.profiles || []).map(p => p.id);
  app.pictures = Object.fromEntries((boot.profiles || []).filter(p => p.picture).map(p => [p.id, p.picture]));
  document.title = app.name;
}
const OWN_LABEL = { cli: 'CLI', tui: 'TUI', gui: 'App', local: 'App', oneshot: 'One-shot', cron: 'Cron', subagent: 'Sub-agent', webapp: 'App', tool: 'Tool', acp: 'Editor', desktop: 'Desktop', kanban: 'Kanban', webhook: 'Webhook', a2a: 'Agent' };
export const platformLabel = (s) => app.platforms[s] || OWN_LABEL[s] || (s ? s[0].toUpperCase() + s.slice(1).replace(/_/g, ' ') : '?');
export function initials(label) { return (label || '?').split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase(); }
export function avatarFor(profile, label, size = '') {
  const i = Math.max(0, app.agents.indexOf(profile)) % 5; // a steady colour per agent
  const av = el('div', { class: `avatar ${i ? 'c' + i : ''} ${size}` }, initials(label)), src = pictureOf(profile);
  if (src) {
    const img = el('img', { src, alt: '', draggable: 'false' });
    img.addEventListener('error', () => img.remove()); // the initials are underneath
    av.append(img);
  }
  return av;
}
/** The address of an agent's own picture, or null. */
export const pictureOf = (profile) => app.pictures[profile] ? `/api/agents/picture?profile=${encodeURIComponent(profile)}&v=${encodeURIComponent(app.pictures[profile])}` : null;
export function skeletonList(n = 6) { return el('div', null, Array.from({ length: n }, () => el('div', { class: 'skel skel-item' }))); }
export function emptyState(iconName, title, text, action) {
  return el('div', { class: 'empty' }, el('div', { class: 'big' }, icon(iconName)), el('h3', { text: title }), text ? el('p', { text }) : null, action || null);
}
export const storage = {
  get(k, d) { try { const v = localStorage.getItem('ham.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('ham.' + k, JSON.stringify(v)); } catch { /* ignore */ } },
};
/** Once per browser: take over the preferences an earlier app on this address kept under another prefix. */
export function importStorage(prefix) {
  if (!prefix || storage.get('imported', null)) return false;
  try {
    for (const k of Object.keys(localStorage)) if (k.startsWith(`${prefix}.`)) localStorage.setItem('ham.' + k.slice(prefix.length + 1), localStorage.getItem(k));
  } catch { return false; }
  storage.set('imported', prefix);
  return true;
}

/** Keyed DOM reconciliation: make parent's children match `items` (in order) while reusing nodes.
 *  items: [{ key, sig, render: () => Node, update?: (node) => void }]
 *  - same key + same sig  -> the existing node is kept untouched (no re-render, no reflow, animations keep running);
 *  - same key + new sig   -> update(node) patches it in place if given, else render() replaces just that node;
 *  - new key              -> render() (gets class 'enter' when animateNew, for a one-time entrance animation);
 *  - missing keys         -> removed. Nodes already in order are never moved (moving restarts CSS animations). */
export function reconcile(parent, items, { animateNew = false } = {}) {
  const old = parent.__keyed || new Map();
  const next = new Map();
  for (const it of items) {
    if (next.has(it.key)) continue; // duplicate keys: first wins
    const rec = old.get(it.key);
    if (rec && rec.sig === it.sig) { next.set(it.key, rec); continue; }
    if (rec && it.update) { it.update(rec.node); next.set(it.key, { node: rec.node, sig: it.sig }); continue; }
    const node = it.render();
    if (!rec && animateNew && node.classList) node.classList.add('enter');
    if (rec && rec.node.parentNode === parent) rec.node.replaceWith(node);
    next.set(it.key, { node, sig: it.sig });
  }
  for (const [k, r] of old) { const n = next.get(k); if ((!n || n.node !== r.node) && r.node.parentNode === parent) r.node.remove(); }
  let ref = parent.firstChild;
  for (const it of items) {
    const rec = next.get(it.key);
    if (!rec) continue;
    if (rec.node === ref) { ref = ref.nextSibling; continue; }
    parent.insertBefore(rec.node, ref);
  }
  while (ref) { const nx = ref.nextSibling; parent.removeChild(ref); ref = nx; }
  parent.__keyed = next;
}

/** Morph parent's children to match freshly built `nodes` without touching unchanged ones: nodes are keyed by
 *  data-key / href / class+text, and an existing node whose outerHTML is identical is kept (no DOM mutation,
 *  so no repaint/flicker, hover and focus survive). Used by lists that are rebuilt from polled data. */
export function morphChildren(parent, nodes) {
  const seen = new Map();
  const items = nodes.map((n) => {
    let key = n.nodeType === 1 ? (n.dataset?.key || n.getAttribute('href') || `${n.className}|${n.textContent.slice(0, 80)}`) : `#text|${n.textContent}`;
    const c = (seen.get(key) || 0) + 1; seen.set(key, c);
    if (c > 1) key = `${key}#${c}`;
    return { key, sig: n.nodeType === 1 ? n.outerHTML : n.textContent, render: () => n };
  });
  reconcile(parent, items);
}
