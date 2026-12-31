// Owner input: cards for requests an agent made with the `ask-owner` helper (a password / key / code typed
// privately, a command to run in the owner's own terminal, or a yes/no). See server/owner_input.py.
//
// The typed value only ever lives in the password field and in the one POST that hands it to the waiting helper.
// It is never put in app state, storage, the URL, the live socket, a toast or a log. Requests are shown by label.
import { el, icon, api, app, toast, copyText, avatarFor, timeOfDay, keepClear } from './util.js';

const S = { pending: [], recent: [], terminalUrl: '', skew: 0, loaded: false };
const mounts = new Set();          // {node, profile, render}
const seen = new Set();            // request ids already announced with a toast
let tick = null;
let onChangeHooks = [];
let banner = null;

const KIND_TAG = { secret: 'Private input', terminal: 'Run in your terminal', confirm: 'Approval' };
const now = () => Date.now() / 1000 + S.skew;

export function pendingFor(profile) { return S.pending.filter(r => !profile || r.profile === profile); }
export function pendingCount() { return S.pending.length; }
export function onChange(fn) { onChangeHooks.push(fn); return () => { onChangeHooks = onChangeHooks.filter(f => f !== fn); }; }

export function apply(snap) {
  if (!snap || !Array.isArray(snap.pending)) return;
  if (typeof snap.now === 'number') S.skew = snap.now - Date.now() / 1000;
  S.terminalUrl = snap.terminal_url || '';
  const first = !S.loaded;
  S.pending = snap.pending; S.recent = snap.recent || []; S.loaded = true;
  // One toast per NEW request (not for what was already waiting when the page loaded: the banner shows those).
  const fresh = S.pending.filter(r => !seen.has(r.id));
  for (const r of fresh) seen.add(r.id);
  if (!first && fresh.length) toast(fresh.length === 1 ? `${fresh[0].label_profile} needs you: ${fresh[0].label}` : `${fresh.length} new agent requests need you`);
  for (const m of [...mounts]) { if (!m.node.isConnected) mounts.delete(m); else m.render(); }
  renderBanner();
  document.title = S.pending.length ? `(${S.pending.length}) ${app.name} · input needed` : app.name;
  for (const f of onChangeHooks) { try { f(); } catch { /* ignore */ } }
  if (S.pending.length && !tick) tick = setInterval(updateCountdowns, 1000);
  if (!S.pending.length && tick) { clearInterval(tick); tick = null; }
}

export async function refresh() {
  try { apply(await api('/api/owner-input')); } catch { /* offline: keep what we have */ }
}

/** Called once by the app shell. `onWs(type, fn)` subscribes to live-socket messages. */
export function init(onWs) {
  onWs('ws:owner_input', apply);
  onWs('live', (m) => { if (m?.connected) refresh(); });
  refresh();
}

// ------------------------------------------------------------------------------------------------ countdowns
function fmtLeft(sec) {
  sec = Math.max(0, Math.floor(sec));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;
}
function updateCountdowns() {
  for (const n of document.querySelectorAll('.oi-card[data-expires]')) {
    const left = Number(n.dataset.expires) - now();
    const c = n.querySelector('.oi-left');
    if (c) c.textContent = left > 0 ? `expires in ${fmtLeft(left)}` : 'expired';
    n.classList.toggle('oi-soon', left > 0 && left < 60);
    if (left <= 0 && !n.classList.contains('oi-expired')) {
      n.classList.add('oi-expired');
      for (const b of n.querySelectorAll('button:not(.oi-keep), input, textarea')) b.disabled = true;
      const pw = n.querySelector('input.oi-secret'); if (pw) pw.value = '';
    }
  }
}

