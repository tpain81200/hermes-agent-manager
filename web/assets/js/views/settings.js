// Settings. "This browser" is kept in the browser; everything else is saved on the server (server/routes_settings.py).
import { el, icon, clear, api, storage, ago, debounce, toast, avatarFor, pictureOf } from '../util.js';
import { confirmDialog } from '../ui.js';
import { state, on, setTheme, renderTop, refreshBoot } from '../app.js';
import { autoplayEnabled, setAutoplayEnabled } from '../voice.js';
import { livePrefs } from '../live_call.js';
import { noticeState, setNoticesWanted } from '../notices.js';
import { serversPart } from './servers.js';
import { movePart } from './move.js';
import { updatesPart } from '../updates.js';

export const hasList = false;
export const hasDetail = () => true;
let stop = null;
export function leave() { stop?.(); stop = null; }
export function renderList() { }

const section = (text, sub) => el('div', { class: 'section-title' }, text, sub ? el('span', { class: 'faint', style: { textTransform: 'none', letterSpacing: 0, fontWeight: 500 }, text: `· ${sub}` }) : null);
const row = (title, desc, ...control) => el('div', { class: 'set-row' }, el('div', { class: 'txt' }, el('b', { text: title }), desc ? el('div', null, desc) : null), el('div', { class: 'ctl' }, ...control));
const button = (label, fn, cls = '') => {
  const b = el('button', { class: `btn sm ${cls}`, type: 'button' }, label);
  b.addEventListener('click', async () => { if (b.disabled) return; b.disabled = true; try { await fn(b); } finally { b.disabled = false; } });
  return b;
};
const select = (label, options, value, onPick) => {
  const s = el('select', { class: 'input', 'aria-label': label }, options.map(([v, l]) => el('option', { value: v, text: l })));
  if (!options.some(([v]) => v === value)) s.append(el('option', { value, text: value }));
  s.value = value;
  s.addEventListener('change', () => onPick(s.value, s));
  return s;
};
const seg = (opts, cur, onPick) => {
  const box = el('div', { class: 'chips' });
  const paint = () => box.replaceChildren(...opts.map(([v, l]) => { const b = el('button', { class: `chip ${cur === v ? 'on' : ''}`, type: 'button', 'aria-pressed': String(cur === v) }, l); b.addEventListener('click', () => { cur = v; onPick(v); paint(); }); return b; }));
  paint(); return box;
};
const message = () => { const m = el('div', { class: 'set-msg', role: 'status' }); m.say = (t, kind = '') => { m.textContent = t; m.className = `set-msg ${kind}`; }; return m; };
const SAMPLE = 'Hello. This is how I sound.';

export async function renderMain(main) {
  const head = el('div', { class: 'pane-head' }, el('div', { class: 'titles' }, el('h1', { text: 'Settings' }), el('div', { class: 'subline', text: 'Changes are saved right away.' })));
  const scroll = el('div', { class: 'pane-scroll', style: { maxWidth: '820px' } }, el('div', { class: 'faint', text: 'Loading…' }));
  clear(main).append(head, el('div', { class: 'pane-body' }, scroll));
  let s;
  try { s = await api('/api/settings'); }
  catch (e) { clear(scroll).append(el('div', { class: 'banner err' }, icon('alert'), el('div', { text: `Couldn’t load the settings: ${e.message}` })), browserPart()); return; }
  const serverPart = el('div');
  const draw = () => clear(serverPart).append(assistantPart(s, save), voicePart(s, save, set), agentsPart(s, save, set), serverSection(s, save, set));
  const set = (next) => { s = next; draw(); };
  const save = async (patch, { redraw = true } = {}) => {
    try { s = await api('/api/settings', { body: patch }); toast('Saved', 'ok'); if (redraw) draw(); return true; }
    catch (e) { toast(e.message, 'err'); if (redraw) draw(); return false; }
  };
  draw();
  const updates = updatesPart(s, save, row, button, section, seg);
  leave();
  const offs = ['update', 'boot'].map(ev => on(ev, updates.paint));
  stop = () => offs.forEach(f => f());
  clear(scroll).append(serverPart, updates, movePart(row, button, section), serversPart(row, button, message, section), accountPart(), browserPart(), connectionPart());
}

