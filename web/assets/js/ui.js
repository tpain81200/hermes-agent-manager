// Dialogs (confirm / diff confirm / prompt) and the command palette.
import { el, icon, clear, fuzzy } from './util.js';

const root = () => document.getElementById('overlay-root');
let openCount = 0;
export const isOverlayOpen = () => openCount > 0;

function mount(dialog, { onClose, dismissable = true } = {}) {
  const prevFocus = document.activeElement;
  const scrim = el('div', { class: 'scrim' });
  scrim.append(dialog);
  root().append(scrim);
  openCount++;
  const close = (v) => {
    if (!scrim.isConnected) return;
    scrim.remove(); openCount--;
    document.removeEventListener('keydown', onKey, true);
    if (prevFocus && prevFocus.focus) prevFocus.focus();
    onClose && onClose(v);
  };
  const onKey = (e) => {
    if (e.key === 'Escape' && dismissable) { e.preventDefault(); e.stopPropagation(); close(undefined); }
    if (e.key === 'Tab') trapFocus(e, dialog);
  };
  document.addEventListener('keydown', onKey, true);
  scrim.addEventListener('mousedown', (e) => { if (e.target === scrim && dismissable) close(undefined); });
  return close;
}

function trapFocus(e, container) {
  const f = [...container.querySelectorAll('button, [href], input, textarea, select, [tabindex]:not([tabindex="-1"])')].filter(x => !x.disabled && x.offsetParent !== null);
  if (!f.length) return;
  const first = f[0], last = f[f.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}

/** confirm({title, body, confirmLabel, danger, wide, requireText}) -> Promise<boolean> */
export function confirmDialog({ title, body, confirmLabel = 'Confirm', danger = false, wide = false, requireText = null, iconName = null }) {
  return new Promise((resolve) => {
    const confirmBtn = el('button', { class: `btn ${danger ? 'danger solid' : 'primary'}`, type: 'button' }, confirmLabel);
    const cancelBtn = el('button', { class: 'btn ghost', type: 'button' }, 'Cancel');
    let input = null;
    const bodyNode = el('div', { class: 'db' });
    if (typeof body === 'string') bodyNode.append(el('p', { style: { margin: '0 0 6px' }, text: body }));
    else if (body) bodyNode.append(body);
    if (requireText) {
      const accepted = (Array.isArray(requireText) ? requireText : [requireText]).filter(Boolean);
      input = el('input', { class: 'input', style: { width: '100%', marginTop: '10px' }, placeholder: `Type ${accepted.map(a => `“${a}”`).join(' or ')} to confirm`, 'aria-label': 'Confirmation text' });
      confirmBtn.disabled = true;
      input.addEventListener('input', () => { confirmBtn.disabled = !accepted.includes(input.value.trim()); });
      bodyNode.append(input);
    }
    const dialog = el('div', { class: `dialog ${wide ? 'wide' : ''}`, role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
      el('div', { class: 'dh' }, iconName ? icon(iconName) : null, el('span', { text: title })),
      bodyNode,
      el('div', { class: 'df' }, cancelBtn, confirmBtn));
    const close = mount(dialog, { onClose: (v) => resolve(v === undefined ? false : v) });
    cancelBtn.addEventListener('click', () => close(false));
    confirmBtn.addEventListener('click', () => close(input ? (input.value.trim() || true) : true));
    setTimeout(() => (input || confirmBtn).focus(), 20);
  });
}

export function promptDialog({ title, fields, confirmLabel = 'Create' }) {
  return new Promise((resolve) => {
    const inputs = {};
    const form = el('form', { class: 'stack' });
    for (const f of fields) {
      const inp = f.multiline
        ? el('textarea', { class: 'editor', style: { minHeight: '120px' }, placeholder: f.placeholder || '' })
        : el('input', { class: 'input', placeholder: f.placeholder || '', autocomplete: 'off', spellcheck: 'false' });
      if (f.value) inp.value = f.value;
      inputs[f.name] = inp;
      form.append(el('div', { class: 'field' }, el('label', { text: f.label }), inp, f.help ? el('div', { class: 'faint', style: { fontSize: '12px' }, text: f.help }) : null));
    }
    const ok = el('button', { class: 'btn primary', type: 'submit' }, confirmLabel);
    const cancel = el('button', { class: 'btn ghost', type: 'button' }, 'Cancel');
    const dialog = el('div', { class: 'dialog', role: 'dialog', 'aria-modal': 'true' },
      el('div', { class: 'dh', text: title }), el('div', { class: 'db' }, form), el('div', { class: 'df' }, cancel, ok));
    const close = mount(dialog, { onClose: (v) => resolve(v || null) });
    cancel.addEventListener('click', () => close(null));
    const submit = (e) => { e && e.preventDefault(); const out = {}; for (const [k, v] of Object.entries(inputs)) out[k] = v.value; close(out); };
    form.addEventListener('submit', submit);
    ok.addEventListener('click', submit);
    setTimeout(() => Object.values(inputs)[0]?.focus(), 20);
  });
}

export function diffView(diffText) {
  const box = el('div', { class: 'diff' });
  if (!diffText) { box.append(el('div', { class: 'meta', text: 'No changes.' })); return box; }
  for (const line of diffText.split('\n')) {
    let cls = '';
    if (line.startsWith('+++') || line.startsWith('---')) cls = 'meta';
    else if (line.startsWith('@@')) cls = 'hunk';
    else if (line.startsWith('+')) cls = 'add';
    else if (line.startsWith('-')) cls = 'del';
    box.append(el('div', { class: cls, text: line || ' ' }));
  }
  return box;
}

// ------------------------------------------------------------------------------- command palette
let paletteOpen = false;
export function openPalette(getItems) {
  if (paletteOpen) return;
  paletteOpen = true;
  const input = el('input', { placeholder: 'Jump to a conversation, session, page or skill…', 'aria-label': 'Search', autocomplete: 'off', spellcheck: 'false' });
  const list = el('div', { class: 'plist', role: 'listbox' });
  const dialog = el('div', { class: 'dialog palette', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Command palette' },
    el('div', { class: 'pin' }, icon('search'), input, el('span', { class: 'kbd' }, 'esc')),
    list,
    el('div', { class: 'pfoot' }, el('span', null, el('span', { class: 'kbd' }, '↑↓'), ' navigate'), el('span', null, el('span', { class: 'kbd' }, '↵'), ' open')));
  let items = [];
  let shown = [];
  let sel = 0;
  const close = mount(dialog, { onClose: () => { paletteOpen = false; } });
  const render = () => {
    const q = input.value.trim();
    shown = items.map(it => ({ it, s: q ? Math.max(fuzzy(q, it.title) * 2, fuzzy(q, (it.sub || '') + ' ' + (it.keywords || ''))) : 1 }))
      .filter(x => x.s > 0).sort((a, b) => b.s - a.s || (a.it.order || 0) - (b.it.order || 0)).slice(0, 60).map(x => x.it);
    if (!q) shown.sort((a, b) => (a.order || 0) - (b.order || 0));
    else {
      // Keep each group together, groups ordered by their best match.
      const groups = [];
      for (const it of shown) { let g = groups.find(x => x.name === it.group); if (!g) { g = { name: it.group, items: [] }; groups.push(g); } g.items.push(it); }
      shown = groups.flatMap(g => g.items);
    }
    sel = Math.min(sel, Math.max(0, shown.length - 1));
    clear(list);
    let group = null;
    shown.forEach((it, idx) => {
      if (it.group !== group) { group = it.group; list.append(el('div', { class: 'pgroup', text: group })); }
      const row = el('div', { class: `pitem ${idx === sel ? 'on' : ''}`, role: 'option', 'aria-selected': idx === sel ? 'true' : 'false' },
        icon(it.icon || 'chev'), el('span', { class: 'pt', text: it.title }), it.sub ? el('span', { class: 'ps', text: it.sub }) : null);
      row.addEventListener('mousemove', () => { if (sel !== idx) { sel = idx; render(); } });
      row.addEventListener('click', () => { close(); it.run(); });
      list.append(row);
    });
    if (!shown.length) list.append(el('div', { class: 'empty', style: { height: 'auto', padding: '28px' } }, el('p', { text: 'Nothing matches.' })));
    list.querySelector('.pitem.on')?.scrollIntoView({ block: 'nearest' });
  };
  input.addEventListener('input', () => { sel = 0; render(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(sel + 1, shown.length - 1); render(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(sel - 1, 0); render(); }
    else if (e.key === 'Enter') { e.preventDefault(); const it = shown[sel]; if (it) { close(); it.run(); } }
  });
  Promise.resolve(getItems()).then((v) => { items = v; render(); });
  render();
  setTimeout(() => input.focus(), 10);
}
