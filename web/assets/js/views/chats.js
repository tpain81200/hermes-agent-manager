// Chats: the agents' chat-app conversations + every Hermes session, with the live chat pane.
import { el, icon, clear, reconcile, morphChildren, api, toast, timeShort, timeOfDay, dateLong, fullStamp, sameDay, dayBucket, ago, num, debounce,
  copyButton, avatarFor, skeletonList, emptyState, storage, platformLabel } from '../util.js';
import { renderMarkdown } from '../md.js';
import { confirmDialog, promptDialog } from '../ui.js';
import { VoiceRecorder, voiceNote, voiceSupported, voiceUnsupportedReason, unquoteTranscript, VOICE_MARKER, VOICE_MARKER_RE, autoPlayer } from '../voice.js';
import { registerDropTarget } from '../dropzone.js';
import { state, go, live, on, setPref, refreshBoot, hermesUp } from '../app.js';
import { mountFor as mountOwnerInput } from '../owner_input.js';
import { LiveCall, liveCallSupported, liveCallActive } from '../live_call.js';
import { talkButton } from '../talk.js';
import * as reads from '../reads.js';

export const hasList = true;
export const hasDetail = (route) => route.parts.length > 0;

const filters = { profile: storage.get('chats.profile', 'all'), platform: storage.get('chats.platform', 'all'), q: '', hidden: false,
  runs: storage.get('chats.showRuns', false) };
// Scheduled (cron) and one-shot runs are machine runs, not conversations: they live in the Cron section and
// only show here with the "Show scheduled runs" chip. The server flags them as `machine`.
const isMachine = (s) => !!s.machine || s.source === 'cron' || s.source === 'oneshot';
let listData = null;
let listRoot = null;
let unsubs = [];
let refreshTimer = null;

const profLabel = (p) => (state.boot?.profiles || []).find(x => x.id === p)?.label || p;
const prefKey = (s) => `hermes:${s.profile}:${s.id}`;

// ============================================================================ list column
export function renderList(container) {
  listRoot = container;
  const search = el('input', { type: 'search', placeholder: 'Search sessions', 'aria-label': 'Search sessions', value: filters.q });
  search.addEventListener('input', debounce(() => { filters.q = search.value.trim(); drawList(); }, 120));
  const chips = el('div', { class: 'chips' });
  const profiles = [{ id: 'all', label: 'All' }, ...(state.boot?.profiles || [])];
  for (const p of profiles) {
    const c = el('button', { class: `chip ${filters.profile === p.id ? 'on' : ''}`, type: 'button' }, p.label);
    c.addEventListener('click', () => { filters.profile = p.id; storage.set('chats.profile', p.id); chips.querySelectorAll('.chip').forEach(x => x.classList.remove('on')); c.classList.add('on'); drawList(); });
    chips.append(c);
  }
  const runsChip = el('button', { class: `chip ${filters.runs ? 'on' : ''}`, type: 'button', 'aria-pressed': filters.runs ? 'true' : 'false',
    title: 'Scheduled (cron) and one-shot runs normally live under Cron. Show them in this list too.' }, icon('calendar'), 'Show scheduled runs');
  runsChip.addEventListener('click', () => {
    filters.runs = !filters.runs; storage.set('chats.showRuns', filters.runs);
    runsChip.classList.toggle('on', filters.runs); runsChip.setAttribute('aria-pressed', filters.runs ? 'true' : 'false'); drawList();
  });
  const plat = el('select', { class: 'chip', 'aria-label': 'Platform filter' });
  plat.addEventListener('change', () => { filters.platform = plat.value; storage.set('chats.platform', plat.value); drawList(); });
  chips.append(plat, runsChip);
  const refresh = el('button', { class: 'icon-btn sm', title: 'Refresh', 'aria-label': 'Refresh', type: 'button' }, icon('refresh'));
  refresh.addEventListener('click', () => load(true));
  const add = el('button', { class: 'icon-btn sm', title: 'New conversation', 'aria-label': 'New conversation', type: 'button', disabled: state.boot?.allow_writes ? null : true }, icon('plus'));
  add.addEventListener('click', pickNewChat);
  container.append(
    el('div', { class: 'list-head' },
      el('div', { class: 'list-title' }, el('h2', { text: 'Chats' }), el('span', { class: 'row', style: { gap: '2px' } }, add, refresh)),
      el('label', { class: 'search' }, icon('search'), search, el('span', { class: 'kbd' }, '/')),
      chips),
    el('div', { class: 'list-body', id: 'chat-list' }, skeletonList(8)));
  unsubs.forEach(u => u()); unsubs = [];
  unsubs.push(on('ws:sessions_changed', debounce(() => load(), 400)));
  unsubs.push(on('ws:read', (m) => { if (reads.heard(m.profile, m.at)) drawList(); }));
  unsubs.push(on('prefs', () => drawList()));
  unsubs.push(on('boot', () => drawList()));
  clearInterval(refreshTimer); refreshTimer = setInterval(() => load(), 30000);
  load();
}

/** The open conversation, once it can take a message (used to start a call from another page). */
export function readyView(profile, sid) {
  return current && current.profile === profile && current.sid === sid && current.meta && !current.sendBlockReason() ? current : null;
}
export function viewProblem() { return current?.watch?.error || (current?.meta && (current.meta.ended_at || !current.meta.can_send)) ? current.sendBlockReason() : null; }

export async function newChat(profile) {
  try {
    const r = await api('/api/chat/new', { body: { profile } });
    await refreshBoot();
    go(`#/chats/${profile}/${encodeURIComponent(r.session_id)}`);
  } catch (e) { toast(`Could not start a conversation: ${e.message}`, 'err'); }
}
async function pickNewChat() {
  const agents = state.boot?.agents || [];
  if (agents.length < 2) { newChat(agents[0]?.id || 'default'); return; }
  const list = el('div', { class: 'stack' });
  const done = confirmDialog({ title: 'New conversation with…', body: list, confirmLabel: 'Close' });
  for (const a of agents) {
    const b = el('button', { class: 'btn', type: 'button', style: { justifyContent: 'flex-start', height: '44px' } }, avatarFor(a.id, a.label, 'sm'), a.label);
    b.addEventListener('click', () => { list.closest('.dialog').querySelector('.df .btn').click(); newChat(a.id); });
    list.append(b);
  }
  await done;
}

export function leave() { unsubs.forEach(u => u()); unsubs = []; clearInterval(refreshTimer); current?.destroy(); current = null; }

async function load(manual) {
  try {
    listData = await api(`/api/hermes/sessions?profile=all${filters.hidden ? '&include_hidden=1' : ''}`);
    drawList();
    if (manual) toast('Sessions refreshed');
  } catch (e) {
    const body = document.getElementById('chat-list');
    if (body && !listData) clear(body).append(emptyState('alert', 'Couldn’t load sessions', e.message));
  }
}

function sessionDot(s) {
  if (s.turn_running) return 'accent pulse';
  if (state.prefs.archived[prefKey(s)] || s.archived) return 'grey';
  if (s.live && !s.ended_at) return 'green';
  return s.ended_at ? 'grey' : 'amber';
}

function drawList() {
  const target = document.getElementById('chat-list');
  if (!target || !listData) return;
  const body = document.createElement('div'); // built off-screen, then morphed in (unchanged rows keep their nodes)
  // platform select options
  const plat = listRoot.querySelector('select.chip');
  // Machine runs and their descendants (e.g. a cron run's sub-agents) are left out unless the chip is on.
  const machineIds = new Set();
  if (!filters.runs) {
    const byKey = new Map(listData.sessions.map(s => [`${s.profile}:${s.id}`, s]));
    const underMachine = (s, depth = 0) => {
      if (isMachine(s)) return true;
      const p = s.parent_session_id && byKey.get(`${s.profile}:${s.parent_session_id}`);
      return !!p && depth < 8 && underMachine(p, depth + 1);
    };
    for (const s of listData.sessions) if (underMachine(s)) machineIds.add(`${s.profile}:${s.id}`);
  }
  const visibleSessions = listData.sessions.filter(s => !machineIds.has(`${s.profile}:${s.id}`));
  const sources = [...new Set(visibleSessions.map(s => s.source || 'unknown'))].sort();
  if (plat && plat.options.length !== sources.length + 1) {
    clear(plat).append(el('option', { value: 'all', text: 'All platforms' }), ...sources.map(s => el('option', { value: s, text: platformLabel(s) })));
  }
  if (plat) plat.value = sources.includes(filters.platform) ? filters.platform : 'all';
  const q = filters.q.toLowerCase();
  const sel = selectedKey();

  let rows = visibleSessions.filter(s =>
    (filters.profile === 'all' || s.profile === filters.profile) &&
    (filters.platform === 'all' || s.source === filters.platform) &&
    (!q || `${s.title || ''} ${s.preview || ''} ${s.id} ${s.source}`.toLowerCase().includes(q)));
  // Nest sub-agent sessions under their parent (sessions.parent_session_id, source 'subagent').
  const present = new Set(rows.map(s => `${s.profile}:${s.id}`));
  const kids = new Map();
  rows = rows.filter(s => {
    const pk = `${s.profile}:${s.parent_session_id}`;
    if (s.source === 'subagent' && !s.archived && s.parent_session_id && present.has(pk)) {
      if (!kids.has(pk)) kids.set(pk, []);
      kids.get(pk).push(s);
      return false;
    }
    return true;
  });
  // Each agent's ONE main conversation lives in the "Live Agent Sessions" accordion only; every
  // other session (including earlier parts of that conversation after a /new reset) stays below.
  const liveRows = new Map(listData.sessions.filter(s => s.chat_pinned).map(s => [s.profile, s]));
  rows = rows.filter(s => !s.chat_pinned);
  liveAgents(body, q, sel, liveRows, kids);
  const isArchived = (s) => !!state.prefs.archived[prefKey(s)] || !!s.archived;
  const pinned = rows.filter(s => state.prefs.pins[prefKey(s)] && !isArchived(s));
  const archived = rows.filter(isArchived);
  const normal = rows.filter(s => !state.prefs.pins[prefKey(s)] && !isArchived(s));

  const section = (label, items, opts = {}) => {
    if (!items.length) return;
    const head = el('div', { class: 'group-label' }, label, el('span', { class: 'count', text: String(items.length) }));
    if (opts.collapsible) {
      const open = storage.get(`chats.open.${label}`, false);
      const t = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': open ? 'Collapse' : 'Expand' }, icon(open ? 'chevDown' : 'chev'));
      t.addEventListener('click', () => { storage.set(`chats.open.${label}`, !open); drawList(); });
      head.append(t);
      body.append(head);
      if (!open) return;
    } else body.append(head);
    for (const s of items) {
      body.append(sessionItem(s, sel));
      const k = kids.get(`${s.profile}:${s.id}`);
      if (k) body.append(subTree(s, k, sel));
    }
  };
  section('Pinned', pinned);
  const groups = { Today: [], Yesterday: [], 'This week': [], Older: [] };
  for (const s of normal) groups[dayBucket(s.last_at)].push(s);
  for (const [k, v] of Object.entries(groups)) section(k, v);
  section('Archived', archived, { collapsible: true });
  if (!rows.length && !liveRows.size) body.append(el('div', { class: 'empty', style: { height: 'auto', padding: '30px 10px' } }, el('p', { text: q ? 'No sessions match your search.' : 'No sessions for this filter.' })));
  const hid = el('button', { class: 'btn ghost sm', type: 'button', style: { margin: '14px auto 0', display: 'flex' } }, icon('eye'), filters.hidden ? 'Hide hidden sessions' : 'Show hidden sessions');
  hid.addEventListener('click', () => { filters.hidden = !filters.hidden; load(); });
  body.append(hid);
  morphChildren(target, [...body.childNodes]);
}