const textField = (label, value, placeholder, onSave) => {
  const i = el('input', { class: 'input', 'aria-label': label, placeholder: placeholder || '', autocomplete: 'off', spellcheck: 'false', maxlength: '300' });
  i.value = value || '';
  const b = button('Save', () => onSave(i.value.trim()));
  i.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); b.click(); } });
  return [i, b];
};

function assistantPart(s, save) {
  const zones = Intl.supportedValuesOf ? Intl.supportedValuesOf('timeZone') : [];
  const apps = Object.entries(s.options.platforms);
  return el('div', null, section('Assistant'),
    row('Name', 'Shown at the top, on your main agent and on the installed app.', ...textField('Assistant name', s.name, 'Hermes', v => save({ name: v }))),
    row('Main chat app', 'Which app’s conversation is an agent’s main one. Automatic takes the newest.', select('Main chat app', [['auto', 'Automatic'], ...apps], s.platform, v => save({ platform: v }))),
    row('Time zone', `Now using ${s.active_timezone}.`, select('Time zone', [['', 'Automatic'], ...zones.map(z => [z, z])], s.timezone, v => save({ timezone: v }))),
    row('Archive sub-agent chats after a day', 'Finished helper chats move to Archived in Chats. Nothing is deleted, and you can bring any of them back.', seg([[true, 'On'], [false, 'Off']], s.archive_helpers, v => save({ archive_helpers: v }))));
}

