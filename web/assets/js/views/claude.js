// Claude Code sessions: running processes, saved and archived transcripts, archive/restore,
// and interactive sessions driven from the web — see claude_chat.js.
import { el, icon, clear, morphChildren, api, toast, timeShort, dayBucket, bytes, num, duration, debounce,
  skeletonList, emptyState, storage } from '../util.js';
import { confirmDialog } from '../ui.js';
import { state, go, on, live, setPref } from '../app.js';
import { ClaudeChat, MODES } from './claude_chat.js';

export const hasList = true;
export const hasDetail = (route) => route.parts.length > 0;

const f = { q: '', internal: storage.get('claude.internal', false) };
let data = null;
let unsubs = [];
let timer = null;

export function renderList(container) {
  f.internal = storage.get('claude.internal', false);
  const search = el('input', { type: 'search', placeholder: 'Search Claude Code sessions', 'aria-label': 'Search Claude Code sessions' });
  search.value = f.q;
  search.addEventListener('input', debounce(() => { f.q = search.value.trim(); draw(); }, 120));
  const internal = el('button', { class: `chip ${f.internal ? 'on' : ''}`, type: 'button', title: 'Show claude processes started by Hermes itself' }, icon('cpu'), 'Hermes internal');
  internal.addEventListener('click', () => { f.internal = !f.internal; storage.set('claude.internal', f.internal); internal.classList.toggle('on', f.internal); draw(); });
  const refresh = el('button', { class: 'icon-btn sm', type: 'button', title: 'Refresh', 'aria-label': 'Refresh' }, icon('refresh'));
  refresh.addEventListener('click', () => load(true));
  const add = el('button', { class: 'btn sm primary', type: 'button', title: 'Start a new Claude Code session in a project folder', disabled: state.boot?.allow_writes ? null : true }, icon('plus'), 'New');
  add.addEventListener('click', () => newSession());
  container.append(
    el('div', { class: 'list-head' },
      el('div', { class: 'list-title' }, el('h2', { text: 'Claude Code' }), el('span', { class: 'spacer' }), add, refresh),
      el('label', { class: 'search' }, icon('search'), search, el('span', { class: 'kbd' }, '/')),
      el('div', { class: 'chips' }, internal)),
    el('div', { class: 'list-body', id: 'cc-list' }, skeletonList(8)));
  unsubs.forEach(u => u()); unsubs = [];
  unsubs.push(on('ws:claude_running', (m) => { if (data) { data.running = m.running; mergeRunning(); draw(); } }));
  unsubs.push(on('prefs', () => draw()));
  unsubs.push(on('ws:cc_managed', () => draw()));
  clearInterval(timer); timer = setInterval(() => load(), 20000);
  load();
}

export function leave() { unsubs.forEach(u => u()); unsubs = []; clearInterval(timer); view?.destroy(); view = null; }

async function load(manual) {
  try {
    data = await api('/api/claude/sessions');
    mergeRunning();
    draw();
    if (manual) toast('Refreshed');
  } catch (e) {
    const b = document.getElementById('cc-list');
    if (b && !data) clear(b).append(emptyState('alert', 'Couldn’t read Claude Code sessions', e.message));
  }
}

function mergeRunning() {
  const idx = new Map((data.running || []).filter(p => p.session_id).map(p => [p.session_id, p]));
  for (const s of data.sessions) { s.running_info = idx.get(s.id) || null; s.running = !!s.running_info; }
}

