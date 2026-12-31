// App shell: state, router, live socket, top status strip, rail / bottom nav, palette, shortcuts.
import { el, icon, clear, api, morphChildren, toast, storage, TZ, duration, ago, app as info, importStorage, setAppInfo, platformLabel } from './util.js';
import { openPalette, isOverlayOpen } from './ui.js';
import * as home from './views/home.js';
import * as livePage from './views/live.js';
import * as chats from './views/chats.js';
import * as claude from './views/claude.js';
import * as manage from './views/manage.js';
import * as settings from './views/settings.js';
import * as cronView from './views/cron.js';
import * as caps from './views/caps.js';
import * as agentline from './views/agentline.js';
import { installDropzone } from './dropzone.js';
import * as ownerInput from './owner_input.js';
import { talkTo } from './talk.js';
import { initNotices } from './notices.js';
import { initUpdates, updatePill } from './updates.js';

export const state = {
  boot: null,
  prefs: { pins: {}, archived: {} },
  status: null,
  claudeRunning: [],
  ccManaged: [],
  gatewayConnected: false,
  route: { view: 'home', parts: [] },
};

// ------------------------------------------------------------------ event bus
const bus = new EventTarget();
export function on(type, fn) { const h = (e) => fn(e.detail); bus.addEventListener(type, h); return () => bus.removeEventListener(type, h); }
export function emit(type, detail) { bus.dispatchEvent(new CustomEvent(type, { detail })); }

/** Can messages reach this agent right now? An agent of another server has its own answer. */
export function hermesUp(id) {
  const a = state.boot?.profiles?.find(p => p.id === id);
  return a?.server ? a.up : state.gatewayConnected;
}