// ---------------------------------------------------------------------------------------------- voice
async function hear(profile, note) {
  note.say('Making the sound…');
  const ctx = new (window.AudioContext || window.webkitAudioContext)(); ctx.resume();
  try {
    const res = await fetch('/api/live/speak', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-HAM-Request': '1' }, body: JSON.stringify({ profile, text: SAMPLE }) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || `error ${res.status}`);
    const engine = res.headers.get('X-Voice-Engine'), rate = +res.headers.get('X-Sample-Rate') || 24000;
    const raw = await res.arrayBuffer(), pcm = new Int16Array(raw, 0, raw.byteLength >> 1);
    const buf = ctx.createBuffer(1, Math.max(1, pcm.length), rate), d = buf.getChannelData(0);
    for (let i = 0; i < pcm.length; i++) d[i] = pcm[i] / 32768;
    const src = ctx.createBufferSource(); src.buffer = buf; src.connect(ctx.destination); src.onended = () => ctx.close(); src.start();
    note.say(engine === 'fish' ? 'Spoken by Fish Audio.' : 'Spoken by the local voice.', 'ok');
  } catch (e) { note.say(e.message, 'err'); ctx.close().catch(() => {}); }
}

/** Search Fish Audio's library and pick a voice; a plain id can be pasted too. */
function fishPicker(s, value, onPick, emptyLabel) {
  const input = el('input', { class: 'input', placeholder: 'Search voices or paste an id', 'aria-label': 'Search Fish Audio voices', autocomplete: 'off', spellcheck: 'false' });
  const list = el('div', { class: 'set-voices', hidden: true });
  let mine = false;
  const find = async () => {
    const q = input.value.trim();
    if (/^[0-9a-f]{32}$/.test(q)) { onPick(q); return; }
    list.hidden = false; list.replaceChildren(el('button', { type: 'button', disabled: true, text: 'Searching…' }));
    try {
      const { voices } = await api(`/api/settings/fish-voices?q=${encodeURIComponent(q)}${mine ? '&mine=1' : ''}`);
      list.replaceChildren(...[...(value ? [{ id: '', title: emptyLabel, languages: [] }] : []), ...voices].map(v => {
        const b = el('button', { type: 'button', class: v.id === value ? 'on' : '' }, v.title, el('span', { text: v.languages.join(', ') }));
        b.addEventListener('click', () => onPick(v.id)); return b;
      }));
      if (!voices.length) list.append(el('button', { type: 'button', disabled: true, text: 'No voice found.' }));
    } catch (e) { list.replaceChildren(el('button', { type: 'button', disabled: true, text: e.message })); }
  };
  input.addEventListener('input', debounce(find, 350)); input.addEventListener('focus', () => { if (list.hidden) find(); });
  const own = button('My voices', async () => { mine = !mine; own.classList.toggle('primary', mine); await find(); });
  if (!s.voice.fish_key.set) { input.disabled = true; input.placeholder = 'Needs a Fish Audio key'; own.disabled = true; }
  return [input, own, list];
}

const piperOptions = (s, first) => [['', first], ...s.options.piper_voices.map(v => [v.id, v.installed ? v.label : `${v.label} (download)`])];
/** Pick a local voice; one that is not here yet is downloaded first. */
const piperSelect = (s, value, first, set, save) => {
  const note = message();
  const box = select('Local voice', piperOptions(s, first), value, async (id) => {
    if (id && !s.options.piper_voices.find(v => v.id === id)?.installed) {
      note.say('Downloading (up to 100 MB)…'); box.disabled = true;
      try { await api('/api/settings/piper-voice', { body: { id } }); }
      catch (e) { note.say(e.message, 'err'); box.disabled = false; box.value = value; return; }
    }
    save(id);
  });
  return [box, note];
};

/** Says where the voices are heard, and offers to give Hermes a voice chosen before the app could do that. */
function everywhereRow(s, set) {
  const left = Object.values(s.agents).filter(a => !a.everywhere && !a.hidden).map(a => a.label), note = message();
  if (s.voice.problem) note.say(s.voice.problem, 'err');
  const now = button('Use it everywhere now', async () => {
    try { set(await api('/api/settings/voice-everywhere', { body: {} })); } catch (e) { note.say(e.message, 'err'); }
  });
  return row('Where it is used', left.length
    ? `Live calls now. Voice notes in chat apps (Signal, Slack, Telegram and others) still use Hermes’ own voice for ${left.join(', ')}. That changes as soon as you choose a voice here.`
    : 'Live calls and voice notes in every chat app (Signal, Slack, Telegram and others). This is the default voice; under Agents below, each agent can have its own.',
  left.length ? now : null, note);
}

function voicePart(s, save, set) {
  const v = s.voice, main = state.boot?.agents?.[0]?.id || 'default';
  const key = el('input', { class: 'input', type: 'password', 'aria-label': 'Fish Audio API key', placeholder: v.fish_key.set ? '•••••••• stored' : 'Paste the key', autocomplete: 'off', spellcheck: 'false' });
  const keyNote = message(), hearNote = message(), sttNote = message();
  const test = async () => {
    keyNote.say('Testing…');
    try { const r = await api('/api/settings/fish-test', { body: {} }); keyNote.say(r.ok ? `Works (${(r.ms / 1000).toFixed(1)} s).` : r.error, r.ok ? 'ok' : 'err'); }
    catch (e) { keyNote.say(e.message, 'err'); }
  };
  const store = button('Save and test', async () => {
    const value = key.value.trim(); key.value = '';
    if (!value) { keyNote.say('Paste a key first.', 'err'); return; }
    try { s = await api('/api/settings/fish-key', { body: { key: value } }); } catch (e) { keyNote.say(e.message, 'err'); return; }
    await test();
    const said = keyNote.textContent, cls = keyNote.className;
    set(s);
    const fresh = document.getElementById('fish-msg'); if (fresh) { fresh.textContent = said; fresh.className = cls; }
  }, 'primary');
  key.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); store.click(); } });
  keyNote.id = 'fish-msg';
  const from = v.fish_key.source === 'hermes' ? 'Using the key Hermes already has. A key pasted here is used instead.' : v.fish_key.set ? 'A key is stored on the server. It is never shown again.' : el('span', null, 'Natural voices over the internet. Make a key at ', el('a', { href: 'https://fish.audio', target: '_blank', rel: 'noopener', text: 'fish.audio' }), ', then paste it here.');
  const remove = v.fish_key.source === 'app' ? button('Remove', async () => {
    if (!await confirmDialog({ title: 'Remove the Fish Audio key?', body: 'Agents then speak with the local voice, if there is one.', confirmLabel: 'Remove', danger: true })) return;
    try { set(await api('/api/settings/fish-key', { body: { key: '' } })); toast('Removed', 'ok'); } catch (e) { toast(e.message, 'err'); }
  }) : null;
  const saveVoice = (patch) => save({ voice: patch });
  return el('div', { id: 'voice' }, section('Voice', 'for every agent, everywhere'),
    everywhereRow(s, set),
    row('Speak with', 'Automatic uses Fish Audio when there is a key, and the local voice when Fish is slow or fails. Local only never sends words to the internet.',
      select('Voice engine', [['auto', 'Automatic'], ['fish', 'Fish Audio, local as backup'], ['piper', 'Local voice only (Piper)']], v.engine, x => saveVoice({ engine: x }))),
    row('Fish Audio key', from, key, store, v.fish_key.set ? button('Test', test) : null, remove, keyNote),
    row('Fish Audio voice', v.fish_voice ? `Chosen: ${v.fish_voice}` : 'Not chosen: the voice Hermes uses, else a standard one.', ...fishPicker(s, v.fish_voice, id => saveVoice({ fish_voice: id }), 'No choice (standard)')),
    row('Fish Audio model', 'The free models cost nothing. s2.1 starts speaking fastest.', select('Fish Audio model', s.options.fish_models.map(m => [m, m]), v.fish_model, x => saveVoice({ fish_model: x }))),
    row('Local voice', v.piper.installed ? 'Runs on the server, free and private. Also the backup for Fish Audio.' : 'Piper is not installed in Hermes yet. On the server run: hermes pm install --extra piper',
      ...piperSelect(s, v.piper_voice, 'Automatic', set, id => saveVoice({ piper_voice: id }))),
    row('Hear it', 'Plays one sentence with the choices above.', button('Play a sample', () => hear(main, hearNote)), hearNote),
    row('Speech to text', `Runs on the server with Whisper. Bigger models hear better but answer later; the first use downloads the model. Saved in Hermes for all agents${s.stt.provider !== 'local' && s.stt.provider !== 'auto' ? `, and replaces “${s.stt.provider}”` : ''}.`,
      select('Speech to text model', s.stt.models.map(m => [m, `${m}${m === 'base' ? ' (standard)' : m === 'tiny' ? ' (fastest)' : m === 'large-v3' ? ' (best, slow)' : ''}`]), s.stt.model, async (model) => {
        sttNote.say('Saving…');
        try { set(await api('/api/settings/stt', { body: { model } })); toast('Saved', 'ok'); } catch (e) { sttNote.say(e.message, 'err'); }
      }), sttNote));
}