function draw() {
  const target = document.getElementById('cc-list');
  if (!target || !data) return;
  const body = document.createElement('div'); // built off-screen, then morphed in
  const q = f.q.toLowerCase();
  const match = (s) => !q || `${s.title} ${s.first_prompt} ${s.id} ${s.project_label}${s.helper ? ` helper ${s.launcher_label}` : ''}`.toLowerCase().includes(q);
  const sel = state.route.parts[0];

  // Running
  const helperIds = new Set(data.sessions.filter(s => s.helper).map(s => s.id));
  // Helper agents (headless launches: entrypoint sdk-cli) are not the owner's own chats: own group below.
  const running = (data.running || []).filter(p => (f.internal || !p.hermes_internal) && !helperIds.has(p.session_id));
  const hiddenInternal = (data.running || []).filter(p => p.hermes_internal).length;
  body.append(el('div', { class: 'group-label' }, el('span', { class: 'dot green pulse' }), 'Running', el('span', { class: 'count', text: String(running.length) })));
  const helpersRunning = (data.running || []).filter(p => helperIds.has(p.session_id)).length;
  if (!running.length) {
    const bits = [helpersRunning ? 'None of your own sessions is running' : hiddenInternal ? 'No interactive sessions' : 'No Claude Code process is running.'];
    if (helpersRunning) bits.push(`${helpersRunning} helper agent${helpersRunning > 1 ? 's' : ''} running (below)`);
    if (hiddenInternal) bits.push(`${hiddenInternal} Hermes-internal hidden`);
    body.append(el('div', { class: 'faint', style: { fontSize: '12px', padding: '2px 10px 6px' }, text: bits.join(' · ') }));
  }
  const byId = new Map(data.sessions.map(s => [s.id, s]));
  for (const p of running) {
    const s = p.session_id ? byId.get(p.session_id) : null;
    if (q && s && !match(s)) continue;
    const title = s?.title || p.name || (p.managed ? 'New session' : null) || (p.session_id ? p.session_id.slice(0, 8) : `pid ${p.pid}`);
    const href = p.session_id && (s || p.managed) ? `#/claude/${p.session_id}` : null;
    const cm = state.ccManaged.find(x => x.sid === p.session_id);
    const item = el(href ? 'a' : 'div', { class: `item ${sel && sel === p.session_id ? 'selected' : ''}`, href, title: `${title}\n${p.cwd || ''}` },
      el('span', { class: 'lead' }, el('span', { class: `dot ${p.status === 'busy' ? 'accent pulse' : 'green'}` })),
      el('span', { class: 't', text: title }),
      el('span', { class: 'when', text: duration(p.uptime) }),
      el('span', { class: 'meta' },
        p.managed ? el('span', { class: 'tag accent', title: 'Driven from Hermes Agent Manager', text: cm?.busy ? 'web · working' : 'web' }) : el('span', { class: 'tag running', text: p.status || 'running' }),
        cm?.approvals ? el('span', { class: 'tag amber', text: 'needs approval' }) : null,
        cm?.remote ? el('span', { class: 'tag', text: 'remote' }) : null,
        p.hermes_internal ? el('span', { class: 'tag amber', text: 'hermes internal' }) : null,
        p.headless && !p.managed ? el('span', { class: 'tag', text: 'headless' }) : null,
        el('span', { class: 'ell mono', text: shortPath(p.cwd) })));
    body.append(item);
  }

  const all = data.sessions.filter(match);
  const helpers = all.filter(s => s.helper);
  const rows = all.filter(s => !s.helper);
  const pinnedKey = (s) => `claude:${s.id}`;
  const saved = rows.filter(s => s.state === 'saved');
  const archived = rows.filter(s => s.state === 'archived');
  const pinned = saved.filter(s => state.prefs.pins[pinnedKey(s)]);
  const normal = saved.filter(s => !state.prefs.pins[pinnedKey(s)]);
  const section = (label, items, collapsible) => {
    if (!items.length) return;
    const head = el('div', { class: 'group-label' }, label, el('span', { class: 'count', text: String(items.length) }));
    body.append(head);
    if (collapsible) {
      const open = storage.get(`claude.open.${label}`, false) || !!q;
      const t = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': open ? 'Collapse' : 'Expand' }, icon(open ? 'chevDown' : 'chev'));
      t.addEventListener('click', () => { storage.set(`claude.open.${label}`, !open); draw(); });
      head.append(t);
      if (!open) return;
    }
    for (const s of items) body.append(sessionItem(s, sel));
  };
  section('Pinned', pinned);
  const groups = { Today: [], Yesterday: [], 'This week': [], Older: [] };
  for (const s of normal) groups[dayBucket(s.mtime)].push(s);
  for (const [k, v] of Object.entries(groups)) section(k, v);
  section('Archived', archived, true);
  // Collapsed group at the bottom: sessions started by a program (entrypoint sdk-cli), grouped by who
  // launched them (an agent, an unattended run, …), saved and archived alike.
  if (helpers.length) {
    const live = helpers.filter(s => s.running).length;
    const open = storage.get('claude.open.helpers', false) || !!q;
    const t = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': open ? 'Collapse' : 'Expand' }, icon(open ? 'chevDown' : 'chev'));
    t.addEventListener('click', () => { storage.set('claude.open.helpers', !open); draw(); });
    body.append(el('div', { class: 'group-label', 'data-key': 'helpers-head', title: 'Sessions started by a program (Agent SDK, claude -p, automation), not from your terminal' },
      'Helper agents', el('span', { class: 'count', text: String(helpers.length) }), live ? el('span', { class: 'tag running', text: `${live} running` }) : null, t));
    if (open) {
      const byLauncher = new Map();
      for (const s of helpers) { if (!byLauncher.has(s.launcher)) byLauncher.set(s.launcher, []); byLauncher.get(s.launcher).push(s); }
      for (const [key, items] of byLauncher) { // helpers are sorted newest first, so groups are too
        const saved_ = items.filter(s => s.state === 'saved').length;
        body.append(el('div', { class: 'group-sub', 'data-key': `helpers:${key}` }, `Launched by ${items[0].launcher_label}`, el('span', { class: 'count', text: String(items.length) }),
          saved_ < items.length ? el('span', { class: 'faint', text: saved_ ? `${items.length - saved_} archived` : 'all archived' }) : null));
        for (const s of items) body.append(sessionItem(s, sel));
      }
    }
  }
  if (!all.length && q) body.append(el('div', { class: 'empty', style: { height: 'auto', padding: '30px 10px' } }, el('p', { text: 'No sessions match.' })));
  morphChildren(target, [...body.childNodes]);
}