/** Collapsible "Live Agent Sessions": one row per agent opening its main conversation. */
function liveAgents(body, q, sel, liveRows, kids) {
  const agents = (state.boot?.agents || []).filter(a => filters.profile === 'all' || filters.profile === a.id);
  if (!agents.length) return;
  const rowsFor = agents.map(a => ({ a, row: liveRows.get(a.id) || null })).filter(({ a, row }) => {
    if (!q) return true;
    return `${a.label} ${row?.title || ''} ${row?.last_message?.text || ''} ${row?.preview || ''} live`.toLowerCase().includes(q);
  });
  if (q && !rowsFor.length) return;
  const open = storage.get('chats.liveOpen', true) || !!q;
  const busyN = rowsFor.filter(({ a, row }) => agentBusy(a, row)).length;
  const head = el('button', { class: 'agent-group-head', type: 'button', 'data-key': 'live-agents-head', 'aria-expanded': open ? 'true' : 'false', 'aria-controls': 'live-agents' },
    icon(open ? 'chevDown' : 'chev'), 'Live Agent Sessions', el('span', { class: 'count', text: String(rowsFor.length) }),
    busyN ? el('span', { class: 'tag running', text: `${busyN} working` }) : null);
  head.addEventListener('click', () => { storage.set('chats.liveOpen', !open); drawList(); });
  // Head, rows and the closing rule are siblings in the list (each keyed), so the keyed morph replaces
  // only a row whose content changed: no re-render of the whole section on every update.
  body.append(head);
  const group = { append: (...n) => body.append(...n) };
  if (open) {
    for (const { a, row } of rowsFor) {
      const sig = a.chat;
      const gw = state.status?.gateway?.chat?.[a.id];
      const online = hermesUp(a.id) && (!gw || gw.state === 'connected');
      const busy = agentBusy(a, row);
      const selected = sel === `${a.id}:${sig?.id}` || sel === `${a.id}:`;
      const last = row?.last_at || sig?.last_activity_at || sig?.started_at;
      const unread = reads.unread(row) && !selected;
      const lm = row?.last_message;
      const preview = lm ? `${lm.role === 'user' ? 'You: ' : ''}${lm.text}` : row?.title || sig?.title || (sig ? (sig.message_count ? `${sig.message_count} messages` : 'New conversation') : 'No conversation yet. Say hello.');
      const card = el('a', { id: `live-agent-${a.id}`, class: `agent-card ${selected ? 'selected' : ''} ${unread ? 'unread' : ''}`, href: `#/chats/${a.id}`, title: `${a.label}: main conversation${unread ? ' · new activity' : ''}` },
        el('div', { class: 'lead' }, (() => { const av = avatarFor(a.id, a.label); av.append(el('span', { class: `dot ${busy ? 'accent pulse' : online ? 'green' : 'amber'}`, title: busy ? 'working' : online ? 'online' : 'offline' })); return av; })()),
        el('div', { class: 'name' }, a.label, sig ? el('span', { class: 'plat', title: platformLabel(sig.source) }, icon('bubble')) : null, unread ? el('span', { class: 'unread', 'aria-label': 'new activity' }) : null),
        el('div', { class: 'when', text: timeShort(last) }),
        el('div', { class: 'sub', text: preview }), talkButton(a.id, { small: true, label: 'Live' }));
      group.append(card);
      const k = row && kids.get(`${row.profile}:${row.id}`);
      if (k) group.append(subTree(row, k, sel));
    }
  }
  body.append(el('div', { class: 'agent-group-end', 'data-key': 'live-agents-end' }));
}

function agentBusy(a, row) {
  return !!(row?.turn_running || state.status?.watches?.[`${a.id}:${a.chat?.id}`]?.running);
}

function sessionItem(s, sel) {
  const key = prefKey(s);
  const pinnedNow = !!state.prefs.pins[key];
  const archivedNow = !!state.prefs.archived[key] || !!s.archived; // s.archived: in Hermes itself
  const title = s.title || s.preview || (s.chat_pinned ? 'Main conversation' : s.message_count ? 'Untitled session' : 'Empty session');
  const a = el('a', { class: `item ${sel === `${s.profile}:${s.id}` ? 'selected' : ''}`, href: `#/chats/${s.profile}/${encodeURIComponent(s.id)}`, title: `${title}\n${s.id}` },
    el('span', { class: 'lead' }, el('span', { class: `dot ${sessionDot(s)}` })),
    el('span', { class: 't', text: title }),
    el('span', { class: 'when', text: timeShort(s.last_at) }),
    el('span', { class: 'meta' },
      el('span', { class: `tag ${s.chat_platform ? 'chatapp' : s.source === 'cron' ? 'cron' : ''}`, text: (platformLabel(s.source)).toLowerCase() }),
      filters.profile === 'all' ? el('span', { class: 'tag', text: profLabel(s.profile).toLowerCase() }) : null,
      s.chat_pinned ? el('span', { class: 'tag accent', text: 'live chat' }) : null,
      s.cron_job ? el('span', { class: 'ell', title: 'A run of this scheduled job', text: `run of ${s.cron_job.name}` }) : null,
      s.source === 'subagent' && s.parent_session_id ? el('span', { class: 'ell', title: 'This is a sub-agent; its parent conversation is shown in the header when opened',
        text: `↳ of ${(listData?.sessions || []).find(p => p.profile === s.profile && p.id === s.parent_session_id)?.title || 'parent conversation'}` }) : null,
      el('span', { class: 'ell', text: `${num(s.message_count || 0)} msgs${s.model ? ' · ' + s.model : ''}` })),
    el('span', { class: 'hover-actions' },
      actBtn(pinnedNow ? 'Unpin' : 'Pin', 'pin', () => setPref('pins', key, !pinnedNow), pinnedNow),
      actBtn(archivedNow ? 'Unarchive' : 'Archive', archivedNow ? 'restore' : 'archive', () => (s.archived ? unarchive(s) : setPref('archived', key, !archivedNow)))));
  return a;
}

/** Brings a chat back that is archived in Hermes (by the daily sweep, or anywhere else). */
async function unarchive(s) {
  try {
    await api('/api/hermes/session/unarchive', { body: { profile: s.profile, id: s.id } });
    if (state.prefs.archived[prefKey(s)]) await setPref('archived', prefKey(s), false);
    s.archived = 0;
    const row = listData?.sessions.find(x => x.profile === s.profile && x.id === s.id);
    if (row) row.archived = 0;
    toast('Brought back', 'ok');
    drawList();
    return true;
  } catch (e) { toast(e.message, 'err'); return false; }
}

function subTree(parent, children, sel) {
  const key = `chats.subs.${parent.profile}:${parent.id}`;
  const showHidden = storage.get(`${key}.hidden`, false);
  const visible = children.filter(c => showHidden || !state.prefs.hidden?.[prefKey(c)]);
  const hiddenCount = children.length - children.filter(c => !state.prefs.hidden?.[prefKey(c)]).length;
  const live = children.filter(c => !c.ended_at).length;
  const selectedInside = children.some(c => sel === `${c.profile}:${c.id}`);
  const open = storage.get(key, false) || selectedInside;
  const wrap = el('div');
  const t = el('button', { class: 'btn ghost sm sub-toggle', type: 'button' }, icon(open ? 'chevDown' : 'chev'),
    `${children.length} sub-agent${children.length > 1 ? 's' : ''}`, live ? el('span', { class: 'tag running', text: `${live} running` }) : null,
    hiddenCount ? el('span', { class: 'faint', text: `· ${hiddenCount} hidden` }) : null);
  t.addEventListener('click', () => { storage.set(key, !open); drawList(); });
  wrap.append(t);
  if (open) {
    const list = el('div', { class: 'sub-list' });
    for (const c of visible.sort((a, b) => (b.last_at || 0) - (a.last_at || 0))) {
      const hidden = !!state.prefs.hidden?.[prefKey(c)];
      const title = (c.title || 'Sub-agent').replace(/^Subagent:\s*/, '').replace(/^(NAME|[A-Z]+-ROLE):\s*/i, '');
      list.append(el('a', { class: `item ${sel === `${c.profile}:${c.id}` ? 'selected' : ''}`, href: `#/chats/${c.profile}/${encodeURIComponent(c.id)}`, title },
        el('span', { class: 'lead' }, el('span', { class: `dot ${!c.ended_at ? 'green pulse' : hidden ? 'grey' : 'grey'}` })),
        el('span', { class: 't', text: title }),
        el('span', { class: 'when', text: timeShort(c.last_at) }),
        el('span', { class: 'meta' }, el('span', { class: 'tag', text: !c.ended_at ? 'running' : (c.end_reason || 'ended').replace(/_/g, ' ') }), el('span', { class: 'ell', text: `${num(c.message_count || 0)} msgs${c.model ? ' · ' + c.model : ''}` })),
        c.ended_at ? el('span', { class: 'hover-actions' }, actBtn(hidden ? 'Unhide' : 'Hide', hidden ? 'eye' : 'archive', () => setPref('hidden', prefKey(c), !hidden))) : null));
    }
    if (hiddenCount) {
      const h = el('button', { class: 'btn ghost sm', type: 'button' }, showHidden ? 'Hide hidden' : `Show ${hiddenCount} hidden`);
      h.addEventListener('click', () => { storage.set(`${key}.hidden`, !showHidden); drawList(); });
      list.append(h);
    }
    wrap.append(list);
  }
  return wrap;
}

function actBtn(label, ic, fn, on = false) {
  const b = el('button', { class: `icon-btn sm ${on ? 'on' : ''}`, title: label, 'aria-label': label, type: 'button' }, icon(ic));
  b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); fn(); });
  return b;
}

function selectedKey() {
  const [p, sid] = state.route.parts;
  if (!p) return null;
  if (sid) return `${p}:${sid}`;
  const a = (state.boot?.agents || []).find(x => x.id === p);
  return `${p}:${a?.chat?.id || ''}`;
}

function markSelected() {
  if (!listRoot) return;
  drawList();
}

// ============================================================================ main pane
let current = null;

export function renderMain(main, route) {
  const [profile, sidRaw] = route.parts;
  if (!profile) {
    current?.destroy(); current = null;
    const agents = state.boot?.agents || [];
    clear(main).append(emptyState('chat', 'Pick a conversation',
      'Each agent’s main conversation is at the top of the list. When it belongs to a chat app, what you send here goes into that same conversation.',
      el('div', { class: 'row', style: { marginTop: '8px' } }, ...agents.map(a => { const b = el('button', { class: 'btn', type: 'button' }, icon('bubble'), a.label); b.addEventListener('click', () => go(`#/chats/${a.id}`)); return b; }))));
    markSelected();
    return;
  }
  storage.set('last.chats', location.hash);
  let sid = sidRaw;
  let pinnedChat = false;
  if (!sid) {
    const a = (state.boot?.agents || []).find(x => x.id === profile);
    sid = a?.chat?.id;
    pinnedChat = true;
    if (!sid) {
      current?.destroy(); current = null;
      const start = el('button', { class: 'btn primary', type: 'button' }, icon('chat'), 'Start a conversation'); start.addEventListener('click', () => newChat(profile));
      clear(main).append(emptyState('bubble', `No conversation with ${profLabel(profile)} yet`, 'Start one here, or message this agent in its chat app and it appears here by itself.',
        el('div', { class: 'row', style: { marginTop: '8px' } }, start, talkButton(profile))));
      markSelected();
      return;
    }
  }
  if (current && current.profile === profile && current.sid === sid && main.contains(current.root)) { markSelected(); return; }
  current?.destroy();
  current = new ChatView(main, profile, sid, pinnedChat);
  markSelected();
}

// ---------------------------------------------------------------------------- media helpers
// Attachments come from the server as opaque items {i, kind, name, fetchable}: Hermes' path notes are stripped
// server-side and files are fetched by (session, row id, index), so no file path ever reaches the browser.
const AUDIO_KINDS = new Set(['audio', 'voice']);
function mediaSrc(profile, sid, rowId, m) {
  return `/api/media/row?profile=${encodeURIComponent(profile)}&session=${encodeURIComponent(sid)}&id=${rowId}&i=${m.i}`;
}
function mediaNode(profile, sid, rowId, m, transcript) {
  if (m.kind === 'document') return el('span', { class: 'attach-chip doc', title: m.name || 'Document' }, icon('file'), el('span', { class: 'nm', text: m.name || 'Document' }));
  if (!m.fetchable || rowId === undefined || rowId === null) return el('span', { class: 'attach-chip' }, icon(m.kind === 'image' ? 'image' : AUDIO_KINDS.has(m.kind) ? 'mic' : 'file'), m.kind === 'image' ? 'Image' : m.name || 'Attachment');
  const src = mediaSrc(profile, sid, rowId, m);
  if (m.kind === 'image') {
    const img = el('img', { class: 'thumb', src, alt: m.name || 'image', loading: 'lazy' });
    img.addEventListener('error', () => img.parentElement?.replaceWith(el('span', { class: 'attach-chip' }, icon('image'), 'Image no longer on the server')));
    return el('a', { href: src, target: '_blank', rel: 'noopener', title: m.name || 'image' }, img);
  }
  if (AUDIO_KINDS.has(m.kind)) {
    return voiceNote({ src, label: 'Voice note', transcript,
      onMissing: 'Voice note no longer on the server (Hermes clears received audio after about a day)' });
  }
  return el('a', { class: 'attach-chip', href: src, target: '_blank', rel: 'noopener' }, icon('file'), m.name || 'Attachment');
}
const normText = (t) => String(t || '').replace(/\s+/g, ' ').trim();

// Documents (spreadsheets, PDFs, Office, text) are saved server-side by /api/chat/document and reach the agent as a
// note line in the message text (the gateway admits only image attachments). Keep in sync with server/documents.py.
const DOC_EXTS = ['.xlsx', '.xlsm', '.xls', '.csv', '.tsv', '.ods', '.pdf', '.docx', '.pptx', '.txt', '.md', '.json'];
const DOC_MAX = 25 * 1024 * 1024;
const IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];
const fileExt = (n) => { const m = /\.[^.]+$/.exec(String(n || '')); return m ? m[0].toLowerCase() : ''; };
const isDocFile = (f) => DOC_EXTS.includes(fileExt(f.name));
const isImageFile = (f) => IMAGE_TYPES.includes(f.type) || (f.type.startsWith('image/') && !isDocFile(f));
const fmtSize = (b) => (b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : b >= 1024 ? `${Math.round(b / 1024)} KB` : `${b} B`);