// ---------------------------------------------------------------------------------------------- agents
function stylePicker(s, profile, cur, set) {
  const send = async (style, custom) => {
    try { set(await api('/api/settings/speaking', { body: { profile, style, custom } })); toast('Saved', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  };
  const own = el('textarea', { class: 'input set-style', rows: '3', maxlength: '600', 'aria-label': 'Your own speaking style', placeholder: 'For example: Speak calmly, use simple words, and call me captain.' });
  own.value = cur.custom;
  const box = el('div', { class: 'set-own', hidden: cur.style !== 'custom' }, own, button('Save', () => send('custom', own.value)));
  return [select('Speaking style', s.options.styles.map(x => [x.id, x.label]), cur.style, (v) => { box.hidden = v !== 'custom'; if (v === 'custom') own.focus(); else send(v); }), box];
}
/** Cut square and drawn again in the browser: a small file, without the place and camera details of a photo. */
async function squarePicture(file) {
  let img;
  try { img = await createImageBitmap(file); } catch { throw new Error('This file is not a picture the browser can open.'); }
  const side = Math.min(img.width, img.height), size = Math.min(512, side), c = el('canvas');
  c.width = c.height = size;
  c.getContext('2d').drawImage(img, (img.width - side) / 2, (img.height - side) / 2, side, side, 0, 0, size, size);
  return c.toDataURL('image/png').split(',')[1];
}
function pictureRow(id, redraw) {
  const note = message(), pick = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true, 'aria-label': `Picture of ${id}` });
  const send = async (path, body) => { await api(path, { body: { profile: id, ...body } }); await refreshBoot(); redraw(); };
  pick.addEventListener('change', async () => {
    if (!pick.files[0]) return;
    note.say('Saving…');
    try { await send('/api/agents/picture', { data_b64: await squarePicture(pick.files[0]) }); } catch (e) { note.say(e.message, 'err'); }
    pick.value = '';
  });
  return row('Picture', 'Shown wherever this agent appears, for everyone who uses this server.', pick, button(pictureOf(id) ? 'Change picture' : 'Choose a picture', () => pick.click()),
    pictureOf(id) ? button('Remove', () => send('/api/agents/picture/remove', {}).catch((e) => note.say(e.message, 'err'))) : null, note);
}
function agentsPart(s, save, set) {
  const ids = Object.keys(s.agents);
  const move = (id, by) => { const o = [...ids], i = o.indexOf(id); o.splice(i, 1); o.splice(i + by, 0, id); return save({ order: o }).then(refreshBoot); };
  return el('div', null, section('Agents', 'found in Hermes'), ids.map((id, i) => {
    const a = s.agents[id], patch = (p) => save({ agents: { [id]: p } }), note = message();
    const open = storage.get(`settings.agent.${id}`, false);
    const d = el('details', { class: 'card set-agent', open: open || null },
      el('summary', { style: { display: 'flex', alignItems: 'center', gap: '10px', cursor: 'pointer' } }, avatarFor(id, a.label, 'sm'), el('b', { text: a.label }), el('span', { class: 'faint mono', style: { fontSize: '11.5px' }, text: a.server ? a.server.name : id }), a.fish_voice || a.piper_voice ? el('span', { class: 'tag', text: 'own voice' }) : null, a.hidden ? el('span', { class: 'tag', text: 'hidden' }) : null, el('span', { class: 'faint', style: { marginLeft: 'auto', fontSize: '12px' }, text: 'Change' })),
      row('Name', null, ...textField(`Name of ${id}`, a.custom_label, a.label, v => patch({ label: v }))),
      pictureRow(id, () => set(s)),
      row('Show this agent', 'Hidden agents keep running; they only disappear from Home, Live and Chats.', seg([[false, 'Show'], [true, 'Hide']], a.hidden, v => patch({ hidden: v }))),
      a.chats.length > 1 ? row('Main conversation', 'Where Talk and the first message go.', select('Main conversation', [['auto', 'Automatic (newest)'], ...a.chats.map(c => [c.key, `${s.options.platforms[c.platform] || c.platform}: ${c.title}`])], a.chat, v => patch({ chat: v }))) : null,
      row('Own Fish Audio voice', `${a.fish_voice ? `Chosen: ${a.fish_voice}.` : 'Now the default voice.'} Used for this agent everywhere: Live calls and voice notes in chat apps.`, ...fishPicker(s, a.fish_voice, v => patch({ fish_voice: v }), 'Default voice')),
      row('Own local voice', 'Used when Fish Audio is off or fails.', ...piperSelect(s, a.piper_voice, 'Default voice', set, v => patch({ piper_voice: v }))),
      row('Speaking style', 'How it talks in Live calls and voice notes. Typed messages and the saved chat are not touched.', ...stylePicker(s, id, a.speaking, set)),
      row('Hear it', null, button('Play a sample', () => hear(id, note)), note),
      ids.length > 1 ? row('Position', 'The first agent is your main one.', button('Up', () => move(id, -1)), button('Down', () => move(id, 1))) : null);
    d.addEventListener('toggle', () => storage.set(`settings.agent.${id}`, d.open));
    if (i === 0) d.querySelectorAll('button').forEach(b => { if (b.textContent === 'Up') b.disabled = true; });
    if (i === ids.length - 1) d.querySelectorAll('button').forEach(b => { if (b.textContent === 'Down') b.disabled = true; });
    return d;
  }));
}