// ------------------------------------------------------------------ live socket
class Live {
  constructor() {
    this.ws = null; this.nonce = 0; this.waiters = new Map(); this.watches = new Map(); this.backoff = 1000; this.connected = false;
    // Per page load (not per storage) so a duplicated tab never shares the driving lock of a Claude session.
    this.clientId = 'c' + Array.from(crypto.getRandomValues(new Uint8Array(12)), b => b.toString(16).padStart(2, '0')).join('');
    this.ccWatches = new Set();
  }
  connect() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws`);
    this.ws = ws;
    ws.onopen = () => {
      this.connected = true; this.backoff = 1000; emit('live', { connected: true });
      for (const w of this.watches.values()) this.raw({ op: 'watch', ...w });
      for (const sid of this.ccWatches) this.ccReattach(sid, 0);
    };
    ws.onclose = (e) => {
      if (e.code === 4401) { location.replace('/login'); return; }
      this.connected = false; emit('live', { connected: false });
      for (const [, w] of this.waiters) w.reject(new Error('connection lost'));
      this.waiters.clear();
      setTimeout(() => this.connect(), this.backoff); this.backoff = Math.min(this.backoff * 2, 15000);
    };
    ws.onmessage = (e) => {
      let msg; try { msg = JSON.parse(e.data); } catch { return; }
      if (msg.type === 'ack' && msg.nonce && this.waiters.has(msg.nonce)) {
        const w = this.waiters.get(msg.nonce); this.waiters.delete(msg.nonce);
        msg.ok ? w.resolve(msg) : w.reject(Object.assign(new Error(msg.error || 'failed'), { data: msg }));
        return;
      }
      if (msg.type === 'gateway') { state.gatewayConnected = !!msg.connected; renderTop(); }
      if (msg.type === 'claude_running') { state.claudeRunning = msg.running || []; renderRailBadges(); }
      if (msg.type === 'cc_managed') state.ccManaged = msg.sessions || [];
      emit('ws:' + msg.type, msg);
    };
  }
  raw(obj) { if (this.ws && this.ws.readyState === 1) this.ws.send(JSON.stringify(obj)); }
  request(obj, timeout = 60000) {
    return new Promise((resolve, reject) => {
      if (!this.ws || this.ws.readyState !== 1) { reject(new Error('Not connected to the server')); return; }
      const nonce = `n${++this.nonce}`;
      const t = setTimeout(() => { this.waiters.delete(nonce); reject(new Error('Timed out')); }, timeout);
      this.waiters.set(nonce, { resolve: (v) => { clearTimeout(t); resolve(v); }, reject: (e) => { clearTimeout(t); reject(e); } });
      this.raw({ ...obj, nonce });
    });
  }
  /** Claude Code live-session op (cc.*), tagged with this tab's client id. */
  cc(op, payload = {}, timeout = 90000) { return this.request({ op, client: this.clientId, ...payload }, timeout); }
  ccReattach(sid, tries) {
    this.cc('cc.attach', { sid }).then(r => emit('cc:attached', { sid, state: r.state }))
      .catch(() => { if (tries < 5 && this.ccWatches.has(sid)) setTimeout(() => this.ccReattach(sid, tries + 1), 1500 * (tries + 1)); });
  }
  ccAttach(sid) { this.ccWatches.add(sid); return this.cc('cc.attach', { sid }); }
  ccDetach(sid) { this.ccWatches.delete(sid); this.raw({ op: 'cc.detach', client: this.clientId, sid }); }
  watch(profile, session_id, after_id) {
    const key = `${profile}:${session_id}`;
    this.watches.set(key, { profile, session_id, after_id });
    this.raw({ op: 'watch', profile, session_id, after_id });
  }
  unwatch(profile, session_id) {
    this.watches.delete(`${profile}:${session_id}`);
    this.raw({ op: 'unwatch', profile, session_id });
  }
}
export const live = new Live();

// ------------------------------------------------------------------ router
const VIEWS = { home, live: livePage, chats, agentline, claude, cron: cronView, caps, manage, settings };
const NAV = [
  { id: 'home', label: 'Home', icon: 'home', key: '1' },
  { id: 'live', label: 'Live call', short: 'Live', icon: 'phone', key: '2', cls: 'live-nav' },
  { id: 'chats', label: 'Chats', icon: 'chat', key: '3' },
  { id: 'claude', label: 'Claude Code', short: 'Claude', icon: 'code', key: '4', feature: 'claude_code' },
  { id: 'cron', label: 'Cron', icon: 'calendar', key: '5' },
  { id: 'caps', label: 'Capabilities', short: 'Skills', icon: 'layers', key: '6' },
  { id: 'manage', label: 'Manage', icon: 'sliders', key: '7' },
  { id: 'agentline', label: 'Agent Line', short: 'Line', icon: 'swap', key: '8', feature: 'agent_line' },
  { id: 'settings', label: 'Settings', icon: 'gear', key: '9' },
];
const shown = (n) => !n.feature || !!state.boot?.features?.[n.feature];
const MAIN_NAV = () => NAV.filter(n => n.id !== 'settings' && shown(n));
const PHONE_NAV = ['home', 'chats', 'live', 'cron', 'manage']; // the rest is one tap away on Home
const SETTINGS_NAV = NAV.find(n => n.id === 'settings');

export function go(hash) { if (location.hash !== hash) location.hash = hash; else onRoute(); }

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, '');
  const parts = raw.split('/').filter(Boolean).map(decodeURIComponent);
  const view = VIEWS[parts[0]] ? parts[0] : 'home';
  return { view, parts: parts.slice(1) };
}

let currentView = null;
function onRoute() {
  const route = parseHash();
  const prev = state.route;
  state.route = route;
  const app = document.getElementById('app');
  const mod = VIEWS[route.view];
  if (currentView !== route.view) {
    if (currentView && VIEWS[currentView].leave) VIEWS[currentView].leave();
    currentView = route.view;
    app.classList.toggle('no-list', !mod.hasList);
    const list = document.getElementById('listcol');
    clear(list);
    if (mod.hasList) mod.renderList(list);
  }
  app.classList.toggle('show-detail', mod.hasDetail ? mod.hasDetail(route) : true);
  mod.renderMain(document.getElementById('main'), route, prev);
  renderNav();
}

// ------------------------------------------------------------------ chrome
function navButton(n, cls) {
  const active = state.route.view === n.id;
  const b = el('button', { class: `${cls} ${n.cls || ''} ${active ? 'active' : ''} tip`, 'data-tip': `${n.label}  ·  Alt+${n.key}`, 'aria-label': n.label, 'aria-current': active ? 'page' : null, type: 'button' },
    icon(n.icon), cls === 'bn' ? el('span', { text: n.short || n.label }) : null);
  b.dataset.nav = n.id;
  b.addEventListener('click', () => {
    const last = storage.get(`last.${n.id}`, null);
    go(state.route.view === n.id || n.id === 'home' ? `#/${n.id}` : (last || `#/${n.id}`));
  });
  return b;
}

function renderNav() {
  const rail = clear(document.getElementById('rail'));
  rail.append(...MAIN_NAV().map(n => navButton(n, 'rail-btn')), el('div', { class: 'spacer' }), navButton(SETTINGS_NAV, 'rail-btn'));
  const bn = clear(document.getElementById('bottomnav'));
  bn.append(...PHONE_NAV.map(id => navButton(NAV.find(n => n.id === id), 'bn')));
  renderRailBadges();
}

function renderRailBadges() {
  const n = state.claudeRunning.filter(p => !p.hermes_internal).length;
  for (const b of document.querySelectorAll('[data-nav="claude"]')) {
    const badge = b.querySelector('.badge');
    if (n && badge) { badge.title = `${n} running`; continue; } // keep the pulsing node (no animation restart)
    if (!n && badge) badge.remove();
    if (n && !badge) b.append(el('span', { class: 'badge dot green pulse', title: `${n} running` }));
  }
}