// ---------------------------------------------------------------------------- tools
function toolLabel(name, args) {
  let parsed = null;
  try { parsed = typeof args === 'string' ? JSON.parse(args) : args; } catch { parsed = null; }
  if (parsed && typeof parsed === 'object') {
    for (const k of ['command', 'cmd', 'path', 'file_path', 'query', 'url', 'pattern', 'name', 'prompt', 'goal', 'action', 'text']) {
      if (typeof parsed[k] === 'string' && parsed[k]) return parsed[k].split('\n')[0].slice(0, 160);
    }
  }
  return typeof args === 'string' ? args.replace(/\s+/g, ' ').slice(0, 120) : '';
}

const openState = new Set();
function foldable(cls, key, summaryChildren, bodyFn) {
  const d = el('details', { class: cls });
  if (key && openState.has(key)) d.open = true;
  const sum = el('summary', null, icon('chev', 'chev'), ...summaryChildren);
  d.append(sum);
  let filled = false;
  const fill = () => { if (!filled) { filled = true; d.append(bodyFn()); } };
  if (d.open) fill();
  d.addEventListener('toggle', () => { if (d.open) { fill(); key && openState.add(key); } else key && openState.delete(key); });
  return d;
}

function outputBlock(text, truncated) {
  const LIMIT = 4000;
  const long = text.length > LIMIT;
  const pre = el('pre', { class: 'out wrap' });
  pre.textContent = long ? text.slice(0, LIMIT) : text;
  const wrap = el('div', { class: 'stack', style: { gap: '4px' } }, pre);
  if (long || truncated) {
    const note = el('div', { class: 'trunc-note' }, `${long ? `Showing ${LIMIT.toLocaleString()} of ${text.length.toLocaleString()} characters` : 'Output was truncated by the server'}`);
    if (long) {
      const more = el('button', { class: 'btn ghost sm', type: 'button' }, 'Show all');
      more.addEventListener('click', () => { pre.textContent = text; more.remove(); });
      note.append(more);
    }
    note.append(copyButton(() => text));
    wrap.append(note);
  }
  return wrap;
}