/** The key for notifications on iPhones whose app is closed (docs/IOS-PUSH.md). It goes to the server and never comes back. */
const MAX_KEY_FILE = 8 * 1024;
function applePushRow(s, set) {
  const on = s.apple_push, note = message(), pick = el('input', { type: 'file', hidden: true, 'aria-label': 'Key file for iPhone notifications' });
  const field = (label, hint) => el('input', { class: 'input', 'aria-label': label, placeholder: hint, autocomplete: 'off', autocapitalize: 'none', spellcheck: 'false', maxlength: '155' });
  const ids = { key_id: field('Key ID', 'Key ID (10 characters)'), team_id: field('Team ID', 'Team ID (10 characters)'), app: field('Bundle ID', 'Bundle ID, like com.example.app') };
  const own = el('div', { class: 'set-own', hidden: true }, ...Object.values(ids));
  let file = '';
  const saveIt = button('Save', async () => {
    note.say('Saving…');
    try {
      set(await api('/api/settings/apple-push', { body: { file, ...(own.hidden ? {} : Object.fromEntries(Object.entries(ids).map(([k, i]) => [k, i.value.trim()]))) } }));
      toast('Saved', 'ok');
    } catch (e) { note.say(e.message, 'err'); }
  }, 'primary');
  saveIt.hidden = true;
  pick.addEventListener('change', async () => {
    const f = pick.files[0]; if (!f) return;
    file = ''; own.hidden = saveIt.hidden = true;
    const text = f.size > MAX_KEY_FILE ? '' : await f.text().catch(() => '');
    pick.value = '';
    const apple = text.includes('PRIVATE KEY-----') && !text.trimStart().startsWith('{');
    if (!apple && !text.trimStart().startsWith('{')) { note.say('This is not a key file.', 'err'); return; }
    file = text; own.hidden = !apple; saveIt.hidden = false;
    if (apple) ids.key_id.value = /^AuthKey_([A-Z0-9]{10})/.exec(f.name)?.[1] || '';
    note.say(apple ? `${f.name}: a key straight from Apple. Fill in the three fields, then save.` : `${f.name}: now save it.`);
  });
  const remove = on.set ? button('Remove', async () => {
    if (!await confirmDialog({ title: 'Remove the key for iPhone notifications?', body: 'iPhones then hear about news only while the app is open.', confirmLabel: 'Remove', danger: true })) return;
    try { set(await api('/api/settings/apple-push/remove', { body: {} })); toast('Removed', 'ok'); } catch (e) { note.say(e.message, 'err'); }
  }) : null;
  return row('iPhone notifications', on.set ? `A key is installed for the app ${on.app}. Open the app once on each iPhone.` : 'Also when the app is closed. Choose the key file you got from whoever built the iPhone app, then save.',
    pick, button(on.set ? 'Choose another key file' : 'Choose the key file', () => pick.click()), remove, own, saveIt, note);
}