// ------------------------------------------------------------------------------------------------ actions
async function respond(r, body, card) {
  for (const b of card.querySelectorAll('button, input, textarea')) b.disabled = true;
  card.classList.add('oi-busy');
  try {
    await api('/api/owner-input/respond', { body: { id: r.id, profile: r.profile, ...body } });
    return true;
  } catch (e) {
    toast(e.message, 'err');
    for (const b of card.querySelectorAll('button, input, textarea')) b.disabled = false;
    card.classList.remove('oi-busy');
    refresh();
    return false;
  }
}

function openTerminal(r) {
  copyText(r.command).then(ok => toast(ok ? 'Command copied. Paste it into the terminal and press Enter.' : 'Copy the command from the card, then paste it into the terminal.', ok ? 'ok' : ''));
  if (!S.terminalUrl) return;
  const narrow = matchMedia('(max-width: 820px)').matches;
  // A separate window on desktop (side by side with this card), a new tab on the phone. noopener: the terminal
  // page gets no handle back to this app.
  window.open(S.terminalUrl, 'ham-terminal', narrow ? 'noopener' : 'noopener,popup,width=980,height=640');
}

// ------------------------------------------------------------------------------------------------ card
export function card(r, { compact = false } = {}) {
  const node = el('div', { class: `oi-card oi-${r.kind}`, role: 'group', 'aria-label': `${r.label_profile} request: ${r.label}`, dataset: { id: r.id, expires: String(r.expires) } });
  const left = el('span', { class: 'oi-left', text: `expires in ${fmtLeft(r.expires - now())}` });
  node.append(el('div', { class: 'oi-head' },
    avatarFor(r.profile, r.label_profile, 'sm'),
    el('div', { class: 'oi-who' }, el('b', { text: r.label_profile }), el('span', { class: 'oi-tag', text: r.kind === 'confirm' && !r.approval ? 'Question' : KIND_TAG[r.kind] || r.kind })),
    el('span', { class: 'spacer' }), icon('clock'), left));
  node.append(el('div', { class: 'oi-label', text: r.label }));
  if (r.purpose) node.append(el('div', { class: `oi-purpose${r.approval ? ' oi-action' : ''}`, text: r.purpose, tabindex: r.approval ? '0' : null }));

  if (r.kind === 'secret') {
    const input = el('input', { class: 'input oi-secret', type: 'password', autocomplete: 'off', autocapitalize: 'off', autocorrect: 'off',
      spellcheck: 'false', 'data-lpignore': 'true', 'data-1p-ignore': 'true', 'aria-label': `Value for: ${r.label}`, placeholder: 'Type it here — it goes only to the waiting command' });
    const eye = el('button', { class: 'icon-btn oi-eye', type: 'button', title: 'Show', 'aria-label': 'Show the value', 'aria-pressed': 'false' }, icon('eye'));
    eye.addEventListener('click', () => {
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      eye.setAttribute('aria-pressed', show ? 'true' : 'false');
      eye.title = show ? 'Hide' : 'Show'; eye.setAttribute('aria-label', show ? 'Hide the value' : 'Show the value');
      eye.classList.toggle('on', show);
      input.focus();
    });
    const submit = el('button', { class: 'btn primary oi-submit', type: 'submit' }, icon('check'), 'Submit');
    const cancel = el('button', { class: 'btn ghost oi-cancel', type: 'button' }, 'Cancel');
    const form = el('form', { class: 'oi-form', autocomplete: 'off' }, el('div', { class: 'oi-field' }, input, eye), el('div', { class: 'oi-actions' }, cancel, submit));
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (!input.value) { input.focus(); return; }
      const ok = await respond(r, { action: 'secret', secret: input.value }, node);
      input.value = ''; input.type = 'password';
      if (ok) toast('Sent to the waiting command. It was not added to the chat.', 'ok');
    });
    cancel.addEventListener('click', async () => { input.value = ''; if (await respond(r, { action: 'cancel' }, node)) toast('Request cancelled'); });
    node.append(form,
      el('div', { class: 'oi-note' }, icon('info'), el('span', { text: 'Goes straight to the command that asked. It never enters the chat, the agent’s context or any log.' })));
  } else if (r.kind === 'terminal') {
    const code = el('pre', { class: 'out wrap oi-cmd', text: r.command });
    const copy = el('button', { class: 'btn sm', type: 'button' }, icon('copy'), 'Copy');
    copy.addEventListener('click', async () => { const ok = await copyText(r.command); toast(ok ? 'Command copied' : 'Copy failed: select the text instead', ok ? 'ok' : 'err'); });
    const run = el('button', { class: 'btn primary oi-run', type: 'button' }, icon(S.terminalUrl ? 'terminal' : 'copy'), S.terminalUrl ? 'Run in terminal' : 'Copy command');
    run.addEventListener('click', () => { openTerminal(r); node.classList.add('oi-opened'); });
    const out = el('textarea', { class: 'editor oi-output', rows: '4', spellcheck: 'false', placeholder: 'Optional: paste the last few lines of output to share with the agent. Never paste a password.' });
    const share = el('details', { class: 'oi-share' }, el('summary', { text: 'Share some output (optional)' }), out);
    const worked = el('button', { class: 'btn primary oi-done', type: 'button' }, icon('check'), 'Done, it worked');
    const failed = el('button', { class: 'btn danger oi-failed', type: 'button' }, 'It failed');
    const cancel = el('button', { class: 'btn ghost oi-cancel', type: 'button' }, 'Cancel');
    worked.addEventListener('click', async () => { if (await respond(r, { action: 'done', ok: true, output: out.value }, node)) toast('Told the agent it worked', 'ok'); });
    failed.addEventListener('click', async () => { if (await respond(r, { action: 'done', ok: false, output: out.value }, node)) toast('Told the agent it failed'); });
    cancel.addEventListener('click', async () => { if (await respond(r, { action: 'cancel' }, node)) toast('Request cancelled'); });
    node.append(
      el('div', { class: 'oi-cmdwrap' }, code, el('div', { class: 'oi-cmdbar' }, copy)),
      el('ol', { class: 'oi-steps' },
        el('li', { text: S.terminalUrl ? 'Run in terminal opens your web terminal and copies the command.' : 'Copy the command and open a terminal on the computer Hermes runs on.' }),
        el('li', { text: 'Paste it at the prompt, check it, press Enter. Type any password straight into that prompt.' }),
        el('li', { text: r.watch_for ? `It is done when you see: “${r.watch_for}”. Then come back and press Done.` : 'When it finishes, come back here and press Done or It failed.' })),
      share,
      el('div', { class: 'oi-actions' }, cancel, failed, run, worked));
  } else {
    const yes = el('button', { class: 'btn primary oi-yes', type: 'button' }, r.approval ? 'Approve' : 'Yes');
    const no = el('button', { class: `btn oi-no ${r.approval ? 'danger' : ''}`, type: 'button' }, r.approval ? 'Deny' : 'No');
    yes.addEventListener('click', async () => { if (await respond(r, { action: 'confirm', answer: true }, node) && r.approval) toast('Approved, once', 'ok'); });
    no.addEventListener('click', () => respond(r, { action: 'confirm', answer: false }, node));
    node.append(el('div', { class: 'oi-actions' }, no, yes));
  }
  if (compact) node.classList.add('compact');
  return node;
}