export function renderTop() {
  const realTop = document.getElementById('topbar');
  const top = document.createElement('div'); // built off-screen, then morphed in: unchanged pills keep their nodes
  const st = state.status;
  const gw = st?.gateway;
  const gwUp = gw && (gw.service === 'active' || gw.pid_alive);
  top.append(el('div', { class: 'brand' }, el('span', { class: `reactor ${gwUp ? '' : 'off'}` }), info.name));
  const pills = el('div', { class: 'status-pills' });
  const oiPill = ownerInput.topPill(); // agent requests waiting for the owner (ask-owner)
  if (oiPill) pills.append(oiPill);
  const up = updatePill();
  if (up) pills.append(up);
  for (const a of state.boot?.agents || []) {
    const sig = gw?.chat?.[a.id];
    const online = (a.server || gwUp) && hermesUp(a.id) && (!sig || sig.state === 'connected');
    const watch = st?.watches?.[`${a.id}:${a.chat?.id}`];
    const busy = watch?.running;
    const p = el('button', { class: 'pill', type: 'button', title: `${a.label}: ${online ? 'online' : 'offline'}${sig ? ` · ${platformLabel(sig.platform)} ${sig.state} ${sig.at}` : ''}` },
      el('span', { class: `dot ${busy ? 'accent pulse' : online ? 'green' : gwUp ? 'amber' : 'red'}` }), a.label,
      el('span', { class: 'sub', text: busy ? 'working…' : online ? 'online' : 'offline' }));
    p.addEventListener('click', () => go(`#/chats/${a.id}`));
    pills.append(p);
  }
  if (gw) {
    pills.append(el('span', { class: 'pill gw', title: `Hermes gateway: ${gw.service}${gw.version ? ' · v' + gw.version : ''}` },
      el('span', { class: `dot ${gwUp ? 'green' : 'red'}` }), 'Gateway',
      el('span', { class: 'sub', text: gwUp ? `up ${duration(gw.uptime)}` : gw.service })));
  }
  if (!state.gatewayConnected && state.boot) {
    pills.append(el('span', { class: 'pill', title: state.status?.bridge?.error || 'Bridge disconnected' }, el('span', { class: 'dot amber' }), 'Bridge reconnecting'));
  }
  top.append(pills);
  const actions = el('div', { class: 'top-actions' });
  const k = el('button', { class: 'btn ghost sm', type: 'button', title: 'Command palette (Ctrl/⌘ K)' }, icon('search'), el('span', { class: 'kbd' }, navigator.platform.includes('Mac') ? '⌘K' : 'Ctrl K'));
  k.addEventListener('click', () => palette());
  const theme = el('button', { class: 'icon-btn', type: 'button', title: 'Switch theme (Dark / Light)', 'aria-label': 'Switch theme' }, icon(document.documentElement.dataset.theme === 'dark' ? 'sun' : 'moon'));
  theme.addEventListener('click', () => { setTheme(THEMES[(THEMES.indexOf(document.documentElement.dataset.theme) + 1) % THEMES.length]); renderTop(); });
  const gear = el('button', { class: 'icon-btn top-settings', type: 'button', title: 'Settings', 'aria-label': 'Settings' }, icon('gear'));
  gear.addEventListener('click', () => go('#/settings'));
  actions.append(k, theme, gear);
  top.append(actions);
  morphChildren(realTop, [...top.childNodes]);
}

export const THEMES = ['dark', 'light'];
const THEME_COLOR = { dark: '#262624', light: '#faf9f5' };
export function setTheme(t) {
  if (t === 'claude') t = 'light'; // the old cream 'Claude' theme is now Light
  if (!THEMES.includes(t)) t = 'dark';
  document.documentElement.dataset.theme = t;
  document.querySelector('meta[name="theme-color"]').setAttribute('content', THEME_COLOR[t]);
  storage.set('theme', t);
}

