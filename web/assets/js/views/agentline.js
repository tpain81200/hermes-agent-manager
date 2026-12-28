// Agent Line: the agent-to-agent (A2A) conversations between the Hermes agents, one line per pair of agents.
// Read-only. The list and the open transcript refresh every few seconds while this tab is open.
import { el, icon, clear, morphChildren, reconcile, api, ago, timeShort, timeOfDay, fullStamp, dateLong, sameDay,
  emptyState, skeletonList, storage, avatarFor, copyButton, num, app } from '../util.js';
import { renderMarkdown } from '../md.js';
import { go } from '../app.js';

export const hasList = true;
export const hasDetail = (route) => route.parts.length > 0;

const POLL_MS = 4000;
let data = null;
let listTimer = null;
let view = null;

// The first agent in your list sits on the right, like "you" in a chat; the other one on the left.
function rightSide(agents) {
  const ids = agents.map(a => a.id);
  return app.agents.find(id => ids.includes(id)) || ids[1];
}

export function renderList(container) {
  const refresh = el('button', { class: 'icon-btn sm', type: 'button', title: 'Refresh', 'aria-label': 'Refresh' }, icon('refresh'));
  refresh.addEventListener('click', () => { load(); view?.load(); });
  container.append(
    el('div', { class: 'list-head' }, el('div', { class: 'list-title' }, el('h2', { text: 'Agent Line' }), refresh),
      el('div', { class: 'faint', style: { fontSize: '12px' }, text: 'Conversations the agents have with each other (A2A), read-only.' })),
    el('div', { class: 'list-body', id: 'al-list' }, skeletonList(3)));
  clearInterval(listTimer);
  listTimer = setInterval(() => { if (!document.hidden) load(); }, POLL_MS);
  load();
}

export function leave() { clearInterval(listTimer); listTimer = null; view?.destroy(); view = null; }

async function load() {
  try {
    data = await api('/api/agentline');
    draw();
  } catch (e) {
    const b = document.getElementById('al-list');
    if (b && !data) clear(b).append(emptyState('alert', 'Couldn’t load the Agent Line', e.message));
  }
}

function pairTitle(p) { return p.agents.map(a => a.label).join(' ↔ '); }

function pairAvatars(agents, size = 'sm') {
  return el('span', { class: 'al-avatars' }, agents.map(a => avatarFor(a.id, a.label, size)));
}

function draw() {
  const target = document.getElementById('al-list');
  if (!target || !data) return;
  const sel = view?.pair || null;
  const body = document.createElement('div');
  if (!data.pairs.length) {
    body.append(el('div', { class: 'empty', style: { height: 'auto', padding: '30px 10px' } },
      el('p', { text: 'No agent conversations yet. When one agent messages another over A2A, the pair shows up here.' })));
  }
  for (const p of data.pairs) {
    const waiting = p.waiting;
    body.append(el('a', { class: `item al-pair ${sel === p.pair ? 'selected' : ''}`, href: `#/agentline/${encodeURIComponent(p.pair)}`, title: pairTitle(p), 'data-key': p.pair },
      el('span', { class: 'lead' }, pairAvatars(p.agents)),
      el('span', { class: 't', text: pairTitle(p) }),
      el('span', { class: 'when', title: fullStamp(p.last_at), text: timeShort(p.last_at) }),
      el('span', { class: 'meta' },
        waiting ? el('span', { class: 'tag amber', title: `Waiting for ${waiting.label}’s reply`, text: 'working' }) : null,
        el('span', { class: 'ell', text: `${p.last.from_label}: ${p.last.text}` })),
      el('span', { class: 'meta al-count' }, el('span', { class: 'ell', text: `${num(p.count)} messages${p.contexts > 1 ? ` · ${p.contexts} threads` : ''}` }))));
  }
  morphChildren(target, [...body.childNodes]);
}

export function renderMain(main, route) {
  const pair = route.parts[0];
  if (!pair) {
    view?.destroy(); view = null;
    const n = data?.pairs?.length;
    clear(main).append(emptyState('swap', 'Agent Line', n === 0
      ? 'No agent-to-agent conversations yet. When your agents message each other, the conversation appears here.'
      : 'What the agents say to each other. Pick a pair to read their conversation; it updates live while open.'));
    draw();
    return;
  }
  storage.set('last.agentline', location.hash);
  if (view && view.pair === pair && main.contains(view.root)) { draw(); return; }
  view?.destroy();
  view = new LineView(main, pair);
  draw();
}

class LineView {
  constructor(main, pair) {
    this.pair = pair;
    this.data = null;
    this.atBottom = true;
    const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
    back.addEventListener('click', () => go('#/agentline'));
    this.avEl = el('span', { class: 'al-head-av' });
    this.titleEl = el('h1', { text: 'Loading…' });
    this.subEl = el('div', { class: 'subline' });
    this.actionsEl = el('div', { class: 'actions' });
    this.inner = el('div', { class: 'thread-inner' }, el('div', { class: 'skel skel-line', style: { width: '40%' } }), el('div', { class: 'skel skel-line', style: { width: '70%' } }));
    this.thread = el('div', { class: 'thread', role: 'log', 'aria-live': 'polite' }, this.inner);
    this.thread.addEventListener('scroll', () => { const t = this.thread; this.atBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 80; });
    this.root = el('div', { class: 'al-view', style: { display: 'flex', flexDirection: 'column', flex: '1', minHeight: '0' } },
      el('div', { class: 'pane-head' }, back, this.avEl, el('div', { class: 'titles' }, this.titleEl, this.subEl), this.actionsEl),
      el('div', { style: { position: 'relative', flex: '1', minHeight: '0', display: 'flex', flexDirection: 'column' } }, this.thread));
    clear(main).append(this.root);
    this.timer = setInterval(() => { if (!document.hidden) this.load(); }, POLL_MS);
    this.load(true);
  }