function shortPath(p) { if (!p) return ''; const h = state.boot?.home; return h && p.startsWith(h) ? '~' + p.slice(h.length) : p; }

function sessionItem(s, sel) {
  const pinned = !!state.prefs.pins[`claude:${s.id}`];
  const dot = s.running ? 'green pulse' : s.state === 'archived' ? 'grey' : s.recently_written ? 'amber' : 'grey';
  const a = el('a', { class: `item ${sel === s.id ? 'selected' : ''}`, href: `#/claude/${s.id}`, title: `${s.title}\n${s.project_label}\n${s.id}` },
    el('span', { class: 'lead' }, el('span', { class: `dot ${dot}` })),
    el('span', { class: 't', text: s.title }),
    el('span', { class: 'when', text: timeShort(s.mtime) }),
    el('span', { class: 'meta' },
      s.running ? el('span', { class: 'tag running', text: 'running' }) : null,
      s.helper ? el('span', { class: 'tag helper-badge', title: `Helper agent launched by ${s.launcher_label}${s.helper_source === 'marked' ? ' (marked by you)' : ''}`, text: s.launcher === 'agent' ? 'helper' : s.launcher_label }) : null,
      s.state === 'archived' && s.helper ? el('span', { class: 'tag', text: 'archived' }) : null,
      s.remote_on ? el('span', { class: 'tag accent', title: 'A live claude process has this session open with Remote Control on (claude.ai / Claude app)', text: 'Remote control: ON' }) : null,
      s.subagent_count ? el('span', { class: 'tag', title: 'Sub-agents', text: `${s.subagent_count} sub` }) : null,
      el('span', { class: 'ell', text: `${s.project_label} · ${num(s.message_count)} msgs · ${bytes(s.size)}` })),
    s.state === 'saved' ? el('span', { class: 'hover-actions' }, (() => {
      const b = el('button', { class: `icon-btn sm ${pinned ? 'on' : ''}`, type: 'button', title: pinned ? 'Unpin' : 'Pin', 'aria-label': pinned ? 'Unpin' : 'Pin' }, icon('pin'));
      b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); setPref('pins', `claude:${s.id}`, !pinned); });
      return b;
    })()) : null);
  return a;
}