function sync(container, list) {
  // Keyed: an existing card (with whatever is typed in it) is never rebuilt while its request is pending.
  const want = new Set(list.map(r => r.id));
  for (const n of [...container.children]) if (!want.has(n.dataset.id)) n.remove();
  const have = new Map([...container.children].map(n => [n.dataset.id, n]));
  let ref = container.firstChild;
  for (const r of list) {
    let n = have.get(r.id);
    if (!n) { n = card(r); container.insertBefore(n, ref); } else if (n !== ref) container.insertBefore(n, ref);
    ref = n.nextSibling;
  }
}

/** Mount the cards of one agent's pending requests into `container` (e.g. above a chat's composer). */
export function mountFor(container, profile) {
  const m = { node: container, profile, render: () => sync(container, pendingFor(profile)) };
  mounts.add(m);
  container.classList.add('oi-mount');
  m.render();
  renderBanner();
  return () => { mounts.delete(m); renderBanner(); };
}

// ------------------------------------------------------------------------------------------------ banner + dialog
function shownInChat() {
  const ids = new Set();
  for (const m of mounts) if (m.node.isConnected) for (const r of pendingFor(m.profile)) ids.add(r.id);
  return ids;
}

function renderBanner() {
  const inChat = shownInChat();
  const elsewhere = S.pending.filter(r => !inChat.has(r.id));
  if (!elsewhere.length) { banner?.remove(); banner = null; return; }
  const first = elsewhere[0];
  const text = elsewhere.length === 1 ? `${first.label_profile} needs you: ${first.label}` : `${elsewhere.length} agent requests need you`;
  if (!banner) {
    banner = el('button', { class: 'oi-banner', type: 'button' });
    banner.addEventListener('click', () => openDialog());
    document.body.append(banner);
    keepClear();
  }
  if (banner.dataset.sig !== text) {
    banner.dataset.sig = text;
    banner.replaceChildren(icon('keyboard'), el('span', { class: 'oi-bt', text }), el('span', { class: 'oi-open', text: 'Open' }));
  }
}

