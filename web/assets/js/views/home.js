// Home: talk to an agent in one tap, see who is busy, jump anywhere. `renderLive` is the Live page: the same
// call list on its own, reached from the main navigation.
import { el, icon, clear, ago, avatarFor, platformLabel, api, app } from '../util.js';
import { state, on, hermesUp } from '../app.js';
import { talkButton, NEEDS_HTTPS } from '../talk.js';
import { liveCallSupported } from '../live_call.js';
import { updateCard } from '../updates.js';

export const hasList = false;
export const hasDetail = () => true;
export function renderList() { }

let unsubs = [], timer = null, draw = null, recent = null;
export function leave() { unsubs.forEach(u => u()); unsubs = []; clearInterval(timer); draw = null; }

function agentState(a) {
  if (!hermesUp(a.id)) return ['amber', a.server ? `${a.server.name} is not connected` : 'Hermes is not connected'];
  if (state.status?.watches?.[`${a.id}:${a.chat?.id}`]?.running || recent?.find(s => s.profile === a.id && s.chat_pinned)?.turn_running) return ['accent pulse', 'Working'];
  const conn = state.status?.gateway?.chat?.[a.id];
  if (conn && conn.state !== 'connected') return ['amber', `${platformLabel(conn.platform)} ${conn.state || 'offline'}`];
  return ['green', a.chat ? `${platformLabel(a.chat.source)} · ${ago(a.chat.last_activity_at || a.chat.started_at)}` : 'Ready'];
}

function voiceNote() {
  if (!liveCallSupported()) return el('p', { class: 'talk-note', text: NEEDS_HTTPS });
  const v = state.boot?.voice;
  if (v && !v.ready) return el('p', { class: 'talk-note' }, 'No voice is set up yet, so answers are only shown as text. ', el('a', { href: '#/settings', text: 'Add a voice in Settings' }), '.');
  return null;
}

export function talkPanel() {
  const agents = state.boot?.agents || [];
  return el('section', { class: 'talk-hero', 'aria-label': 'Live call' },
    el('header', null, el('div', { class: 'orb' }, icon('phone')), el('div', null, el('h2', { text: 'Talk live' }), el('p', { text: 'Hands-free, back and forth. Just start talking.' }))),
    el('div', { class: 'talk-list' }, agents.map(a => {
      const [dot, text] = agentState(a);
      return el('div', { class: 'talk-row' }, avatarFor(a.id, a.label),
        el('a', { class: 'who', href: `#/chats/${a.id}`, title: `Open the chat with ${a.label}` }, el('b', { text: a.label }), el('span', null, el('i', { class: `dot ${dot}`, style: { marginRight: '6px' } }), text)),
        talkButton(a.id));
    })),
    agents.length ? voiceNote() : el('p', { class: 'talk-note', text: 'No agents are shown. Turn one on in Settings.' }));
}

const TILES = [
  ['chats', 'chat', 'Chats', 'Every conversation'], ['cron', 'calendar', 'Scheduled jobs', 'What runs by itself'],
  ['caps', 'layers', 'Capabilities', 'Skills, tools, plugins'], ['manage', 'sliders', 'Manage', 'Memory, config, logs'],
  ['claude', 'code', 'Claude Code', 'Coding sessions', 'claude_code'], ['agentline', 'swap', 'Agent Line', 'What agents tell each other', 'agent_line'],
  ['settings', 'gear', 'Settings', 'Names, voice, password'],
];

export function renderMain(main) {
  leave();
  draw = () => {
    const hour = new Date().getHours();
    const rows = (recent || []).filter(s => !s.machine && !s.chat_pinned && s.source !== 'subagent').slice(0, 5);
    clear(main).append(el('div', { class: 'pane-body' }, el('div', { class: 'home' },
      el('h1', { text: hour < 5 ? 'Good night' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening' }),
      el('p', { class: 'lead-text', text: `${app.name} is ${state.gatewayConnected ? 'ready' : 'offline: the Hermes gateway is not running'}.` }),
      updateCard(),
      talkPanel(),
      rows.length ? el('div', { class: 'section-title', text: 'Recent conversations' }) : null,
      rows.length ? el('div', { class: 'home-recent' }, rows.map(s => el('a', { class: 'item', href: `#/chats/${s.profile}/${encodeURIComponent(s.id)}` },
        el('span', { class: 'lead' }, el('span', { class: `dot ${s.turn_running ? 'accent pulse' : s.ended_at ? 'grey' : 'green'}` })),
        el('span', { class: 't', text: s.title || s.preview || 'Untitled' }), el('span', { class: 'when', text: ago(s.last_at) }),
        el('span', { class: 'meta' }, el('span', { class: 'ell', text: `${state.boot.profiles.find(p => p.id === s.profile)?.label || s.profile} · ${platformLabel(s.source)}` }))))) : null,
      el('div', { class: 'section-title', text: 'Everything else' }),
      el('div', { class: 'home-tiles' }, TILES.filter(t => !t[4] || state.boot?.features?.[t[4]]).map(([id, ic, name, text]) =>
        el('a', { class: 'home-tile', href: `#/${id}` }, icon(ic), el('div', null, el('b', { text: name }), el('span', { text }))))))));
  };
  start();
}

export function renderLive(main) {
  leave();
  draw = () => clear(main).append(el('div', { class: 'pane-body' }, el('div', { class: 'home' },
    el('h1', { text: 'Live' }), el('p', { class: 'lead-text', text: 'Tap Talk and speak normally. Pause to let the agent answer, talk over it to interrupt. The words also appear in the chat.' }),
    talkPanel(),
    el('div', { class: 'section-title', text: 'Good to know' }),
    el('div', { class: 'card', style: { fontSize: '13px', color: 'var(--text-2)' } },
      el('p', { style: { margin: '0 0 8px' }, text: 'Approvals and private questions always need a tap. Saying “yes” never approves anything.' }),
      el('p', { style: { margin: '0 0 8px' }, text: 'Speech is turned into text on the server by Hermes. The voice is chosen in Settings.' }),
      el('p', { style: { margin: 0 }, text: 'Use headphones if the agent keeps interrupting itself.' })))));
  start();
}

function start() {
  const again = () => draw?.();
  draw();
  const load = () => api('/api/hermes/sessions?profile=all').then(r => { recent = r.sessions; again(); }).catch(() => {});
  load();
  for (const ev of ['boot', 'status', 'ws:gateway', 'update']) unsubs.push(on(ev, again));
  unsubs.push(on('ws:sessions_changed', load));
}