// ------------------------------------------------------------------ palette
async function palette() {
  openPalette(async () => {
    const items = [];
    let order = 0;
    for (const a of state.boot?.agents || []) {
      items.push({ group: 'Agents', icon: 'phone', title: `Talk live with ${a.label}`, sub: 'call', order: order++, run: () => talkTo(a.id) });
      items.push({ group: 'Agents', icon: 'bubble', title: a.label, sub: 'main conversation', order: order++, run: () => go(`#/chats/${a.id}`) });
    }
    for (const n of NAV.filter(shown)) items.push({ group: 'Pages', icon: n.icon, title: n.label, sub: `Alt+${n.key}`, order: order++, run: () => go(`#/${n.id}`) });
    for (const [sec, label] of manage.SECTIONS) items.push({ group: 'Manage', icon: 'sliders', title: `Manage · ${label}`, order: order++, run: () => go(`#/manage/${sec}`) });
    try {
      const [h, c] = await Promise.all([api('/api/hermes/sessions?profile=all'), api('/api/claude/sessions')]);
      for (const s of h.sessions.slice(0, 200)) items.push({ group: 'Hermes sessions', icon: s.chat_platform ? 'bubble' : 'chat', title: s.title || s.preview || s.id, sub: `${s.profile} · ${s.source} · ${ago(s.last_at)}`, keywords: s.id, order: 1000 + order++, run: () => go(`#/chats/${s.profile}/${encodeURIComponent(s.id)}`) });
      for (const s of c.sessions.slice(0, 300)) items.push({ group: 'Claude Code', icon: 'code', title: s.title, sub: `${s.project_label} · ${s.state} · ${ago(s.mtime)}`, keywords: s.id, order: 2000 + order++, run: () => go(`#/claude/${s.id}`) });
    } catch { /* palette still works for pages */ }
    return items;
  });
}

// ------------------------------------------------------------------ shortcuts
function onKey(e) {
  const mod = e.metaKey || e.ctrlKey;
  if (mod && e.key.toLowerCase() === 'k') { e.preventDefault(); palette(); return; }
  if (isOverlayOpen()) return;
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName) || document.activeElement?.isContentEditable;
  if (e.altKey && !mod && /^[1-9]$/.test(e.key)) { const n = NAV[+e.key - 1]; if (shown(n)) { e.preventDefault(); go(`#/${n.id}`); } return; }
  if (typing) return;
  if (e.key === '/') { const s = document.querySelector('#listcol .search input'); if (s) { e.preventDefault(); s.focus(); } return; }
  if (e.key === 'j' || e.key === 'k') { moveSelection(e.key === 'j' ? 1 : -1); e.preventDefault(); }
}
function moveSelection(d) {
  const items = [...document.querySelectorAll('#listcol .item, #listcol .agent-card')];
  if (!items.length) return;
  let i = items.findIndex(x => x.classList.contains('selected'));
  i = Math.max(0, Math.min(items.length - 1, i + d));
  items[i].click(); items[i].scrollIntoView({ block: 'nearest' });
}

// ------------------------------------------------------------------ boot
async function refreshStatus() {
  try { state.status = await api('/api/status'); } catch { /* shown as offline */ }
  renderTop(); emit('status', state.status);
}

/** Load the start-up data again: names, agents, voices or main conversations changed. */
export async function refreshBoot() {
  try { state.boot = await api('/api/bootstrap'); setAppInfo(state.boot); TZ.zone = state.boot.timezone; renderTop(); renderNav(); emit('boot', state.boot); } catch { /* keep the old one */ }
}

export async function refreshPrefs() { try { state.prefs = await api('/api/prefs'); } catch { /* keep */ } return state.prefs; }
export async function setPref(kind, key, value) { state.prefs = await api('/api/prefs', { body: { kind, key, value } }); emit('prefs', state.prefs); return state.prefs; }

async function boot() {
  setTheme(storage.get('theme', 'dark'));
  const appEl = document.getElementById('app');
  renderNav();
  try {
    state.boot = await api('/api/bootstrap');
    setAppInfo(state.boot); TZ.zone = state.boot.timezone || 'UTC';
    if (importStorage(state.boot.import_storage)) setTheme(storage.get('theme', 'dark'));
    state.gatewayConnected = !!state.boot.bridge?.connected;
  } catch (e) {
    clear(document.getElementById('main')).append(el('div', { class: 'empty' }, el('div', { class: 'big' }, icon('alert')), el('h3', { text: 'Can’t reach the server' }), el('p', { text: e.message })));
    appEl.removeAttribute('aria-busy');
    setTimeout(boot, 4000);
    return;
  }
  await refreshPrefs();
  appEl.removeAttribute('aria-busy');
  initNotices();
  initUpdates();
  live.connect();
  ownerInput.init(on);
  ownerInput.onChange(renderTop);
  renderTop(); renderNav();
  window.addEventListener('hashchange', onRoute);
  document.addEventListener('keydown', onKey);
  installDropzone();
  onRoute();
  refreshStatus();
  setInterval(refreshStatus, 10000);
  if (state.boot.features?.claude_code) api('/api/claude/running').then(r => { state.claudeRunning = r.running || []; renderRailBadges(); }).catch(() => {});
  api('/api/claude/live').then(r => { state.ccManaged = r.sessions || []; state.ccLimits = r; }).catch(() => {});
  on('ws:routes', refreshBoot); on('ws:settings', refreshBoot);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refreshStatus(); });
}

boot();