function serverSection(s, save, set) {
  return el('div', null, section('Server'),
    row('Web addresses', `Names this server may be opened under, separated by commas. ${s.active_hosts.length ? `Allowed now: ${s.active_hosts.join(', ')}.` : 'Only this computer itself for now.'} A Tailscale name is found by itself.`,
      ...textField('Web addresses', s.public_hosts.join(', '), 'agents.example.com', v => save({ public_hosts: v.split(/[\s,]+/).filter(Boolean) }))),
    applePushRow(s, set));
}

// ---------------------------------------------------------------------------------------------- account
function accountPart() {
  const note = message(), list = el('div');
  const pw = (label, ac) => el('input', { class: 'input', type: 'password', placeholder: label, 'aria-label': label, autocomplete: ac, maxlength: '200' });
  const cur = pw('Current password', 'current-password'), one = pw('New password', 'new-password'), two = pw('New password again', 'new-password');
  const change = button('Change', async () => {
    if (one.value !== two.value) { note.say('The new passwords are different.', 'err'); return; }
    try { await api('/api/password', { body: { current: cur.value, new: one.value } }); note.say('Changed. Every other browser and app is signed out.', 'ok'); cur.value = one.value = two.value = ''; load(); }
    catch (e) { note.say(e.message, 'err'); }
  });
  const load = async () => {
    try {
      const { devices } = await api('/api/devices');
      list.replaceChildren(...devices.map(d => row(`${d.client}${d.current ? ' (this one)' : ''}`, `${d.kind === 'token' ? 'App' : 'Browser'} · last used ${ago(d.used)}`,
        d.current ? null : button('Sign out', async () => { try { await api('/api/devices/revoke', { body: { id: d.id } }); } catch (e) { toast(e.message, 'err'); } load(); }))));
    } catch { /* offline */ }
  };
  load();
  const out = button('Sign out here', async () => { await api('/api/logout', { body: {} }).catch(() => {}); location.replace('/login'); });
  return el('div', null, section('Password and sign-ins'),
    row('Change the password', 'At least 10 characters.', cur, one, two, change, note), row('This browser', null, out), list);
}