let dlg = null;
export function openDialog() {
  if (dlg) return;
  const list = el('div', { class: 'oi-list' });
  const recent = el('div', { class: 'oi-recent' });
  const close = el('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close' }, icon('x'));
  const box = el('div', { class: 'dialog wide oi-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Agent requests' },
    el('div', { class: 'dh' }, icon('keyboard'), el('span', { text: 'Agent requests' }), el('span', { class: 'spacer' }), close), el('div', { class: 'db' }, list, recent));
  const scrim = el('div', { class: 'scrim' }, box);
  document.getElementById('overlay-root').append(scrim);
  const render = () => {
    sync(list, S.pending);
    if (!S.pending.length && !list.querySelector('.empty')) list.append(el('div', { class: 'empty', style: { height: 'auto', padding: '18px' } }, el('p', { text: 'Nothing is waiting for you.' })));
    else if (S.pending.length) list.querySelector('.empty')?.remove();
    recent.replaceChildren(...(S.recent.length ? [el('div', { class: 'oi-rh', text: 'Recent' }), ...S.recent.slice(0, 8).map(x =>
      el('div', { class: `oi-ritem st-${x.status}` }, el('b', { text: x.label_profile }), el('span', { class: 'oi-rl', text: x.label }),
        el('span', { class: 'oi-rs', text: x.status }), el('span', { class: 'faint', text: timeOfDay(x.finished) })))] : []));
  };
  // sync() matches children by data-id, so the empty note must not be mistaken for a card
  const m = { node: list, profile: null, render };
  mounts.add(m);
  render();
  const shut = () => { mounts.delete(m); scrim.remove(); dlg = null; document.removeEventListener('keydown', onKey, true); renderBanner(); };
  const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); shut(); } };
  document.addEventListener('keydown', onKey, true);
  close.addEventListener('click', shut);
  scrim.addEventListener('mousedown', (e) => { if (e.target === scrim) shut(); });
  dlg = { shut };
  setTimeout(() => box.querySelector('input.oi-secret, .oi-run')?.focus(), 30);
}

/** Small top-bar pill (key icon + count); null when nothing is waiting. */
export function topPill() {
  if (!S.pending.length) return null;
  const n = S.pending.length;
  const p = el('button', { class: 'pill oi-pill', type: 'button', title: `${n} agent request${n > 1 ? 's' : ''} waiting for you`, 'aria-label': `${n} agent requests waiting` },
    icon('keyboard'), el('span', { text: String(n) }));
  p.addEventListener('click', () => openDialog());
  return p;
}

export const _state = S; // tests
