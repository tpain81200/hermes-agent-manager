// "A newer version is out": a card on Home, a pill at the top and a part of Settings (server/updates.py). The web app is
// a part of the server, so here only the server can be behind.
import { el, icon, api, toast, storage, ago } from './util.js';
import { confirmDialog } from './ui.js';
import { state, emit, go, renderTop, refreshBoot } from './app.js';

const ACTIVE = ['preparing', 'installing', 'starting'];
const info = () => state.boot?.update || {};
const job = () => info().job || null;
const running = () => busy || ACTIVE.includes(job()?.state);
let busy = false, step = '', problem = '';

export const behind = () => !!info().server?.behind;
const hidden = () => storage.get('update.hide', '') === info().server?.latest;
const changed = () => { renderTop(); emit('update'); };

const RESTART = 'This version also needs a restart of the Hermes gateway afterwards. The app does not do that: run hermes gateway restart on the server when no agent is working.';
const words = () => `Only the server needs the update: it runs ${info().server.version}. The web app is part of it, so there is nothing to install on this device.`;

export function changelogLink() {
  const url = info().changelog || '';
  return url.startsWith('https://') ? el('a', { class: 'btn sm ghost', href: url, target: '_blank', rel: 'noopener noreferrer' }, icon('external'), 'See changelog on GitHub') : null;
}

export function updateButton() {
  const b = el('button', { class: 'btn sm primary', type: 'button', disabled: running() || null }, running() ? 'Updating…' : 'Update server');
  b.addEventListener('click', updateServer);
  return b;
}

export async function updateServer() {
  if (running()) return;
  const s = info().server || {};
  const yes = await confirmDialog({ title: `Update the server to ${s.latest || 'the newest version'}?`, confirmLabel: 'Update server',
    body: el('div', null, el('p', { style: { margin: '0 0 8px' }, text: 'The app is away for a moment, usually less than a minute. Agents go on working. Live calls and Claude Code sessions that run in this app end.' }),
      el('p', { style: { margin: '0 0 8px' }, text: 'If the new version does not start, the server goes back to the one it has now.' }), s.gateway_restart ? el('p', { style: { margin: 0 }, text: RESTART }) : null) });
  if (!yes || running()) return;
  busy = true; problem = ''; step = 'Looking at the new version'; changed();
  try { state.boot.update = await api('/api/updates/server', { body: { confirm: true } }); }
  catch (e) { busy = false; problem = e.message; changed(); return; }
  follow();
}

/** Until it is over, also while the server is away. */
async function follow() {
  busy = true;
  const again = info().server?.gateway_restart;
  for (let i = 0; i < 800; i++) {
    const j = job();
    if (j && !ACTIVE.includes(j.state)) {
      busy = false;
      if (j.state === 'done') { storage.set('update.done', { version: j.to, again }); location.reload(); return; }
      problem = j.error; changed();
      return;
    }
    step = j?.step || step; changed();
    await new Promise(r => setTimeout(r, 1500));
    try { state.boot.update = await api('/api/updates'); } catch { step = 'The server is starting again'; }
  }
  busy = false; problem = 'The server did not come back. Look at it on the computer it runs on: ./ham logs'; changed();
}

const note = () => (running() ? el('p', { class: 'up-note', role: 'status' }, el('i', { class: 'dot accent pulse' }), ` ${step || job()?.step || 'Updating'}…`)
  : problem ? el('p', { class: 'up-note err', role: 'alert', text: problem }) : null);

/** On Home, until it is installed or put away. */
export function updateCard() {
  if (!running() && !problem && (!behind() || hidden())) return null;
  const s = info().server || {};
  const later = el('button', { class: 'btn sm ghost', type: 'button' }, 'Later');
  later.addEventListener('click', () => { storage.set('update.hide', s.latest); problem = ''; changed(); });
  return el('section', { class: 'card update-card', 'aria-label': 'Update' },
    el('div', { class: 'up-head' }, icon('refresh'), el('b', { text: behind() ? `Version ${s.latest} is out` : 'Update' })),
    behind() ? el('p', { text: words() }) : null, behind() && s.gateway_restart ? el('p', { text: RESTART }) : null, note(),
    el('div', { class: 'up-actions' }, behind() ? updateButton() : null, changelogLink(), running() ? null : later));
}

export function updatePill() {
  if (!behind() && !running()) return null;
  const p = el('button', { class: 'pill oi-pill update-pill', type: 'button', title: running() ? 'The server is being updated' : `Version ${info().server.latest} is out`, 'aria-label': 'Update' }, icon('refresh'), el('span', { text: running() ? 'Updating' : 'Update' }));
  p.addEventListener('click', () => go('#/home'));
  if (hidden() && !running()) return null;
  return p;
}

export function updatesPart(s, save, row, button, section, seg) {
  const root = el('div', { id: 'updates' });
  const paint = () => {
    const u = info(), v = u.server || {}, j = job();
    const now = !u.check ? 'Not looking for updates.' : u.error ? u.error : behind() ? `Version ${v.latest} is out. ${words()}` : v.latest ? 'This is the newest version.' : 'Not looked yet.';
    const last = j && !running() ? (j.state === 'done' ? `Last update: ${j.from} to ${j.to}, ${ago(j.at)}.` : `The last update (${j.from} to ${j.to}, ${ago(j.at)}) did not work. ${j.error}`) : null;
    root.replaceChildren(section('Updates'),
      row(`Server ${v.version || state.boot?.version || ''}`, el('div', null, now, u.check && u.checked_at ? ` Looked ${ago(u.checked_at)}.` : '', behind() && v.gateway_restart ? el('p', { text: RESTART }) : null, u.blocked && behind() ? el('p', { class: 'up-blocked', text: u.blocked }) : null, last ? el('p', { text: last }) : null, note()),
        behind() || running() ? updateButton() : null,
        u.check && !running() ? button('Check now', async () => { try { state.boot.update = await api('/api/updates/check', { body: {} }); changed(); } catch (e) { toast(e.message, 'err'); } }) : null, changelogLink()),
      row('Look for updates', 'Asks the place this copy was installed from (GitHub) at most every six hours whether there is a newer version. Nothing about you, your agents or this server is sent.',
        seg([[true, 'On'], [false, 'Off']], s.update_check, async (on) => { if (await save({ update_check: on }, { redraw: false })) { await refreshBoot(); load(); } })));
  };
  const load = () => api('/api/updates').then(u => { state.boot.update = u; paint(); }).catch(() => {});
  paint(); load();
  root.paint = paint;
  return root;
}

/** At the start of the page: say that it worked, or go on watching. */
export function initUpdates() {
  const done = storage.get('update.done', null);
  if (done) { storage.set('update.done', null); toast(`The server now runs ${done.version}.${done.again ? ' Restart the Hermes gateway when no agent is working.' : ''}`, 'ok'); }
  if (ACTIVE.includes(job()?.state)) follow();
}