function toolNode(call, result, opts = {}) {
  const running = opts.running;
  const failed = result && /"(error|exit_code)":\s*("|[1-9])/.test(result.text?.slice(0, 400) || '') && /error/i.test(result.text?.slice(0, 200) || '');
  return foldable(`tool ${failed ? 'err' : ''}`, call.id ? `tool:${call.id}` : null,
    [running ? el('span', { class: 'spinner' }) : icon('tool'), el('span', { class: 'tname', text: call.name || 'tool' }), el('span', { class: 'targ', text: toolLabel(call.name, call.args) })],
    () => el('div', { class: 'tbody' },
      call.args ? el('div', { class: 'label', text: 'Input' }) : null, call.args ? outputBlock(call.args) : null,
      result ? el('div', { class: 'label', text: 'Output' }) : null, result ? outputBlock(result.text || '', result.truncated) : running ? el('div', { class: 'faint', text: 'Running…' }) : null));
}

// ---------------------------------------------------------------------------- chat view
class ChatView {
  constructor(main, profile, sid, pinnedChat, opts = {}) {
    this.main = main; this.profile = profile; this.sid = sid; this.pinnedChat = pinnedChat;
    this.opts = { backHash: '#/chats', ...opts };
    this.rows = []; this.meta = null; this.watches = {}; this.hasMore = false;
    this.stream = null; // {text, tools: Map, complete, startedAt}
    this.optimistic = []; // [{text, at, state}]
    this.attachments = [];
    this.allowDetachedSend = false;
    this.liveSubs = new Map(); this.subCount = 0; this.subRunning = 0; this.subs = [];
    this.unsubs = [];
    this.root = el('div', { class: 'chat' });
    clear(main).append(this.root);
    this.build();
    this.load();
  }

  destroy() {
    // A reply that was read to its end, but whose stored row is not here yet.
    if (this.stream?.complete) this.markRead(Date.now() / 1000);
    this.gone = true;
    this.call?.end();
    this.unDrop?.();
    this.unsubs.forEach(u => u()); this.unsubs = [];
    live.unwatch(this.profile, this.sid);
    cancelAnimationFrame(this.renderTimer);
    this.ro?.disconnect();
    autoPlayer.dropFor(`${this.profile}:${this.sid}`);
    clearInterval(this.childPoll); clearTimeout(this.subTimer);
    this.drawer?.remove();
    this.unOwnerInput?.();
  }

  build() {
    const label = profLabel(this.profile);
    const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
    back.addEventListener('click', () => go(this.opts.backHash));
    this.titleEl = el('h1', { text: this.pinnedChat ? `${label}` : 'Loading…' });
    this.subEl = el('div', { class: 'subline' });
    this.actionsEl = el('div', { class: 'actions' });
    this.head = el('div', { class: 'pane-head' }, back, avatarFor(this.profile, label), el('div', { class: 'titles' }, this.titleEl, this.subEl), this.actionsEl);
    this.inner = el('div', { class: 'thread-inner' }, el('div', { class: 'skel skel-line', style: { width: '40%' } }), el('div', { class: 'skel skel-line', style: { width: '70%' } }), el('div', { class: 'skel skel-line', style: { width: '55%' } }));
    this.thread = el('div', { class: 'thread', role: 'log', 'aria-live': 'polite' }, this.inner);
    this.thread.addEventListener('scroll', () => this.onScroll());
    this.atBottom = true;
    // Keep the newest message in view while content or the composer changes size.
    this.ro = new ResizeObserver(() => { if (this.atBottom) this.thread.scrollTop = this.thread.scrollHeight; });
    this.ro.observe(this.thread); this.ro.observe(this.inner);
    this.jump = el('button', { class: 'btn sm jump-latest', type: 'button', style: { display: 'none' } }, icon('chevDown'), 'Latest');
    this.jump.addEventListener('click', () => this.scrollToBottom(true));
    this.footer = el('div', { class: 'composer-wrap' });
    this.root.append(this.head, el('div', { style: { position: 'relative', flex: '1', minHeight: '0', display: 'flex', flexDirection: 'column' } }, this.thread, this.jump), this.footer);

    this.unsubs.push(on('ws:watch', (m) => {
      const k = this.sidOf(m);
      // The thread too: the pending list decides which bubbles show there (a queued row leaving the queue).
      if (k) { this.watches[k] = { ...m, _sid: k }; this.renderFooter(); this.renderHead(); this.scheduleRender(); }
    }));
    this.unsubs.push(on('ws:event', (m) => { if (this.mine(m)) this.onEvent(m); }));
    this.unsubs.push(on('ws:rows', (m) => { const k = this.sidOf(m); if (k) this.addRows(m.rows, k); }));
    this.unsubs.push(on('ws:voice', (m) => {
      if (!this.mine(m)) return;
      const row = this.rows.find(r => r.id === m.row_id) || [...this.rows].reverse().find(r => r.kind === 'assistant' && r.text);
      if (row) { row.voice = m.voice; this.renderThread(false); }
      // Auto-play: only a live agent reply, only in the conversation on screen, only while the page is visible.
      if (m.voice?.kind === 'out' && !liveCallActive() && this.root.isConnected && document.visibilityState === 'visible') {
        autoPlayer.enqueue({ src: `/api/voice/file/${m.voice.id}`, label: `${profLabel(this.profile)} · voice reply`, key: `${this.profile}:${this.sid}` });
      }
    }));
    this.unsubs.push(on('ws:gateway', () => this.renderFooter()));
    this.unsubs.push(on('live', (m) => { if (m.connected) { this.catchUp(); this.refreshSubagents(true); } this.renderFooter(); }));
    const again = () => { if (document.visibilityState === 'visible' && this.meta) { this.markRead(); this.catchUp(); this.refreshSubagents(true); } };
    document.addEventListener('visibilitychange', again);
    this.unsubs.push(() => document.removeEventListener('visibilitychange', again));
    this.unsubs.push(on('boot', () => this.renderHead()));
  }

  /** What is on the screen is read, here and on every other device. */
  markRead(at) {
    if (this.gone || !this.meta || document.visibilityState !== 'visible') return;
    if ((state.boot?.agents || []).find(a => a.id === this.profile)?.chat?.id !== this.sid) return;
    if (reads.mark(this.profile, this.sid, at || this.rows.reduce((m, r) => Math.max(m, r.ts || 0), 0))) drawList();
  }

  get sids() { return [this.sid]; }
  sidOf(m) {
    if (m.profile !== this.profile) return null;
    for (const s of this.sids) if (m.session_id === s || m.root_id === s || m.requested_id === s) return s;
    return null;
  }
  mine(m) { return !!this.sidOf(m); }
  /** Combined live state: the target session's attachment plus running/pending/prompts of every watched session. */
  get watch() {
    const t = this.watches[this.sid];
    if (!t) return null;
    const all = Object.values(this.watches);
    return { ...t, running: all.some(w => w.running),
      pending: all.flatMap(w => (w.pending || []).map(p => ({ ...p, _sid: w._sid }))),
      prompts: all.flatMap(w => (w.prompts || []).map(p => ({ ...p, _sid: w._sid }))) };
  }

  async load() {
    try {
      const [meta, msgs] = await Promise.all([
        api(`/api/hermes/session?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(this.sid)}`),
        api(`/api/hermes/messages?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(this.sid)}&limit=160`),
      ]);
      this.meta = meta; this.rows = msgs.rows.map(r => ({ ...r, _sid: this.sid })); this.hasMore = msgs.has_more;
    } catch (e) {
      clear(this.inner).append(emptyState('alert', 'Couldn’t open this session', e.message));
      this.titleEl.textContent = 'Session unavailable';
      return;
    }
    this.renderHead();
    this.renderThread(true);
    this.renderFooter();
    if (this.gone) return;
    this.markRead();
    this.refreshSubagents(true);
    if (this.meta.source === 'subagent' && !this.meta.ended_at) this.childPoll = setInterval(() => this.followChild(), 4000);
    if (this.canAttach()) live.watch(this.profile, this.sid, this.lastIdOf(this.sid) || 1);
  }

  /** An open sub-agent: its messages, and whether it is still at work. */
  async followChild() {
    await this.catchUp();
    try {
      const meta = await api(`/api/hermes/session?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(this.sid)}`);
      if (this.gone) return;
      this.meta = meta;
    } catch { return; } // the next round
    if (this.meta.ended_at) clearInterval(this.childPoll);
    this.renderHead(); this.renderThread(false); this.renderFooter();
  }

  lastIdOf(sid) { let m = 0; for (const r of this.rows) if (r._sid === sid && r.id > m) m = r.id; return m; }

  async catchUp() {
    if (!this.meta) return;
    for (const sid of this.sids) {
      try {
        const msgs = await api(`/api/hermes/messages?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(sid)}&after_id=${this.lastIdOf(sid)}&limit=500`);
        this.addRows(msgs.rows, sid);
      } catch { /* next poll */ }
    }
  }

  canAttach() { return !!this.meta && !this.meta.ended_at && this.meta.can_send; }

  sendBlockReason() {
    const m = this.meta;
    if (!m) return 'Loading…';
    if (m.ended_at) return `This session ended${m.end_reason ? ` (${m.end_reason.replace(/_/g, ' ')})` : ''}. It’s read-only.`;
    if (!m.can_send) return m.chat_platform && platformLabel(m.source) === 'App' ? 'This conversation is read-only here.' : `${platformLabel(m.source)}${m.chat_platform ? ' group' : ''} sessions are read-only here.`;
    if (m.chat_platform && !m.routed && !this.allowDetachedSend) return 'detached';
    if (!hermesUp(this.profile)) {
      const far = state.boot?.profiles?.find(p => p.id === this.profile)?.server;
      return far ? `${far.name} is not connected right now.` : 'The bridge to the Hermes gateway is reconnecting…';
    }
    if (this.watch?.error) return `The gateway refused to attach: ${this.watch.error.message || this.watch.error.reason}`;
    if (!this.watch?.attached) return 'Attaching to the live conversation…';
    return null;
  }

  // ---------------------------------------------------------------- head
  renderHead() {
    const m = this.meta;
    if (!m) return;
    const headSig = JSON.stringify([m.title, m.source, m.main, m.routed, m.ended_at, m.end_reason, m.parent, m.subagent?.goal, !!this.watch?.running,
      this.subCount, this.subRunning, state.boot?.allow_writes]);
    if (headSig === this._headSig) return; // nothing visible changed: keep the header DOM as is
    this._headSig = headSig;
    const label = profLabel(this.profile);
    const isChat = !!m.chat_platform, plat = platformLabel(m.source);
    const saGoal = m.source === 'subagent' ? (m.subagent?.goal || '').split('\n')[0].replace(/^(Read-only job:|CONTEXT:|NAME:|[A-Z]+-ROLE:)\s*/i, '') : '';
    this.titleEl.textContent = isChat && m.main ? `${label}` : saGoal ? `Sub-agent · ${saGoal.slice(0, 90)}` : (m.title || `${label} · ${platformLabel(m.source)} session`);
    clear(this.subEl);
    if (isChat) {
      this.subEl.append(el('span', { class: 'tag chatapp' }, icon('bubble'), plat.toLowerCase()));
      const own = plat === 'App'; // the app's own conversations are not another app's
      const where = own ? (m.main ? '' : m.routed ? 'Another open conversation' : 'Earlier conversation (no longer the active one)')
        : m.main ? `Same live conversation as your ${plat} chat` : m.chat_type !== 'dm' ? `${plat} group (read-only here)` : m.routed ? `Another open ${plat} chat` : `Earlier ${plat} conversation (no longer the active chat)`;
      if (where) this.subEl.append(el('span', { text: where }));
    } else {
      this.subEl.append(el('span', { class: `tag ${m.source === 'cron' ? 'cron' : ''}`, text: (platformLabel(m.source)).toLowerCase() }));
      if (m.source === 'cron' && m.cron_job) {
        this.subEl.append(el('span', { class: 'parent-label' }, 'Run of ', el('a', { href: `#/cron/job/${m.cron_job.profile}/${encodeURIComponent(m.cron_job.id)}`, text: m.cron_job.name })));
      }
      if (m.source === 'subagent' && m.parent) {
        this.subEl.append(el('span', { class: 'parent-label' }, 'Parent: ', m.parent.exists
          ? el('a', { href: `#/chats/${this.profile}/${encodeURIComponent(m.parent.id)}`, text: m.parent.title || m.parent.id })
          : el('span', { class: 'faint', text: `${m.parent.id} (deleted)` })));
      }
    }
    if (isChat && m.main && m.title) this.subEl.append(el('span', { class: 'hide-sm faint', text: `· ${m.title}` }));
    const running = this.watch?.running;
    this.subEl.append(el('span', { class: 'hide-sm' }, el('span', { class: `dot ${running ? 'accent pulse' : m.ended_at ? 'grey' : 'green'}`, style: { marginRight: '5px', verticalAlign: '0' } }), running ? 'working' : m.ended_at ? 'ended' : 'idle'));
    clear(this.actionsEl);
    const idTag = el('span', { class: 'tag mono hide-sm', title: 'Hermes session id', text: this.sid.length > 26 ? this.sid.slice(0, 24) + '…' : this.sid });
    this.actionsEl.append(el('span', { class: 'row hide-sm', style: { gap: '2px' } }, idTag, copyButton(() => this.sid, 'icon-btn sm', 'Copy session id')));
    const info = el('button', { class: 'icon-btn', type: 'button', title: 'Session details', 'aria-label': 'Session details' }, icon('info'));
    info.addEventListener('click', () => this.showInfo());
    const subs = el('button', { class: 'btn ghost sm', type: 'button', title: 'Sub-agents of this conversation' }, icon('layers'), el('span', { class: 'hide-sm', text: 'Sub-agents' }));
    if (this.subCount) subs.append(el('span', { class: `tag ${this.subRunning ? 'running' : ''}`, text: this.subRunning ? `${this.subRunning} running` : String(this.subCount) }));
    subs.addEventListener('click', () => this.openSubagents());
    if (m.source !== 'subagent') this.actionsEl.append(subs);
    const ren = el('button', { class: 'icon-btn', type: 'button', title: 'Rename', 'aria-label': 'Rename session' }, icon('edit'));
    ren.addEventListener('click', () => this.renameSession());
    const del = el('button', { class: 'icon-btn', type: 'button', title: 'Delete', 'aria-label': 'Delete session' }, icon('trash'));
    del.addEventListener('click', () => this.deleteSession());
    if (state.boot?.allow_writes) this.actionsEl.append(ren, del);
    const refresh = el('button', { class: 'icon-btn', type: 'button', title: 'Reload', 'aria-label': 'Reload' }, icon('refresh'));
    refresh.addEventListener('click', () => {
      this.destroy();
      const v = new ChatView(this.main, this.profile, this.sid, this.pinnedChat, this.opts);
      if (this.opts.onReplace) this.opts.onReplace(v); else current = v;
    });
    this.actionsEl.append(refresh, info);
  }

  async adminInfo() {
    try { return await api(`/api/hermes/session/admin?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(this.sid)}`); }
    catch (e) { toast(e.message, 'err'); return null; }
  }

  async renameSession() {
    const info = await this.adminInfo();
    if (!info) return;
    if (!info.allowed) { await confirmDialog({ title: 'Can’t rename this session', body: info.reason, confirmLabel: 'OK', iconName: 'alert' }); return; }
    const v = await promptDialog({ title: 'Rename session', confirmLabel: 'Review', fields: [{ name: 'title', label: 'Title', value: info.title || '' }] });
    if (!v || !v.title.trim() || v.title.trim() === info.title) return;
    const ok = await confirmDialog({ title: 'Rename this session?', body: `“${info.title || this.sid}” → “${v.title.trim()}”. Hermes saves the new title.`, confirmLabel: 'Rename', iconName: 'edit' });
    if (!ok) return;
    try { await api('/api/hermes/session/rename', { body: { profile: this.profile, id: this.sid, title: v.title.trim(), confirm: true } }); toast('Renamed', 'ok'); this.meta.title = v.title.trim(); this._headSig = null; this.renderHead(); load(); this.opts.onChanged?.(); }
    catch (e) { toast(e.message, 'err'); }
  }

  async deleteSession() {
    const info = await this.adminInfo();
    if (!info) return;
    if (!info.allowed) { await confirmDialog({ title: 'Can’t delete this session', body: info.reason, confirmLabel: 'OK', iconName: 'alert' }); return; }
    const exp = el('input', { type: 'checkbox' });
    const body = el('div', { class: 'stack' },
      el('div', { class: 'kv' }, el('div', { class: 'k', text: 'Session' }), el('div', { class: 'v', text: info.title || info.id }),
        el('div', { class: 'k', text: 'Messages' }), el('div', { class: 'v', text: num(info.message_count || 0) }),
        el('div', { class: 'k', text: 'Platform' }), el('div', { class: 'v', text: info.source || '' })),
      info.children ? el('div', { class: 'banner warn' }, icon('alert'), el('div', { text: `Hermes also deletes this session’s ${info.children} sub-agent conversation${info.children > 1 ? 's' : ''}.` })) : null,
      el('p', { style: { margin: 0 }, text: 'Hermes permanently deletes the session and all its messages. This can’t be undone.' }),
      el('label', { class: 'row', style: { fontSize: '13px' } }, exp, 'Export first (JSONL saved in data/exports on the server)'));
    const typed = await confirmDialog({ title: 'Delete this session?', body, confirmLabel: 'Delete', danger: true, requireText: ['DELETE', info.title].filter(Boolean), iconName: 'trash' });
    if (!typed) return;
    try {
      const r = await api('/api/hermes/session/delete', { body: { profile: this.profile, id: this.sid, confirm: true, confirm_text: typed, export_first: exp.checked } });
      toast(`Deleted${r.children ? ` (with ${r.children_removed}/${r.children} sub-agents)` : ''}${r.exported ? ` · exported to ${r.exported.file}` : ''}`, 'ok');
      go(this.opts.backHash); load(); this.opts.onChanged?.();
    } catch (e) { toast(e.message, 'err'); }
  }

  showInfo() {
    const m = this.meta;
    const kv = el('div', { class: 'kv' });
    const add = (k, v) => kv.append(el('div', { class: 'k', text: k }), el('div', { class: 'v', text: v ?? '—' }));
    add('Profile', `${profLabel(this.profile)} (${this.profile})`);
    add('Session id', this.sid);
    add('Platform', `${m.source}${m.chat_type ? ' · ' + m.chat_type : ''}`);
    add('Gateway route', m.chat_platform ? (m.routed ? (platformLabel(m.source) === 'App' ? 'active conversation' : `active ${platformLabel(m.source)} conversation`) : `not routed (active: ${m.routed_session_id || 'none'})`) : 'local / n.a.');
    add('Attached', this.watch?.attached ? `yes (lineage root ${this.watch.session_id || this.sid})` : 'no');
    add('Model', m.model);
    add('Messages', num(m.message_count));
    add('Tool calls', num(m.tool_call_count));
    add('Started', fullStamp(m.started_at));
    add('Last activity', fullStamp(m.last_activity_at));
    if (m.ended_at) add('Ended', `${fullStamp(m.ended_at)} (${m.end_reason || 'ended'})`);
    add('Tokens in / out', `${num(m.input_tokens)} / ${num(m.output_tokens)}`);
    const body = el('div', { class: 'stack' }, kv);
    if (m.lineage?.length) {
      body.append(el('div', { class: 'section-title', text: 'Earlier parts of this conversation' }));
      for (const p of m.lineage) {
        const a = el('a', { href: `#/chats/${this.profile}/${encodeURIComponent(p.id)}`, class: 'nav-item' }, icon('restore'), el('span', { text: p.title || p.id }), el('span', { class: 'count', text: `${p.message_count} msgs · ${(p.end_reason || '').replace(/_/g, ' ')}` }));
        body.append(a);
      }
    }
    confirmDialog({ title: 'Session details', body, confirmLabel: 'Close', iconName: 'info' });
  }

  // ---------------------------------------------------------------- thread
  onScroll() {
    const t = this.thread;
    this.atBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 80;
    this.jump.style.display = this.atBottom ? 'none' : '';
  }
  scrollToBottom(smooth) {
    requestAnimationFrame(() => { this.thread.scrollTo({ top: this.thread.scrollHeight, behavior: smooth ? 'smooth' : 'auto' }); });
  }

  committedKeys() {
    const users = this.rows.filter(r => r.kind === 'user');
    const recent = users.slice(-40).map(r => ({ id: r.id, norm: normText(r.text) })).filter(u => u.norm);
    return { subs: new Set(users.map(r => r.submission_id).filter(Boolean)), adms: new Set(users.map(r => r.admission_id).filter(Boolean)),
      texts: new Set(recent.map(u => u.norm)), recent };
  }
  /** Is this optimistic bubble already a stored row? Ids first; text only while no id is known yet.
   *  Text only matches rows stored AFTER the bubble was sent (o.afterId): a steer carries no id, and the owner
   *  often repeats a text ("RATE 0"), which used to match the old row and drop the new bubble at once. Hermes
   *  stores the steers drained at one tool result as ONE row (texts joined by newlines), so a steered bubble
   *  is also settled by a newer row that contains its text. */
  isSettled(o, k) {
    if (o.submissionId && k.subs.has(o.submissionId)) return true;
    if (o.admissionId && k.adms.has(o.admissionId)) return true;
    if (o.submissionId || !o.text) return false;
    const t = normText(o.text);
    if (!t) return false;
    const after = Number.isFinite(o.afterId) ? o.afterId : -Infinity;
    return k.recent.some(u => u.id > after && (u.norm === t || (o.steered && ` ${u.norm} `.includes(` ${t} `))));
  }
  maxRowId() { let m = 0; for (const r of this.rows) if (r.id > m) m = r.id; return m; }

  addRows(rows, sid) {
    if (!rows || !rows.length) return;
    const known = new Set(this.rows.map(r => r.id));
    const fresh = rows.filter(r => !known.has(r.id)).map(r => ({ ...r, _sid: r._sid || sid || this.sid }));
    if (!fresh.length) return;
    this.rows.push(...fresh);
    this.rows.sort((a, b) => a.id - b.id);
    // Settle optimistic/streamed items that are now committed.
    for (const r of fresh) {
      if (r.kind === 'user') { const k = this.committedKeys(); this.optimistic = this.optimistic.filter(o => !this.isSettled(o, k)); }
      if (r.kind === 'assistant' && r.text && this.stream && (this.stream.complete || (this.stream.text && r.text.startsWith(this.stream.text.slice(0, 40))))) {
        if (this.stream.complete) this.stream = null; else this.stream.text = '';
      }
    }
    if (this.meta) this.meta.message_count = Math.max(this.meta.message_count || 0, this.rows.length);
    this.markRead();
    this.renderThread(false);
  }

  async loadEarlier(btn) {
    btn.disabled = true;
    const first = this.rows[0]?.id;
    try {
      const msgs = await api(`/api/hermes/messages?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(this.sid)}&before_id=${first}&limit=200`);
      const prevH = this.thread.scrollHeight;
      this.rows = [...msgs.rows.map(r => ({ ...r, _sid: this.sid })), ...this.rows];
      this.hasMore = msgs.has_more;
      this.renderThread(false, true);
      this.thread.scrollTop = this.thread.scrollHeight - prevH;
    } catch (e) { toast(e.message, 'err'); btn.disabled = false; }
  }

  scheduleRender() {
    // Batch live updates to one render per animation frame.
    if (this.renderQueued) return;
    this.renderQueued = true;
    this.renderTimer = requestAnimationFrame(() => { this.renderQueued = false; if (this.root.isConnected) this.renderThread(false); });
  }

  renderThread(initial, keepScroll) {
    // Keyed, incremental: unchanged blocks keep their DOM nodes (no flicker, players/expanded details/selection
    // survive); only new or changed blocks are rendered; the streaming reply is patched in place.
    const stick = initial || this.atBottom;
    const m = this.meta;
    const items = [];
    if (this.hasMore) {
      items.push({ key: 'more', sig: 'more', render: () => {
        const b = el('button', { class: 'btn sm load-earlier', type: 'button' }, icon('chevDown'), 'Load earlier messages');
        b.addEventListener('click', () => this.loadEarlier(b));
        return b;
      } });
    } else if (m?.lineage?.length) {
      const p = m.lineage[0];
      items.push({ key: 'lineage', sig: p.id, render: () => {
        const why = p.end_reason === 'compression' ? 'Earlier messages were compressed into the previous part' : 'This conversation was reset; the previous one is still available';
        const a = el('a', { class: 'btn sm load-earlier', href: `#/chats/${this.profile}/${encodeURIComponent(p.id)}` }, icon('restore'), 'Open previous conversation');
        return el('div', { class: 'stack', style: { alignItems: 'center', gap: '6px', margin: '4px 0 12px' } }, el('div', { class: 'faint', style: { fontSize: '12px' }, text: why }), a);
      } });
    }
    if (m && m.source === 'subagent') {
      const info = m.subagent || {};
      items.push({ key: 'sa', sig: JSON.stringify([info.status, info.summary, info.error, info.goal]), render: () => subagentCard(this.profile, m.parent_session_id, { ...info, session_id: this.sid }, () => this.load(), null, true) });
    }
    if (m?.archived) {
      items.push({ key: 'archived', sig: this.sid, render: () => el('div', { class: 'banner warn', style: { margin: '0 0 12px' } }, icon('archive'),
        el('div', { style: { flex: 1 } }, 'This chat is archived.'),
        (() => { const b = el('button', { class: 'btn sm', type: 'button' }, 'Unarchive'); b.addEventListener('click', async () => { if (await unarchive({ profile: this.profile, id: this.sid })) this.load(); }); return b; })()) });
    }
    if (m && m.chat_platform && m.chat_type === 'dm' && !m.routed && m.routed_session_id) {
      items.push({ key: 'detached', sig: m.routed_session_id, render: () => el('div', { class: 'banner warn', style: { margin: '0 0 12px' } }, icon('alert'),
        el('div', null, platformLabel(m.source) === 'App' ? 'This is an earlier conversation. It now continues in ' : `This is an earlier ${platformLabel(m.source)} conversation. That chat now continues in `, el('a', { href: `#/chats/${this.profile}/${encodeURIComponent(m.routed_session_id)}`, text: 'the current conversation' }), '.')) });
    }
    if (!this.rows.length && !this.stream && !this.optimistic.length) {
      items.push({ key: 'empty', sig: m?.source || '', render: () => emptyState('chat', 'No messages yet', m?.chat_platform && platformLabel(m.source) !== 'App' ? `Say something. It goes into the same conversation as your ${platformLabel(m.source)} chat, and the reply arrives on both.` : m?.can_send ? 'Say something, or tap Live to talk.' : 'This session has no messages.') });
    }
    let prevTs = null;
    for (const t of groupTurns(this.rows)) {
      if (!prevTs || !sameDay(prevTs, t.ts)) { const label = dateLong(t.ts); items.push({ key: `day:${label}`, sig: label, render: () => el('div', { class: 'day-sep', text: label }) }); }
      prevTs = t.ts || prevTs;
      items.push({ key: `turn:${turnKey(t)}`, sig: turnSig(t), render: () => this.renderTurn(t) });
    }
    // live overlay: pending inbound (e.g. from a chat app), optimistic sends, streaming reply
    // One bubble per message: stored rows win; then our own optimistic bubbles; then pending inputs (e.g. from
    // a chat app) that are neither stored nor ours. Matching uses the submission id Hermes stores on the row and the
    // admission id from the receipt; text is only a fallback before an id is known.
    const k = this.committedKeys();
    const allPending = this.watch?.pending || [];
    const ours = (p) => this.optimistic.some(o => (o.submissionId && o.submissionId === p.input_id) || (o.admissionId && o.admissionId === p.admission_id) || (!o.submissionId && o.text && normText(o.text) === normText(p.text)));
    const pendingStored = (p) => (p.admission_id && k.adms.has(p.admission_id)) || (p.input_id && k.subs.has(p.input_id)) || (!p.input_id && normText(p.text) && k.texts.has(normText(p.text)));
    const pending = allPending.filter(p => p.status !== 'queued' && (p.text || p.media_count) && !pendingStored(p) && !ours(p));
    for (const p of pending) {
      const key = `pend:${p.admission_id || p.input_id || normText(p.text).slice(0, 60)}`;
      items.push({ key, sig: `${p.text}|${p.media_count || 0}|${p.mine}`, render: () => this.userBubble({ text: p.text, ts: null, via: p.mine ? 'web' : 'app', pendingMedia: p.media_count }, 'live') });
    }
    const inQueue = (o) => allPending.some(p => p.status === 'queued' && ((o.submissionId && o.submissionId === p.input_id) || (o.admissionId && o.admissionId === p.admission_id)));
    for (const o of this.optimistic) {
      if (this.isSettled(o, k) || inQueue(o)) continue;
      if (!o.key) o.key = `o${++optSeq}`;
      items.push({ key: `opt:${o.key}`, sig: `${o.state}|${o.text}|${o.localVoice || ''}|${(o.images || []).length}|${(o.docs || []).length}`,
        render: () => this.userBubble({ text: o.text, ts: o.at / 1000, localVoice: o.localVoice, localImages: o.images, localDocs: o.docs }, o.state) });
    }
    const s = this.stream;
    // A finished reply that is already a stored row must not also show as a stream (the stored row can land
    // before the stream's complete event, which then refilled the cleared stream and showed the reply twice).
    if (s && s.complete && this.streamIsStored()) this.stream = null;
    if (this.stream && (s.text || s.tools.size || !s.complete)) {
      items.push({ key: `stream:${s.startedAt}`, sig: `${s.text.length}|${s.thinking?.length || 0}|${s.complete}|${s.status || ''}|${this.streamToolSig()}`,
        render: () => { const n = this.buildStream(); this.patchStream(n); return n; }, update: (n) => this.patchStream(n) });
    }
    reconcile(this.inner, items, { animateNew: this.rendered === true && !initial });
    this.rendered = true;
    if (stick && !keepScroll) this.scrollToBottom(false);
  }

  /** Is the (completed) streamed reply already present as one of the last stored assistant rows? */
  streamIsStored() {
    const s = this.stream;
    const head = s && normText(s.text).slice(0, 40);
    if (!head) return false;
    const recent = this.rows.filter(r => r.kind === 'assistant' && r.text).slice(-4);
    return recent.some(r => normText(r.text).startsWith(head));
  }

  userBubble(r, mode) {
    let text = r.text || '';
    let media = r.media || [];
    const bubble = el('div', { class: `bubble ${mode === 'queued' || mode === 'sending' ? 'queued' : ''}` });
    const audio = media.filter(x => AUDIO_KINDS.has(x.kind));
    if (r.voice || r.localVoice) {
      // Web voice note: player + transcript instead of the raw note text.
      const src = r.voice ? `/api/voice/file/${r.voice.id}` : r.localVoice;
      const tr = r.voice?.transcript || unquoteTranscript(text) || (mode === 'sending' ? 'Transcribing…' : '');
      bubble.append(voiceNote({ src, label: 'Voice note · web', transcript: tr, duration: r.voice?.duration }));
      text = ''; media = media.filter(x => !audio.includes(x));
    } else if (audio.length) {
      // Received voice note: Hermes stored '"<transcript>"' + the clip path.
      const tr = unquoteTranscript(text);
      for (const a of audio) bubble.append(mediaNode(this.profile, this.sid, r.id, a, tr));
      text = ''; media = media.filter(x => !audio.includes(x));
    } else if (VOICE_MARKER_RE.test(text)) {
      bubble.append(voiceNote({ src: '', label: 'Voice note · web', transcript: unquoteTranscript(text), onMissing: 'Recording not stored here' }));
      text = '';
    }
    if (text && text !== '(image)') bubble.append(text);
    if (media.length) bubble.append(el('div', { class: 'media-row' }, media.map(x => mediaNode(this.profile, this.sid, r.id, x))));
    if (r.localImages?.length) bubble.append(el('div', { class: 'media-row' }, r.localImages.map(im => el('img', { class: 'thumb', src: im.src, alt: im.name }))));
    if (r.localDocs?.length) bubble.append(el('div', { class: 'media-row' }, r.localDocs.map(d => el('span', { class: 'attach-chip', title: d.name }, icon('file'), el('span', { class: 'nm', text: d.name })))));
    if (r.pendingMedia) bubble.append(el('div', { class: 'media-row' }, el('span', { class: 'attach-chip' }, icon('image'), `${r.pendingMedia} attachment${r.pendingMedia > 1 ? 's' : ''}`)));
    if (!bubble.childNodes.length) bubble.append(el('span', { class: 'faint', text: '(empty message)' }));
    const stamp = el('div', { class: 'stamp' });
    if (mode === 'sending') stamp.append(el('span', { class: 'spinner' }), 'Sending…');
    else if (mode === 'queued') stamp.append(icon('clock'), 'Queued');
    else if (mode === 'failed') stamp.append(el('span', { style: { color: 'var(--red)' }, text: 'Not sent' }));
    else if (mode === 'steered') stamp.append(el('span', { class: 'tag amber', title: 'Send now: put into the work the agent is doing right now. Hermes stores it after the next tool step.', text: 'steer' }),
      el('span', { class: 'via' }, icon('zap'), 'Sent into the current work'), el('span', { text: timeOfDay(r.ts) }));
    else if (mode === 'sent') stamp.append(el('span', { class: 'via', title: 'Sent from the web app' }, icon('chat'), 'web'), el('span', { text: timeOfDay(r.ts) }));
    else if (mode === 'live') stamp.append(el('span', { class: 'via' }, icon(r.via === 'web' ? 'chat' : 'bubble'), r.via === 'web' ? 'Sent from web' : 'Received'));
    else {
      if (r.steer) stamp.append(el('span', { class: 'tag amber', text: 'steer' }));
      // Origin tag (cheap): rows submitted through an app carry a submission id; the rest arrived in the chat app.
      if (this.meta?.chat_platform && platformLabel(this.meta.source) !== 'App') { const plat = platformLabel(this.meta.source); stamp.append(r.meta?.via_app ? el('span', { class: 'via', title: `Sent from an app (the reply also goes to ${plat})` }, icon('chat'), 'app') : el('span', { class: 'via', title: `Received on ${plat}` }, icon('bubble'), plat)); }
      stamp.append(el('span', { title: fullStamp(r.ts), text: timeOfDay(r.ts) }));
    }
    const tools = el('span', { class: 'tools-row' }, copyButton(() => r.text || ''));
    stamp.prepend(tools);
    return el('div', { class: 'msg user' }, el('div', { class: 'body', style: { display: 'flex', flexDirection: 'column', alignItems: 'flex-end' } }, bubble, stamp));
  }

  renderTurn(t) {
    if (t.kind === 'user') return this.userBubble(t.row, 'committed');
    if (t.kind === 'notice') {
      // Gateway/runtime scaffolding (e.g. a background process finished): a neutral, collapsed system note.
      const r = t.row;
      return el('div', { class: 'msg notice' }, el('div', { class: 'gutter' }), el('div', { class: 'body' },
        foldable('fold sys-note', `note:${r.id}`, [icon('info'), el('span', { text: r.title || 'System note' }), el('span', { class: 'faint', text: `· ${timeOfDay(r.ts)}` })],
          () => el('pre', { class: 'out wrap', style: { marginTop: '6px' }, text: (r.text || '').slice(0, 20000) || '(no details)' }))));
    }
    // assistant turn: ordered parts (text, tool groups)
    const body = el('div', { class: 'body' });
    const results = new Map(t.results.map(r => [r.tool_call_id, r]));
    // Activity between two pieces of visible text (thinking + tool calls) folds into one row.
    let toolBuf = [];
    const thinkNode = (a) => foldable('thinking', `th:${a.id}`, [icon('brain'), el('span', { text: 'Thinking' })], () => el('div', { class: 'tbody', text: a.text }));
    const flushTools = () => {
      if (!toolBuf.length) return;
      const steps = toolBuf; toolBuf = [];
      const calls = steps.filter(s => s.call).map(s => s.call);
      const thoughts = steps.filter(s => s.think).length;
      const renderStep = (s) => (s.call ? toolNode(s.call, results.get(s.call.id)) : thinkNode(s.think));
      if (steps.length === 1) { body.append(renderStep(steps[0])); return; }
      const names = [...new Set(calls.map(c => c.name))];
      const label = calls.length ? `Used ${calls.length} tool${calls.length > 1 ? 's' : ''}` : `Thought ${thoughts} times`;
      const extra = [calls.length && thoughts ? `${thoughts} thinking step${thoughts > 1 ? 's' : ''}` : null, names.slice(0, 3).join(', ') + (names.length > 3 ? '…' : '')].filter(Boolean).join(' · ');
      body.append(foldable('toolgroup', `grp:${steps[0].key}`, [icon(calls.length ? 'tool' : 'brain'), el('span', { text: label }), extra ? el('span', { class: 'faint', text: `· ${extra}` }) : null],
        () => el('div', { class: 'tools' }, steps.map(renderStep))));
    };
    let lastText = '';
    for (const r of t.parts) {
      if (r.reasoning) toolBuf.push({ think: { id: r.id, text: r.reasoning }, key: `th${r.id}` });
      if (r.text && r.text.trim()) {
        flushTools();
        if (r.voice) body.append(voiceNote({ src: `/api/voice/file/${r.voice.id}`, label: 'Voice reply' }));
        const text = r.text;
        lastText = text;
        body.append(el('div', { class: 'content' }, renderMarkdown(text)));
        if (r.media?.length) body.append(el('div', { class: 'media-row' }, r.media.map(x => mediaNode(this.profile, this.sid, r.id, x))));
      }
      for (const c of r.tool_calls || []) toolBuf.push({ call: c, key: c.id });
    }
    flushTools();
    // orphan tool results (no matching call shown)
    const shownIds = new Set(t.parts.flatMap(r => (r.tool_calls || []).map(c => c.id)));
    const orphans = t.results.filter(r => !shownIds.has(r.tool_call_id));
    if (orphans.length) body.append(foldable('toolgroup', `orph:${orphans[0].id}`, [icon('tool'), el('span', { text: `${orphans.length} tool result${orphans.length > 1 ? 's' : ''}` })], () => el('div', { class: 'tools' }, orphans.map(o => toolNode({ id: o.tool_call_id, name: o.name, args: '' }, o)))));
    const stamp = el('div', { class: 'stamp' }, el('span', { title: fullStamp(t.ts), text: timeOfDay(t.endTs || t.ts) }));
    if (lastText) stamp.append(el('span', { class: 'tools-row' }, copyButton(() => t.parts.map(p => p.text || '').filter(Boolean).join('\n\n'))));
    body.append(stamp);
    return el('div', { class: 'msg assistant' }, el('div', { class: 'gutter' }, avatarFor(this.profile, profLabel(this.profile), 'sm')), body);
  }

  /** The helpers of this conversation; again every few seconds while one is working, also when the server did not answer. */
  refreshSubagents(now) {
    if (this.gone || !this.meta || this.meta.source === 'subagent' || (this.subTimer && !now)) return;
    clearTimeout(this.subTimer);
    this.subTimer = setTimeout(async () => {
      this.subTimer = null;
      const turn = this.subTurn = (this.subTurn || 0) + 1;
      let r;
      try { r = await api(`/api/hermes/subagents?profile=${encodeURIComponent(this.profile)}&id=${encodeURIComponent(this.sid)}`); }
      catch { if (turn === this.subTurn && this.subRunning) this.refreshSubagents(); return; }
      if (this.gone || turn !== this.subTurn) return; // a newer answer counts
      this.subs = r.subagents || [];
      this.subCount = this.subs.length;
      this.subRunning = this.subs.filter(x => x.status === 'running').length;
      this.renderHead(); this.renderFooter();
      if (this.drawer?.isConnected) this.drawSubagents();
      if (this.subRunning) this.refreshSubagents();
    }, now ? 0 : 5000);
  }

  openSubagents() {
    if (this.drawer?.isConnected) { this.drawer.remove(); return; }
    const close = el('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close' }, icon('x'));
    this.drawerBody = el('div', { class: 'dbody' });
    this.drawer = el('aside', { class: 'drawer', role: 'dialog', 'aria-label': 'Sub-agents' }, el('div', { class: 'dh' }, icon('layers'), 'Sub-agents', el('span', { class: 'spacer' }), close), this.drawerBody);
    close.addEventListener('click', () => this.drawer.remove());
    document.body.append(this.drawer);
    this.drawer.addEventListener('keydown', (e) => { if (e.key === 'Escape') this.drawer.remove(); });
    this.drawSubagents();
    this.refreshSubagents(true);
  }

  drawSubagents() {
    const target = this.drawerBody;
    const body = document.createElement('div');
    const showHidden = this.showHiddenSubs;
    const all = this.subs || [];
    const key = (x) => `hermes:${this.profile}:${x.session_id}`;
    const visible = all.filter(x => showHidden || !x.session_id || !state.prefs.hidden?.[key(x)]);
    if (!all.length) { body.append(emptyState('layers', 'No sub-agents', 'When the agent delegates work (delegate_task), the helpers show up here with their goal, status and result.')); morphChildren(target, [...body.childNodes]); return; }
    for (const x of visible) body.append(subagentCard(this.profile, this.sid, x, () => this.refreshSubagents(true), () => this.drawSubagents()));
    const hiddenN = all.length - all.filter(x => !x.session_id || !state.prefs.hidden?.[key(x)]).length;
    if (hiddenN) {
      const b = el('button', { class: 'btn ghost sm', type: 'button' }, showHidden ? 'Hide hidden' : `Show ${hiddenN} hidden`);
      b.addEventListener('click', () => { this.showHiddenSubs = !showHidden; this.drawSubagents(); });
      body.append(b);
    }
    morphChildren(target, [...body.childNodes]);
  }

  streamToolSig() {
    const s = this.stream;
    if (!s) return '';
    return [...s.tools.values()].map(t => `${t.id}:${t.done ? 1 : 0}:${(t.summary || '').length}`).join(',');
  }

  /** The streaming reply's persistent node: patched in place on every delta (see patchStream). */
  buildStream() {
    const tools = el('div', { class: 'tools', style: { margin: '2px 0 6px' } });
    const thinking = el('div', { class: 'thinking' }, el('div', { class: 'tbody', style: { margin: '2px 0 6px', maxHeight: '160px', overflow: 'hidden' } }));
    const content = el('div', { class: 'content' });
    const typing = el('div', { class: 'typing', 'aria-label': 'Working' }, el('i'), el('i'), el('i'));
    const status = el('div', { class: 'stamp' });
    const body = el('div', { class: 'body' }, tools, thinking, content, typing, status);
    const node = el('div', { class: 'msg assistant streaming' }, el('div', { class: 'gutter' }, avatarFor(this.profile, profLabel(this.profile), 'sm')), body);
    node.__parts = { tools, thinking, content, typing, status, toolSig: null, text: null };
    return node;
  }

  patchStream(node) {
    const s = this.stream;
    const p = node.__parts;
    if (!s || !p) return;
    const committedCalls = new Set(this.rows.flatMap(r => (r.tool_calls || []).map(c => c.id)));
    const tools = [...s.tools.values()].filter(t => !committedCalls.has(t.id)).slice(-6);
    const toolSig = tools.map(t => `${t.id}:${t.done ? 1 : 0}:${(t.summary || '').length}`).join(',');
    if (toolSig !== p.toolSig) {
      p.toolSig = toolSig;
      reconcile(p.tools, tools.map(t => ({ key: t.id, sig: `${t.done ? 1 : 0}:${(t.summary || '').length}`,
        render: () => toolNode({ id: t.id, name: t.name, args: t.args }, t.done ? { text: t.summary || '' } : null, { running: !t.done }) })));
      p.tools.style.display = tools.length ? '' : 'none';
    }
    const showThinking = !!(s.thinking && !s.text);
    p.thinking.style.display = showThinking ? '' : 'none';
    if (showThinking) p.thinking.firstChild.textContent = s.thinking.slice(-600);
    if (s.text !== p.text) {
      p.text = s.text;
      p.content.replaceChildren(...(s.text ? renderMarkdown(s.text).childNodes : []));
    }
    p.content.style.display = s.text ? '' : 'none';
    p.content.classList.toggle('caret', !!s.text && !s.complete);
    p.typing.style.display = !s.text && !s.complete ? '' : 'none';
    const st = s.status && s.status !== 'complete' ? s.status : '';
    if (p.status.dataset.v !== st) { p.status.dataset.v = st; p.status.replaceChildren(...(st ? [el('span', { class: 'tag amber', text: st })] : [])); }
  }

  onEvent(m) {
    const ev = m.event || {};
    const p = ev.payload || {};
    const wk = this.sidOf(m);
    if (wk && this.watches[wk]) Object.assign(this.watches[wk], m.state || {});
    const ensure = () => { if (!this.stream || this.stream.complete) this.stream = { text: '', tools: new Map(), complete: false, startedAt: Date.now() }; return this.stream; };
    switch (ev.type) {
      case 'message.start': ensure(); this.renderHead(); break;
      case 'message.delta': ensure().text += p.text || ''; break;
      case 'message.interim': if (p.text) ensure().text = p.text; break;
      case 'thinking.delta': case 'reasoning.delta': { const s = ensure(); s.thinking = (s.thinking || '') + (p.text || ''); break; }
      case 'tool.start': { const s = ensure(); const id = p.tool_id || `t${s.tools.size}`; s.tools.set(id, { id, name: p.name, args: p.args || p.context, done: false }); break; }
      case 'tool.progress': { const s = ensure(); const t = s.tools.get(p.tool_id); if (t && p.summary) t.summary = p.summary; break; }
      case 'tool.complete': { const s = ensure(); const t = s.tools.get(p.tool_id); if (t) { t.done = true; t.summary = p.summary || t.summary; } break; }
      case 'message.complete': {
        const s = ensure();
        if (p.text && p.text.length >= s.text.length) s.text = p.text;
        s.complete = true; s.status = p.status;
        if (p.status === 'interrupted') toast('Stopped');
        this.renderHead();
        setTimeout(() => this.catchUp(), 700);
        setTimeout(() => { if (this.stream && this.stream.complete) { this.stream = null; this.renderThread(false); } }, 15000);
        break;
      }
      case 'session.info': this.renderHead(); break;
      default:
        if (ev.type && ev.type.startsWith('subagent.')) { this.liveSubs.set(p.subagent_id || p.child_session_id || ev.seq, p); this.refreshSubagents(ev.type === 'subagent.complete'); }
        break;
    }
    this.scheduleRender();
    this.renderFooter();
  }

  // ---------------------------------------------------------------- composer
  renderFooter() {
    const reason = this.sendBlockReason();
    if (!this.footerParts) {
      this.footerParts = { prompts: el('div'), queue: el('div'), banner: el('div'), composer: this.buildComposer() };
      const f = this.footerParts;
      this.footer.append(f.prompts, f.queue, f.banner, f.composer);
    }
    const f = this.footerParts;
    if (!f.ownerInput) { f.ownerInput = el('div'); f.prompts.before(f.ownerInput); this.unOwnerInput = mountOwnerInput(f.ownerInput, this.profile); }
    const promptSig = JSON.stringify(this.watch?.prompts || []);
    if (promptSig !== this._promptSig) { this._promptSig = promptSig; clear(f.prompts).append(...(this.watch?.prompts || []).map(pr => this.promptCard(pr))); }
    if (!f.strip) { f.strip = el('div'); f.prompts.before(f.strip); }
    const stripSig = String(this.subRunning || 0);
    if (stripSig !== this._stripSig) this._stripSig = stripSig, clear(f.strip);
    if (this.subRunning && !f.strip.firstChild) {
      const view = el('button', { class: 'btn ghost sm', type: 'button' }, 'View');
      view.addEventListener('click', () => this.openSubagents());
      f.strip.append(el('div', { class: 'agent-strip' }, el('span', { class: 'spinner' }), `${this.subRunning} sub-agent${this.subRunning > 1 ? 's' : ''} working`, el('span', { class: 'spacer' }), view));
    }
    const queued = (this.watch?.pending || []).filter(p => p.status === 'queued');
    const queueSig = JSON.stringify(queued);
    if (queueSig !== this._queueSig) { this._queueSig = queueSig; clear(f.queue); }
    if (queued.length && !f.queue.firstChild) {
      const q = el('div', { class: 'queue' });
      for (const item of queued) {
        const cancel = el('button', { class: 'icon-btn sm', title: 'Remove from queue', 'aria-label': 'Remove from queue', type: 'button' }, icon('x'));
        cancel.addEventListener('click', async () => {
          cancel.disabled = true;
          try { await live.request({ op: 'cancel', profile: this.profile, session_id: this.sid, admission_id: item.admission_id }); toast('Removed from queue'); }
          catch (e) { toast(e.message, 'err'); cancel.disabled = false; }
        });
        const now = el('button', { class: 'now-btn', type: 'button', title: 'Send now: put this into the work the agent is doing right now instead of waiting in the queue', 'aria-label': 'Send now' }, icon('zap'), 'Send now');
        now.addEventListener('click', async () => {
          now.disabled = true; cancel.disabled = true;
          const afterId = this.maxRowId();
          try { const ack = await live.request({ op: 'steer_queued', profile: this.profile, session_id: this.sid, admission_id: item.admission_id });
            const mode = ack?.steer?.mode || 'steered';
            const mineOpt = this.optimistic.filter(o => o.admissionId === item.admission_id || (o.submissionId && o.submissionId === item.input_id));
            if (mode === 'steered') {
              // The queued row was turned into a steer: its stored row (a `steer` row, often much later, after the
              // next tool result) carries no submission id, so release our bubble's old ids and let a NEWER row
              // with its text settle it. A row queued elsewhere (in a chat app, before a reload) has no bubble of ours:
              // add one, so the message shows in the thread now instead of only once Hermes stores it.
              if (!mineOpt.length) this.optimistic.push({ text: item.text || '', at: Date.now(), images: [], docs: [] });
              for (const o of mineOpt.length ? mineOpt : [this.optimistic.at(-1)]) Object.assign(o, { admissionId: null, submissionId: null, state: 'steered', steered: true, afterId });
              toast('Sent into the current work', 'ok');
            } else {
              // Fallbacks (see GatewayBridge.steer_queued): sent normally (idle) or re-queued as a new prompt.
              const rc = ack?.receipt || {};
              for (const o of mineOpt) Object.assign(o, { admissionId: rc.admission_id || null, submissionId: rc.submission_id || null, afterId,
                state: rc.status === 'queued' && this.watch?.running ? 'queued' : 'sent' });
              toast(mode === 'sent' ? 'The agent had just finished, so this was sent normally.' : ack?.steer?.message || 'Could not steer it in, so it stays queued.');
            }
            this.renderThread(false); this.scrollToBottom(true); }
          catch (e) { toast(e.message, /idle|stays in the queue|already started|no longer queued/.test(e.message) ? undefined : 'err'); now.disabled = false; cancel.disabled = false; }
        });
        q.append(el('div', { class: 'queue-item' }, icon('clock'), el('span', { class: 'qt', text: item.text || '(attachment)' }), el('span', { class: 'qwhy', text: item.mine ? 'queued from web' : 'queued' }), el('span', { class: 'spacer-q' }), now, cancel));
      }
      f.queue.append(q);
    }
    let showComposer = !(reason === 'detached' || (reason && (!this.meta || this.meta.ended_at || !this.meta.can_send)));
    const bannerSig = showComposer ? '' : `${reason}`;
    const bannerChanged = bannerSig !== this._bannerSig;
    if (bannerChanged) this._bannerSig = bannerSig, clear(f.banner);
    if (!bannerChanged) { /* banner unchanged: keep its nodes */ }
    else if (reason === 'detached') {
      const b = el('button', { class: 'btn sm', type: 'button' }, 'Continue here anyway');
      b.addEventListener('click', () => { this.allowDetachedSend = true; live.watch(this.profile, this.sid, this.rows.at(-1)?.id || 1); this.renderFooter(); });
      f.banner.append(el('div', { class: 'banner warn', style: { maxWidth: '820px', margin: '0 auto' } }, icon('alert'), el('div', { style: { flex: 1 } }, platformLabel(this.meta.source) === 'App' ? 'This is no longer your active conversation.' : `This conversation is no longer your active ${platformLabel(this.meta.source)} chat, so replies would only appear here.`), b));
    } else if (!showComposer) {
      f.banner.append(el('div', { class: 'banner', style: { maxWidth: '820px', margin: '0 auto' } }, icon(this.meta ? 'eye' : 'clock'), el('div', { text: reason })));
    }
    if (f.composer.style.display !== (showComposer ? '' : 'none')) f.composer.style.display = showComposer ? '' : 'none';
    const running = !!this.watch?.running;
    const ph = running ? 'Agent is working. Enter queues, Send now steers it in…' : `Message ${profLabel(this.profile)}…`;
    if (this.textarea.placeholder !== ph) this.textarea.placeholder = ph;
    const isChat = !!this.meta?.chat_platform, plat = platformLabel(this.meta?.source);
    const ownApp = isChat && plat === 'App'; // the app's own conversations need no line saying where they go
    const hintSig = `${reason}|${isChat}|${plat}`;
    if (hintSig !== this._hintSig) {
      this._hintSig = hintSig; clear(this.hintEl);
      if (reason || !ownApp) this.hintEl.append(reason ? el('span', { class: 'spinner' }) : icon(isChat ? 'bubble' : 'info'),
        el('span', { text: reason || (isChat ? `Part of your ${plat} chat · replies arrive here and in ${plat}` : 'Sends into this Hermes session') }));
    }
    const chipSig = this.attachments.map(a => `${a.kind || 'image'}:${a.name}:${a.pending ? 1 : 0}`).join('|');
    if (chipSig !== this._chipSig) this._chipSig = chipSig, clear(this.chipsEl);
    this.chipsEl.style.display = this.attachments.length ? '' : 'none';
    if (!this.chipsEl.firstChild) for (const a of this.attachments) {
      const x = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': `Remove ${a.name}` }, icon('x'));
      x.addEventListener('click', () => { this.attachments = this.attachments.filter(y => y !== a); this.renderFooter(); });
      const doc = a.kind === 'document';
      this.chipsEl.append(el('span', { class: `attach-chip${doc ? ' doc' : ''}`, title: a.name },
        a.pending ? el('span', { class: 'spinner' }) : icon(doc ? 'file' : 'image'), doc ? el('span', { class: 'nm', text: a.name }) : a.name,
        doc ? el('span', { class: 'faint', text: fmtSize(a.size || 0) }) : null, x));
    }
    this.updateSendBtn();
  }

  buildComposer() {
    const ta = el('textarea', { rows: 1, 'aria-label': 'Message', enterkeyhint: 'send' });
    this.textarea = ta;
    const resize = () => { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, window.innerHeight * 0.4) + 'px'; };
    ta.addEventListener('input', () => { resize(); this.updateSendBtn(); storage.set(`draft.${this.profile}.${this.sid}`, ta.value); });
    ta.addEventListener('keydown', (e) => {
      const phone = matchMedia('(max-width: 820px)').matches;
      if (e.key === 'Enter' && e.shiftKey && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); this.send({ now: true }); return; }
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && (!phone || e.ctrlKey || e.metaKey)) { e.preventDefault(); this.send(); }
      if (e.key === 'Escape' && this.watch?.running) { e.preventDefault(); this.interrupt(); }
    });
    ta.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])];
      if (files.length) { e.preventDefault(); files.forEach(f => this.attach(f)); }
    });
    ta.value = storage.get(`draft.${this.profile}.${this.sid}`, '');
    setTimeout(resize, 0);
    const file = el('input', { type: 'file', accept: [...IMAGE_TYPES, ...DOC_EXTS].join(','), multiple: true, style: { display: 'none' } });
    file.addEventListener('change', () => { [...file.files].forEach(f => this.attach(f)); file.value = ''; });
    const clip = el('button', { class: 'icon-btn', type: 'button', title: 'Attach images, spreadsheets or documents', 'aria-label': 'Attach file' }, icon('clip'));
    clip.addEventListener('click', () => file.click());
    this.sendBtn = el('button', { class: 'send-btn', type: 'button' });
    this.sendBtn.addEventListener('click', () => (this.sendBtn.classList.contains('stop') ? this.interrupt() : this.send()));
    this.nowBtn = el('button', { class: 'now-btn', type: 'button', hidden: true, title: 'Send now (Ctrl+Shift+Enter): put this into the work the agent is doing right now instead of queueing it', 'aria-label': 'Send now' }, icon('zap'), 'Send now');
    this.nowBtn.addEventListener('click', () => this.send({ now: true }));
    this.hintEl = el('div', { class: 'hint' });
    this.chipsEl = el('div', { class: 'attach-chips' });
    const ok = voiceSupported();
    this.micBtn = el('button', { class: 'icon-btn mic-btn', type: 'button', title: ok ? 'Voice note: hold to talk, or tap to start and tap again to send' : voiceUnsupportedReason(), 'aria-label': 'Record voice note', disabled: ok ? null : true }, icon('mic'));
    const recHost = el('div', { style: { display: 'none' } });
    const liveOk = liveCallSupported();
    this.liveBtn = el('button', { class: 'live-btn', type: 'button', 'aria-label': 'Live call', disabled: liveOk ? null : true,
      title: liveOk ? 'Live: talk back and forth, hands-free' : 'Live calls need HTTPS and a browser with microphone support' }, icon('phone'), 'Live');
    this.liveBtn.addEventListener('click', () => this.startCall());
    if (ok) {
      this.recorder = new VoiceRecorder({
        button: this.micBtn, host: recHost,
        onSend: (blob, mime, secs) => this.sendVoice(blob, mime, secs),
        onState: (st, msg) => { ta.style.display = st === 'recording' ? 'none' : ''; if (st === 'error') toast(msg, 'err'); },
      });
    }
    const comp = el('div', { class: 'composer' }, this.chipsEl, recHost, ta, el('div', { class: 'bar' }, clip, file, this.micBtn, this.liveBtn, this.hintEl, this.nowBtn, this.sendBtn));
    this.unDrop?.(); this.unDrop = registerDropTarget({ comp, attach: (f) => this.attach(f), accepts: (f) => isImageFile(f) || isDocFile(f),
      label: 'Images, spreadsheets and documents (xlsx, xls, csv, pdf, docx …)', rejectMsg: `Only images and documents can be attached (${DOC_EXTS.join(' ')})` });
    return comp;
  }

  updateSendBtn() {
    if (!this.sendBtn) return;
    const running = !!this.watch?.running;
    const has = !!(this.textarea?.value.trim()) || this.attachments.some(a => a.handle || a.line);
    const blocked = !!this.sendBlockReason();
    const stop = running && !has;
    this.sendBtn.classList.toggle('stop', stop);
    if (this.sendBtn.dataset.icon !== (stop ? 'stop' : 'send')) { this.sendBtn.dataset.icon = stop ? 'stop' : 'send'; clear(this.sendBtn).append(icon(stop ? 'stop' : 'send')); }
    this.sendBtn.title = stop ? 'Stop (Esc)' : running ? 'Queue message (Enter)' : 'Send (Enter)';
    this.sendBtn.setAttribute('aria-label', this.sendBtn.title);
    this.sendBtn.disabled = blocked || (!stop && !has) || this.attachments.some(a => a.pending);
    if (this.nowBtn) { this.nowBtn.hidden = !(running && has); this.nowBtn.disabled = this.sendBtn.disabled; }
  }

  async attach(f) {
    if (isDocFile(f)) return this.attachDocument(f);
    if (!isImageFile(f)) { toast(`Can’t attach ${f.name || 'this file'}: only images (PNG, JPEG, GIF, WebP) and ${DOC_EXTS.join(' ')} files`, 'err'); return; }
    if (f.size > 10 * 1024 * 1024) { toast('Images up to 10 MB', 'err'); return; }
    const a = { name: f.name || 'image', pending: true, preview: URL.createObjectURL(f) };
    this.attachments.push(a); this.renderFooter();
    try {
      const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(',')[1]); r.onerror = rej; r.readAsDataURL(f); });
      const out = await api('/api/chat/attach', { body: { profile: this.profile, session_id: this.sid, filename: a.name, data_b64: b64 } });
      a.handle = out.handle; a.pending = false;
    } catch (e) {
      toast(`Couldn’t attach ${a.name}: ${e.message}`, 'err');
      this.attachments = this.attachments.filter(x => x !== a);
    }
    this.renderFooter();
  }

  /** Spreadsheet/document: saved in the profile's Hermes document cache; we keep the note line for send(). */
  async attachDocument(f) {
    if (f.size > DOC_MAX) { toast(`Couldn’t attach ${f.name}: files up to 25 MB`, 'err'); return; }
    if (!f.size) { toast(`Couldn’t attach ${f.name}: the file is empty`, 'err'); return; }
    const a = { kind: 'document', name: f.name, size: f.size, pending: true };
    this.attachments.push(a); this.renderFooter();
    try {
      const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(',')[1] || ''); r.onerror = rej; r.readAsDataURL(f); });
      const out = await api('/api/chat/document', { body: { profile: this.profile, session_id: this.sid, filename: f.name, data_b64: b64 } });
      if (!out?.line) throw new Error('no attachment line returned');
      a.line = out.line; a.name = out.name || a.name; a.size = out.size ?? a.size; a.pending = false;
    } catch (e) {
      toast(`Couldn’t attach ${a.name}: ${e.message}`, 'err');
      this.attachments = this.attachments.filter(x => x !== a);
    }
    this.renderFooter();
  }

  async send({ now = false } = {}) {
    autoPlayer.unlock();
    const text = this.textarea.value.trim();
    const atts = this.attachments.filter(a => a.handle);
    const docs = this.attachments.filter(a => a.line);
    if ((!text && !atts.length && !docs.length) || this.sendBlockReason()) return;
    // Document notes go at the end of the text, like the image notes Hermes appends (see server/documents.py).
    const shown = text || (atts.length && !docs.length ? '(image)' : '');
    const msg = docs.length ? [text, docs.map(d => d.line).join('\n')].filter(Boolean).join('\n\n') : (text || '(image)');
    // afterId: only rows stored after this point can be this message (see isSettled).
    const opt = { text: shown, at: Date.now(), state: this.watch?.running && !now ? 'queued' : 'sending', images: atts.map(a => ({ name: a.name, src: a.preview })),
      docs: docs.map(d => ({ name: d.name })), afterId: this.maxRowId() };
    this.optimistic.push(opt);
    this.textarea.value = ''; this.textarea.style.height = 'auto';
    storage.set(`draft.${this.profile}.${this.sid}`, '');
    this.attachments = [];
    this.renderThread(false); this.scrollToBottom(true); this.renderFooter();
    try {
      const steering = now && this.watch?.running;
      const ack = await live.request({ op: steering ? 'steer' : 'send', profile: this.profile, session_id: this.sid, text: msg, attachments: atts.map(a => a.handle) });
      opt.submissionId = ack.receipt?.submission_id || null; opt.admissionId = ack.receipt?.admission_id || null;
      opt.state = ack.receipt?.status === 'queued' && this.watch?.running ? 'queued' : 'sent';
      if (steering) {
        const m = ack.steer?.mode;
        // A steer has no receipt: the bubble stays (tagged) until a newer stored row with its text replaces it.
        if (m === 'steered') { opt.state = 'steered'; opt.steered = true; toast('Sent into the current work', 'ok'); }
        else if (m === 'queued') toast(ack.steer.message || (ack.steer.why === 'attachments' ? 'Images cannot be steered in, so it was queued.' : 'Could not steer it in, so it was queued.'));
        else if (m === 'sent' && ack.steer.why === 'idle') toast('The agent had just finished, so this was sent normally.');
      }
      if (opt.state === 'sent' || opt.state === 'steered') { if (!this.stream || this.stream.complete) this.stream = { text: '', tools: new Map(), complete: false, startedAt: Date.now() }; }
    } catch (e) {
      opt.state = 'failed';
      toast(`Not sent: ${e.message}`, 'err');
      if (!this.textarea.value) { this.textarea.value = text; this.updateSendBtn(); }
      if (docs.length) { this.attachments.push(...docs.filter(d => !this.attachments.includes(d))); this.renderFooter(); }  // still on disk: offer them again
      setTimeout(() => { this.optimistic = this.optimistic.filter(o => o !== opt); this.renderThread(false); }, 5000);
    }
    this.renderThread(false);
  }

  startCall(ctx = null) {
    const reason = this.sendBlockReason();
    if (reason) { toast(reason, 'err'); return; }
    if (this.recorder?.active) this.recorder.cancel();
    this.call = new LiveCall(this, profLabel(this.profile));
    this.call.start(ctx);
  }

  /** Words said in a live call: into the running work, or as the next message. Throws when they were not delivered. */
  async sendLive(text, { interrupted = false } = {}) {
    const reason = this.sendBlockReason();
    if (reason) throw new Error(reason);
    const opt = { text, at: Date.now(), state: 'sending', images: [], docs: [], afterId: this.maxRowId() };
    this.optimistic.push(opt);
    this.renderThread(false); this.scrollToBottom(true);
    try {
      const ack = await live.request({ op: 'live_send', profile: this.profile, session_id: this.sid, text, interrupted });
      opt.text = ack.text || text;
      opt.submissionId = ack.receipt?.submission_id || null; opt.admissionId = ack.receipt?.admission_id || null;
      opt.steered = ack.steer?.mode === 'steered';
      opt.state = opt.steered ? 'steered' : ack.receipt?.status === 'queued' && this.watch?.running ? 'queued' : 'sent';
      if (opt.state !== 'queued' && (!this.stream || this.stream.complete)) this.stream = { text: '', tools: new Map(), complete: false, startedAt: Date.now() };
    } catch (e) {
      opt.state = 'failed';
      setTimeout(() => { this.optimistic = this.optimistic.filter(o => o !== opt); this.renderThread(false); }, 5000);
      throw e;
    } finally { this.renderThread(false); }
  }

  async sendVoice(blob, mime, seconds) {
    autoPlayer.unlock();
    if (this.sendBlockReason()) { toast(this.sendBlockReason(), 'err'); return; }
    if (blob.size > 20 * 1024 * 1024) { toast('Recording too long (20 MB max)', 'err'); return; }
    const opt = { text: '', at: Date.now(), state: 'sending', localVoice: URL.createObjectURL(blob), afterId: this.maxRowId() };
    this.optimistic.push(opt);
    this.renderThread(false); this.scrollToBottom(true);
    try {
      const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(',')[1]); r.onerror = rej; r.readAsDataURL(blob); });
      const out = await api('/api/chat/voice', { body: { profile: this.profile, session_id: this.sid, mime, duration: Math.round(seconds * 10) / 10, data_b64: b64 } });
      if (out.empty) { toast('No speech detected, so nothing was sent', 'err'); this.optimistic = this.optimistic.filter(o => o !== opt); this.renderThread(false); return; }
      opt.text = `"${out.transcript}"\n${VOICE_MARKER}`;
      opt.submissionId = out.receipt?.submission_id || null; opt.admissionId = out.receipt?.admission_id || null;
      opt.state = this.watch?.running ? 'queued' : 'sent';
      if (!this.stream || this.stream.complete) this.stream = { text: '', tools: new Map(), complete: false, startedAt: Date.now() };
    } catch (e) {
      toast(`Voice note not sent: ${e.message}`, 'err');
      opt.state = 'failed';
      setTimeout(() => { this.optimistic = this.optimistic.filter(o => o !== opt); this.renderThread(false); }, 5000);
    }
    this.renderThread(false);
  }

  async interrupt() {
    const ok = await confirmDialog({ title: 'Stop the current turn?', body: `${profLabel(this.profile)} will stop what it is doing in this conversation${this.meta?.chat_platform && platformLabel(this.meta.source) !== 'App' ? ` (also on ${platformLabel(this.meta.source)})` : ''}.`, confirmLabel: 'Stop', danger: true, iconName: 'stop' });
    if (!ok) return;
    try { await live.request({ op: 'interrupt', profile: this.profile, session_id: this.sid }); }
    catch (e) { toast(e.message, 'err'); }
  }

  promptCard(pr) {
    const card = el('div', { class: 'prompt-card' });
    card.append(el('div', { class: 'ptitle' }, icon(pr.kind === 'approval' ? 'alert' : 'info'), pr.kind === 'approval' ? 'Approval needed' : 'The agent has a question'));
    if (pr.description) card.append(el('div', { text: pr.description }));
    if (pr.command) card.append(outputBlock(pr.command));
    const actions = el('div', { class: 'pactions' });
    const respond = async (answer, btn) => {
      if (pr.kind === 'approval' && answer !== 'deny') {
        const ok = await confirmDialog({ title: 'Approve this action?', body: 'This lets the agent run the command above on your server.', confirmLabel: answer === 'always' ? 'Always allow' : 'Allow', danger: true });
        if (!ok) return;
      }
      btn && (btn.disabled = true);
      try { await live.request({ op: 'respond', kind: pr.kind, profile: this.profile, session_id: this.sid, prompt_id: pr.prompt_id, answer }); }
      catch (e) { toast(e.message, 'err'); btn && (btn.disabled = false); }
    };
    if (pr.kind === 'approval') {
      const choices = pr.choices?.length ? pr.choices : ['once', 'session', 'deny'];
      const labels = { once: 'Allow once', session: 'Allow for this session', always: 'Always allow', deny: 'Deny' };
      for (const c of choices) {
        const b = el('button', { class: `btn sm ${c === 'deny' ? 'danger' : c === 'once' ? 'primary' : ''}`, type: 'button' }, labels[c] || c);
        b.addEventListener('click', () => respond(c, b));
        actions.append(b);
      }
    } else {
      if (pr.choices?.length) for (const c of pr.choices) { const b = el('button', { class: 'btn sm', type: 'button' }, String(c)); b.addEventListener('click', () => respond(String(c), b)); actions.append(b); }
      const inp = el('input', { class: 'input', placeholder: 'Type an answer', style: { flex: '1', minWidth: '180px' } });
      const b = el('button', { class: 'btn sm primary', type: 'button' }, 'Answer');
      b.addEventListener('click', () => inp.value.trim() && respond(inp.value.trim(), b));
      inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') b.click(); });
      actions.append(inp, b);
    }
    card.append(actions);
    return card;
  }
}

