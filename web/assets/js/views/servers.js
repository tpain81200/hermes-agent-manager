// Settings, Servers: other Hermes Agent Manager servers whose agents appear here too. This page only talks to its own
// server, which signs in to the others and keeps those sign-ins to itself (server/servers.py).
import { el, clear, api, toast } from '../util.js';
import { confirmDialog, promptDialog } from '../ui.js';
import { on, refreshBoot, state } from '../app.js';

const STATE = { online: ['green', 'connected'], offline: ['red', 'offline'], sign_in: ['amber', 'sign in again'], connecting: ['amber', 'connecting…'] };
let stop = null; // only one such page is open at a time

export function serversPart(row, button, message, section) {
  const list = el('div'), form = el('div'), root = el('div', { id: 'servers' }, section('Servers', 'agents from other computers'), list, form);
  const field = (label, attrs = {}) => el('input', { class: 'input', 'aria-label': label, placeholder: label, autocomplete: 'off', spellcheck: 'false', autocapitalize: 'off', ...attrs });
  const enter = (input, b) => input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); b.click(); } });

  const paint = (servers) => clear(list).append(...servers.map((s) => {
    const [dot, text] = STATE[s.state] || STATE.offline;
    const what = s.state === 'online' ? `${s.hermes ? text : 'connected, but Hermes is not running there'} · ${s.agents} agent${s.agents === 1 ? '' : 's'}` : s.error || text;
    const r = row(s.name, el('span', null, el('i', { class: `dot ${dot}`, style: { marginRight: '6px' } }), `${s.url} · ${what}`),
      s.state === 'sign_in' ? button('Sign in', () => begin({ id: s.id }), 'primary') : null,
      s.state === 'offline' ? button('Try again', () => send('/api/servers/retry', {})) : null,
      button('Rename', async () => {
        const v = await promptDialog({ title: 'Rename this server', confirmLabel: 'Save', fields: [{ name: 'name', label: 'Name', value: s.name }] });
        if (v?.name?.trim()) await send('/api/servers/rename', { id: s.id, name: v.name.trim() });
      }),
      button('Remove', async () => {
        if (await confirmDialog({ title: `Remove ${s.name}?`, body: 'Its agents disappear here, and this server signs out there. Nothing is deleted on that server.', confirmLabel: 'Remove', danger: true })) await send('/api/servers/remove', { id: s.id });
      }));
    r.dataset.server = s.id;
    return r;
  }));
  const send = async (path, body) => { try { paint((await api(path, { body })).servers); await refreshBoot(); } catch (e) { toast(e.message, 'err'); } };

  const start = () => {
    const url = field('agents.example.com', { type: 'url', inputmode: 'url', 'aria-label': 'Address of the other server' }), note = message();
    const b = button('Connect', () => begin({ url: url.value }, note), 'primary');
    enter(url, b);
    clear(form).append(row('Add a server', 'The https:// address of another Hermes Agent Manager. Its agents then appear next to yours. You need the password of that server.', url, b, note));
  };
  const cancel = () => button('Cancel', start, 'ghost');

  async function begin(what, note) {
    note?.say('Connecting…');
    try { step(await api('/api/servers/check', { body: what })); }
    catch (e) { note ? note.say(e.message, 'err') : toast(e.message, 'err'); }
  }
  /** What is needed next: the code of a page in front of that server, its password, or nothing more. */
  function step(s) {
    const note = message();
    if (s.error) note.say(s.error, 'err');
    if (s.step === 'code') {
      const code = field(s.label || 'Code', { inputmode: s.digits ? 'numeric' : null, maxlength: s.digits || 200, autocomplete: 'one-time-code' });
      const b = button('Continue', async () => {
        note.say('Checking…');
        try { step(await api('/api/servers/code', { body: { attempt: s.attempt, code: code.value } })); } catch (e) { note.say(e.message, 'err'); }
      }, 'primary');
      enter(code, b);
      clear(form).append(row(s.title || 'Code', `A page in front of ${s.url} asks for this first.`, code, b, cancel(), note));
      code.focus();
      return;
    }
    const again = state.boot?.servers?.some((x) => x.url === s.url);
    const pw = field('Password', { type: 'password', autocomplete: 'off', maxlength: '200' }), name = field('Name', { maxlength: '40' });
    name.value = s.name;
    const b = button(again ? 'Sign in' : 'Add', async () => {
      note.say('Signing in…');
      try {
        const out = await api('/api/servers/add', { body: { attempt: s.attempt, password: pw.value, name: name.value } });
        pw.value = ''; toast(again ? 'Signed in' : 'Server added', 'ok'); paint(out.servers); start(); await refreshBoot();
      } catch (e) { pw.value = ''; note.say(e.message, 'err'); }
    }, 'primary');
    enter(pw, b);
    clear(form).append(row(again ? `Sign in to ${s.name}` : 'Almost there', `${s.url}. The password is only used once, to sign in; this server then keeps its own sign-in, which you can end on that server at any time.`,
      again ? null : name, s.step === 'password' ? pw : null, b, cancel(), note));
    (s.step === 'password' ? pw : b).focus();
  }

  stop?.();
  stop = on('ws:servers', (m) => { if (root.isConnected) paint(m.servers); });
  paint(state.boot?.servers || []);
  api('/api/servers').then((r) => paint(r.servers)).catch(() => {});
  start();
  return root;
}