  destroy() { clearInterval(this.timer); this.timer = null; this.root.remove(); }

  async load(initial) {
    let d;
    try { d = await api(`/api/agentline/${encodeURIComponent(this.pair)}`); } catch (e) {
      if (!this.data) clear(this.inner).append(emptyState(e.status === 404 ? 'swap' : 'alert', e.status === 404 ? 'No conversation here' : 'Couldn’t load the conversation', e.status === 404 ? 'These two agents haven’t talked to each other (or the logs were removed).' : e.message));
      return;
    }
    if (!this.timer) return; // destroyed meanwhile
    this.data = d;
    this.renderHead();
    this.renderThread(initial);
  }

  renderHead() {
    const d = this.data;
    const title = d.agents.map(a => a.label).join(' ↔ ');
    if (this.titleEl.textContent !== title) this.titleEl.textContent = title;
    if (!this.avEl.childNodes.length) this.avEl.append(pairAvatars(d.agents, ''));
    const sub = el('div');
    sub.append(el('span', { class: 'tag', text: 'A2A' }), el('span', { text: `${num(d.count)} messages` }),
      el('span', { class: 'hide-sm', text: d.contexts.length > 1 ? `${d.contexts.length} threads` : (d.contexts[0] || '') }),
      el('span', { class: 'hide-sm', text: 'read-only' }));
    if (d.waiting) sub.append(el('span', { class: 'tag amber', text: `${d.waiting.label} is working` }));
    morphChildren(this.subEl, [...sub.childNodes]);
    const acts = el('div');
    for (const s of d.sessions || []) {
      acts.append(el('a', { class: 'btn sm', href: `#/chats/${encodeURIComponent(s.profile)}/${encodeURIComponent(s.id)}`, title: `Open ${s.profile}’s full session with tool calls: ${s.title || s.id}`, 'data-key': s.id }, icon('external'), el('span', { class: 'hide-sm', text: 'Full session' })));
    }
    morphChildren(this.actionsEl, [...acts.childNodes]);
  }

  renderThread(initial) {
    const d = this.data;
    const right = rightSide(d.agents);
    const items = [];
    let prev = null;
    for (const m of d.messages) {
      if (m.ts && (!prev || !sameDay(prev, m.ts))) { const label = dateLong(m.ts); items.push({ key: `day:${label}`, sig: label, render: () => el('div', { class: 'day-sep', text: label }) }); }
      prev = m.ts || prev;
      items.push({ key: m.key, sig: `${m.text.length}|${m.ts}`, render: () => bubble(m, m.from === right) });
    }
    if (!d.messages.length) items.push({ key: 'empty', sig: '', render: () => emptyState('swap', 'Nothing said yet', '') });
    if (d.waiting) {
      const w = d.waiting;
      items.push({ key: `wait:${w.since}`, sig: w.agent, render: () => el('div', { class: `msg al ${w.agent === right ? 'al-right' : 'al-left'}` },
        el('div', { class: 'gutter' }, avatarFor(w.agent, w.label, 'sm')),
        el('div', { class: 'body' }, el('div', { class: 'al-from faint', text: `${w.label} is working on a reply…` }), el('div', { class: 'typing', 'aria-label': 'Working' }, el('i'), el('i'), el('i')))) });
    }
    const stick = initial || this.atBottom;
    reconcile(this.inner, items, { animateNew: !initial });
    if (stick) requestAnimationFrame(() => { this.thread.scrollTop = this.thread.scrollHeight; });
  }
}

function bubble(m, isRight) {
  const head = el('div', { class: 'al-from' }, el('strong', { text: m.from_label }), el('span', { class: 'faint', text: ` → ${m.to_label}` }),
    m.kind === 'request' ? el('span', { class: 'tag', text: 'message' }) : el('span', { class: 'tag accent', text: 'reply' }));
  const content = el('div', { class: 'content' }, renderMarkdown(m.text || ''));
  const stamp = el('div', { class: 'stamp' },
    el('span', { title: `${fullStamp(m.ts)} · ${m.context} · from ${m.sources.join(', ')}`, text: timeOfDay(m.ts) || ago(m.ts) }),
    m.truncated ? el('span', { class: 'tag amber', text: 'truncated' }) : null,
    el('span', { class: 'tools-row' }, copyButton(() => m.text || '')));
  return el('div', { class: `msg al ${isRight ? 'al-right' : 'al-left'}`, 'data-from': m.from },
    el('div', { class: 'gutter' }, avatarFor(m.from, m.from_label, 'sm')),
    el('div', { class: 'body' }, head, el('div', { class: 'al-bubble' }, content), stamp));
}