const SA_STATUS = { running: ['running', 'green pulse'], finished: ['finished', 'green'], failed: ['failed', 'red'], interrupted: ['interrupted', 'amber'], unknown: ['unknown', 'grey'] };

function subagentCard(profile, parentId, x, onChange, redraw, inline) {
  const [label, dot] = SA_STATUS[x.status] || [x.status || 'unknown', 'grey'];
  const card = el('div', { class: 'subagent-card', style: inline ? { margin: '0 0 16px' } : null });
  card.append(el('div', { class: 'sa-head' }, el('span', { class: `dot ${dot}` }), el('strong', { text: inline ? 'Sub-agent' : ((x.goal || x.title || 'Sub-agent').split('\n')[0].replace(/^(Subagent:|Read-only job:|CONTEXT:|NAME:|[A-Z]+-ROLE:)\s*/i, '').slice(0, 70) || 'Sub-agent') }),
    el('span', { class: `tag ${x.status === 'failed' ? 'red' : x.status === 'interrupted' ? 'amber' : x.status === 'running' ? 'running' : ''}`, text: label }),
    x.background ? el('span', { class: 'tag', text: 'background' }) : null, x.model ? el('span', { class: 'faint mono', style: { fontSize: '11px' }, text: x.model }) : null,
    x.live && x.last_tool ? el('span', { class: 'faint', style: { fontSize: '11.5px' }, text: `· ${x.tool_count || 0} tools · last ${x.last_tool}` }) : null));
  if (x.goal) card.append(el('div', { class: 'sa-goal' }, el('span', { class: 'faint', text: 'Goal  ' }), x.goal.slice(0, 600)));
  if (x.context) card.append(el('details', { class: 'fold' }, el('summary', null, icon('chev', 'chev'), 'Context'), el('div', { class: 'tbody', style: { whiteSpace: 'pre-wrap', fontSize: '12.5px', color: 'var(--text-2)', margin: '4px 0 0 18px' }, text: x.context })));
  if (x.summary) card.append(el('details', { class: 'fold', open: inline ? true : null }, el('summary', null, icon('chev', 'chev'), 'Result summary'), el('div', { style: { margin: '6px 0 0 18px' } }, renderMarkdown(x.summary))));
  if (x.error) card.append(el('div', { class: 'faint', style: { color: 'var(--red)', fontSize: '12.5px', marginTop: '6px' }, text: x.error }));
  const acts = el('div', { class: 'sa-actions' });
  if (inline && parentId) acts.append(el('a', { class: 'btn sm', href: `#/chats/${profile}/${encodeURIComponent(parentId)}` }, icon('back'), 'Parent conversation'));
  if (!inline && x.session_id) acts.append(el('a', { class: 'btn sm', href: `#/chats/${profile}/${encodeURIComponent(x.session_id)}` }, icon('eye'), 'Open transcript'));
  if (x.status === 'running' && x.subagent_id && parentId && state.boot?.allow_writes) {
    const stop = el('button', { class: 'btn sm danger', type: 'button' }, icon('stop'), 'Interrupt');
    stop.addEventListener('click', async () => {
      const ok = await confirmDialog({ title: 'Interrupt this sub-agent?', body: 'Hermes stops this helper; the parent conversation gets its partial result and carries on.', confirmLabel: 'Interrupt', danger: true, iconName: 'stop' });
      if (!ok) return;
      stop.disabled = true;
      try { const r = await api('/api/hermes/subagent/interrupt', { body: { profile, session_id: parentId, subagent_id: x.subagent_id, confirm: true } }); toast(r.found ? 'Interrupted' : 'It had already finished', r.found ? 'ok' : ''); onChange && onChange(); }
      catch (e) { toast(e.message, 'err'); stop.disabled = false; }
    });
    acts.append(stop);
  }
  if (!inline && x.session_id && x.status !== 'running') {
    const key = `hermes:${profile}:${x.session_id}`;
    const hidden = !!state.prefs.hidden?.[key];
    const h = el('button', { class: 'btn sm ghost', type: 'button' }, icon(hidden ? 'eye' : 'archive'), hidden ? 'Unhide' : 'Hide');
    h.addEventListener('click', async () => { await setPref('hidden', key, !hidden); redraw && redraw(); });
    acts.append(h);
  }
  if (acts.childNodes.length) card.append(acts);
  return card;
}