function noticeRow() {
  const TEXT = { ask: 'The browser will ask for permission.', blocked: 'Blocked in this browser. Allow notifications for this address in its settings.', none: 'This browser cannot show notifications here (it needs https://). You still see it in the app.' };
  const note = message(), tell = (st) => note.say(TEXT[st] || '', st === 'blocked' ? 'err' : '');
  tell(noticeState());
  return row('Tell me when it is done', 'After you hang up, the agent finishes its work and you get a notification.',
    seg([[true, 'On'], [false, 'Off']], noticeState() !== 'off', async (v) => tell(await setNoticesWanted(v))), note);
}

function browserPart() {
  const theme = document.documentElement.dataset.theme;
  return el('div', null, section('This browser'),
    row('Theme', null, seg([['dark', 'Dark'], ['light', 'Light']], theme, (v) => { setTheme(v); renderTop(); })),
    row('Live call: pause that ends your turn', 'Choose Long if it cuts you off while you think, Short if it feels slow to answer.', seg([['short', 'Short'], ['normal', 'Normal'], ['long', 'Long']], livePrefs.pause, (v) => { livePrefs.pause = v; })),
    row('Live call: interrupt by talking', 'Turn off if the agent keeps interrupting itself (it hears its own voice). Tapping the circle always interrupts.', seg([[true, 'On'], [false, 'Off']], livePrefs.talkOver, (v) => { livePrefs.talkOver = v; })),
    row('Live call: push to talk', 'For noisy places: it only hears you while you hold the button (or the space bar). You can also switch during a call.', seg([[false, 'Hands-free'], [true, 'Push to talk']], livePrefs.ptt, (v) => { livePrefs.ptt = v; })),
    row('Live call: face', 'A small face on the circle that moves with the voice.', seg([[true, 'On'], [false, 'Off']], livePrefs.face, (v) => { livePrefs.face = v; })),
    noticeRow(),
    row('Play voice replies', 'When an agent answers your voice note in the conversation on screen, play its reply once.', seg([[true, 'On'], [false, 'Off']], autoplayEnabled(), (v) => setAutoplayEnabled(v))),
    state.boot?.features?.claude_code ? row('Claude Code: show Hermes-internal processes', 'Processes that Hermes starts for its own work.', seg([[true, 'Show'], [false, 'Hide']], storage.get('claude.internal', false), (v) => storage.set('claude.internal', v))) : null,
    state.boot?.features?.claude_code ? row('Claude Code: show system entries', 'Injected context, reminders and notices in transcripts.', seg([[true, 'Show'], [false, 'Hide']], storage.get('claude.showMeta', false), (v) => storage.set('claude.showMeta', v))) : null);
}

function connectionPart() {
  const kv = el('div', { class: 'kv' });
  const add = (k, v) => kv.append(el('div', { class: 'k', text: k }), el('div', { class: 'v', text: v || '—' }));
  const br = state.status?.bridge || state.boot?.bridge || {};
  add('Hermes', br.connected ? `connected ${ago(br.connected_at)}` : `not connected${br.error ? ': ' + br.error : ''}`);
  add('Gateway', br.gateway_url);
  add('Changes', state.boot?.allow_writes ? 'allowed' : 'switched off on this server');
  add('Version', state.boot?.version);
  const keys = [['Ctrl/⌘ K', 'Command palette (also “Talk live with…”)'], ['Alt 1 – 9', 'Home, Live, Chats and the other pages'], ['Mic button', 'Hold to talk, or tap to start and tap again to send'], ['/', 'Search the list'], ['j / k', 'Next / previous item'], ['Enter', 'Send (Shift+Enter for a new line)'], ['Esc', 'Stop the running turn · close dialogs'], ['M', 'Mute, during a Live call'], ['Space', 'Hold to talk, in a Live call with push to talk']];
  const kt = el('div', { class: 'kv', style: { gridTemplateColumns: '140px 1fr' } });
  for (const [k, d] of keys) kt.append(el('div', null, el('span', { class: 'kbd', text: k })), el('div', { class: 'v', style: { fontFamily: 'var(--font)', fontSize: '13px' }, text: d }));
  return el('div', null, section('Connection'), el('div', { class: 'card' }, kv), section('Keyboard'), el('div', { class: 'card' }, kt));
}