// ============================================================================ session view
let view = null;

const ctx = {
  listSession: (sid) => data?.sessions.find(x => x.id === sid) || null,
  reloadList: () => load(),
};

export function renderMain(main, route) {
  const sid = route.parts[0];
  if (!sid) {
    view?.destroy(); view = null;
    const n = state.claudeRunning.filter(p => !p.hermes_internal).length;
    const wr = state.boot?.allow_writes;
    clear(main).append(emptyState('code', 'Claude Code sessions', `Every Claude Code session on this machine. ${n ? `${n} running right now. ` : ''}${wr ? 'Open one to read it and keep chatting with Claude right here, or start a new one.' : 'Open one to read its transcript.'}`));
    draw();
    return;
  }
  storage.set('last.claude', location.hash);
  const agent = route.parts[1] && /^agent-[0-9a-f]{6,64}$/.test(route.parts[1]) ? route.parts[1] : null;
  if (view && view.sid === sid && view.agent === agent && main.contains(view.root)) { draw(); return; }
  view?.destroy();
  view = new ClaudeChat(main, sid, agent, ctx);
  draw();
}

async function newSession() {
  let projects = [];
  try { projects = (await api('/api/claude/projects')).projects || []; } catch { /* free text still works */ }
  const home = state.boot?.home || '~';
  const pathIn = el('input', { class: 'input', placeholder: `${home}/my-project`, autocomplete: 'off', spellcheck: 'false', 'aria-label': 'Project folder' });
  pathIn.value = projects[0]?.path || home;
  const pick = el('select', { class: 'input', 'aria-label': 'Recent project folders' }, el('option', { value: '' }, 'Recent project folders…'),
    ...projects.map(p => el('option', { value: p.path }, `${p.label}  ·  ${timeShort(p.last_used)}`)));
  pick.addEventListener('change', () => { if (pick.value) pathIn.value = pick.value; });
  const titleIn = el('input', { class: 'input', placeholder: 'Optional', autocomplete: 'off' });
  const modeSel = el('select', { class: 'input' }, ...Object.entries(MODES).map(([k, v]) => el('option', { value: k, selected: k === storage.get('claude.mode', 'auto') ? true : null }, v)));
  const body = el('div', { class: 'stack' },
    el('div', { class: 'field' }, el('label', { text: 'Project folder' }), pick, pathIn, el('div', { class: 'faint', style: { fontSize: '12px' }, text: 'Claude works in this folder (inside your home directory) and can read and change files there.' })),
    el('div', { class: 'field' }, el('label', { text: 'Name' }), titleIn),
    el('div', { class: 'field' }, el('label', { text: 'Permission mode' }), modeSel, el('div', { class: 'faint', style: { fontSize: '12px' }, text: 'Auto runs commands itself like your terminal session; risky actions still ask you here.' })));
  const ok = await confirmDialog({ title: 'New Claude Code session', body, confirmLabel: 'Start session', iconName: 'plus' });
  if (!ok) return;
  try {
    storage.set('claude.mode', modeSel.value);
    const r = await live.cc('cc.new', { cwd: pathIn.value.trim(), title: titleIn.value.trim(), mode: modeSel.value, confirm: true }, 90000);
    toast('Session started — say hello', 'ok');
    go(`#/claude/${r.sid}`);
    setTimeout(() => load(), 800);
  } catch (e) { toast(e.message, 'err'); }
}