let optSeq = 0;
function turnKey(t) { return t.kind === 'assistant' ? `a${t.parts[0]?.id ?? t.results[0]?.id}` : `${t.kind[0]}${t.row.id}`; }
/** Everything a turn's rendering depends on; when it is unchanged the turn's DOM node is reused as-is. */
function turnSig(t) {
  if (t.kind !== 'assistant') {
    const r = t.row;
    return [r.id, (r.text || '').length, r.voice?.id || '', (r.media || []).length, r.title || '', r.steer ? 1 : 0, r.meta?.via_app ? 1 : 0].join('|');
  }
  return t.parts.map(p => `${p.id}:${(p.text || '').length}:${(p.tool_calls || []).length}:${p.voice?.id || ''}:${(p.media || []).length}:${p.reasoning ? 1 : 0}`).join(',')
    + '#' + t.results.map(r => r.id).join(',');
}

function groupTurns(rows) {
  const turns = [];
  let cur = null;
  for (const r of rows) {
    if (r.kind === 'user' || r.kind === 'notice' || r.kind === 'system') {
      cur = null;
      if (r.kind === 'system') continue;
      turns.push({ kind: r.kind, row: r, ts: r.ts });
      continue;
    }
    if (!cur) { cur = { kind: 'assistant', parts: [], results: [], ts: r.ts, endTs: r.ts }; turns.push(cur); }
    if (r.kind === 'assistant') cur.parts.push(r);
    else if (r.kind === 'tool_result') cur.results.push(r);
    cur.endTs = r.ts || cur.endTs;
  }
  return turns;
}

/** The Hermes session viewer, read-only for ended sessions, for use outside the Chats section (Cron runs). */
export function openTranscript(main, profile, sid, opts = {}) {
  return new ChatView(main, profile, sid, false, opts);
}
