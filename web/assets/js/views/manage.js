// Manage: agents, skills, memory, cron, config (read-only), gateway/system status and logs.
import { el, icon, clear, api, toast, ago, fullStamp, duration, bytes, num, compact, avatarFor, emptyState, skeletonList, storage, debounce, copyButton, app, platformLabel } from '../util.js';
import { renderMarkdown } from '../md.js';
import { confirmDialog, diffView, promptDialog } from '../ui.js';
import { state, go } from '../app.js';

export const hasList = true;
export const hasDetail = (route) => route.parts.length > 0;
export const SECTIONS = [['agents', 'Agents'], ['skills', 'Skills'], ['memory', 'Memory'], ['config', 'Config'], ['system', 'System & logs']];
const SECTION_ICON = { agents: 'user', skills: 'book', memory: 'memory', cron: 'calendar', config: 'file', system: 'activity' };

const agentProfiles = () => (state.boot?.profiles || []);
const pLabel = (p) => agentProfiles().find(x => x.id === p)?.label || p;

// ============================================================================ list
export function renderList(container) {
  container.append(
    el('div', { class: 'list-head' }, el('div', { class: 'list-title' }, el('h2', { text: 'Manage' }))),
    el('div', { class: 'list-body', id: 'mg-list' }));
  drawNav();
}
export function leave() { }

function drawNav() {
  const body = document.getElementById('mg-list');
  if (!body) return;
  const [sec, prof] = state.route.parts;
  clear(body);
  body.append(el('div', { class: 'group-label', text: 'Hermes' }));
  for (const [id, label] of SECTIONS) {
    const href = ['skills', 'memory', 'config'].includes(id) ? `#/manage/${id}/${prof || storage.get('manage.profile', state.boot?.profiles?.[0]?.id || 'default')}` : `#/manage/${id}`;
    body.append(el('a', { class: `nav-item ${sec === id ? 'selected' : ''}`, href }, icon(SECTION_ICON[id]), label));
  }
  if (['skills', 'memory', 'config'].includes(sec)) {
    body.append(el('div', { class: 'group-label', text: 'Profile' }));
    for (const p of agentProfiles()) {
      body.append(el('a', { class: `nav-item ${prof === p.id ? 'selected' : ''}`, href: `#/manage/${sec}/${p.id}` }, avatarFor(p.id, p.label, 'sm'), p.label));
    }
  }
}

// ============================================================================ main
export function renderMain(main, route) {
  let [sec, prof] = route.parts;
  drawNav();
  if (!sec) {
    if (matchMedia('(max-width: 820px)').matches) { clear(main); return; }
    sec = 'agents';
  }
  storage.set('last.manage', location.hash);
  if (prof) storage.set('manage.profile', prof);
  prof = prof || storage.get('manage.profile', state.boot?.profiles?.[0]?.id || 'default');
  const label = SECTIONS.find(s => s[0] === sec)?.[1] || 'Manage';
  const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
  back.addEventListener('click', () => go('#/manage'));
  const head = el('div', { class: 'pane-head' }, back, el('div', { class: 'titles' }, el('h1', { text: ['skills', 'memory', 'config'].includes(sec) ? `${label} · ${pLabel(prof)}` : label }), el('div', { class: 'subline', id: 'mg-sub' })), el('div', { class: 'actions', id: 'mg-actions' }));
  const scroll = el('div', { class: 'pane-scroll' }, skeletonList(4));
  clear(main).append(head, el('div', { class: 'pane-body' }, scroll));
  const fn = { agents: agentsView, skills: skillsView, memory: memoryView, cron: cronView, config: configView, system: systemView }[sec] || agentsView;
  fn(scroll, prof).catch(e => { clear(scroll).append(emptyState('alert', 'Couldn’t load this page', e.message)); });
}

function sub(text) { const s = document.getElementById('mg-sub'); if (s) { clear(s).append(text); } }
function actions(...nodes) { const a = document.getElementById('mg-actions'); if (a) clear(a).append(...nodes); }

// ---------------------------------------------------------------------------- agents
async function agentsView(root) {
  const [{ profiles }, sys] = await Promise.all([api('/api/manage/profiles'), api('/api/manage/system')]);
  const gw = sys.gateway;
  sub(el('span', null, `Gateway ${gw.service}`, gw.uptime ? ` · up ${duration(gw.uptime)}` : '', gw.version ? ` · Hermes v${gw.version}` : ''));
  clear(root);
  root.append(el('div', { class: 'section-title', text: 'Agents' }));
  const grid = el('div', { class: 'grid', style: { gridTemplateColumns: 'repeat(auto-fill, minmax(min(330px, 100%), 1fr))' } });
  for (const p of profiles) {
    const sig = p.chat;
    const src = p.sessions_by_source || {};
    const usage = p.usage || {};
    const u7 = p.usage_7d || {};
    const card = el('div', { class: 'card' },
      el('div', { class: 'row', style: { marginBottom: '14px' } }, avatarFor(p.id, p.label),
        el('div', { style: { minWidth: 0, flex: 1 } }, el('div', { style: { fontWeight: 650 } }, p.label, p.is_agent ? null : el('span', { class: 'tag', style: { marginLeft: '8px' }, text: 'launch profile' })), el('div', { class: 'faint mono', style: { fontSize: '11.5px' }, text: p.home })),
        el('span', { class: `tag ${p.served ? 'running' : 'amber'}`, text: p.served ? 'served' : 'not served' })),
      el('div', { class: 'kv' },
        el('div', { class: 'k', text: 'Model' }), el('div', { class: 'v', text: `${p.model || '—'}${p.provider ? `  (${p.provider})` : ''}` }),
        el('div', { class: 'k', text: 'Platforms' }), el('div', { class: 'v' }, p.platforms?.length ? p.platforms.map(x => el('span', { class: `tag ${app.platforms[x] ? 'chatapp' : ''}`, style: { marginRight: '4px' }, text: x })) : '—'),
        el('div', { class: 'k', text: 'Chat app' }), el('div', { class: 'v' }, sig ? el('span', null, el('span', { class: `dot ${sig.state === 'connected' ? 'green' : 'red'}`, style: { marginRight: '6px' } }), `${platformLabel(sig.platform)} ${sig.state} · ${sig.at}`) : '—'),
        el('div', { class: 'k', text: 'Last chat' }), el('div', { class: 'v', text: p.last_chat_activity ? `${ago(p.last_chat_activity)} (${fullStamp(p.last_chat_activity)})` : '—' }),
        el('div', { class: 'k', text: 'Sessions' }), el('div', { class: 'v', text: Object.entries(src).map(([k, v]) => `${k} ${v}`).join(' · ') || '—' }),
        el('div', { class: 'k', text: 'Tokens (all)' }), el('div', { class: 'v', text: usage.input_tokens !== undefined ? `${compact(usage.input_tokens)} in · ${compact(usage.output_tokens)} out${usage.cache_read_tokens ? ` · ${compact(usage.cache_read_tokens)} cached` : ''}` : '—' }),
        el('div', { class: 'k', text: 'Tokens (7 days)' }), el('div', { class: 'v', text: u7.input_tokens !== undefined ? `${compact(u7.input_tokens)} in · ${compact(u7.output_tokens)} out` : '—' }),
        el('div', { class: 'k', text: 'Approvals' }), el('div', { class: 'v', text: p.approvals || '—' }),
        el('div', { class: 'k', text: 'Skills · cron' }), el('div', { class: 'v', text: `${p.skills_count} skills · ${p.cron_count} cron jobs` })),
      el('div', { class: 'section-title', style: { margin: '16px 0 8px' }, text: 'Toolsets' }),
      el('div', { class: 'toolset-list' }, (p.toolsets?.[sig?.platform] || Object.entries(p.toolsets || {}).find(([k]) => app.platforms[k])?.[1] || p.toolsets?.cli || []).map(t => el('span', { class: 'tag mono', text: t }))),
      el('div', { class: 'row wrap', style: { marginTop: '14px' } },
        p.is_agent ? linkBtn('Open chat', 'chat', `#/chats/${p.id}`) : null,
        linkBtn('Skills', 'book', `#/manage/skills/${p.id}`), linkBtn('Memory', 'memory', `#/manage/memory/${p.id}`), linkBtn('Config', 'file', `#/manage/config/${p.id}`)));
    grid.append(card);
  }
  root.append(grid);
  root.append(el('p', { class: 'faint', style: { fontSize: '12px', marginTop: '18px' }, text: 'Read-only overview. Gateway state comes from the system’s service manager and the gateway’s state file; nothing here restarts or reconfigures it.' }));
}

function linkBtn(label, ic, href) { const a = el('a', { class: 'btn sm', href }, icon(ic), label); return a; }

// ---------------------------------------------------------------------------- skills
async function skillsView(root, profile) {
  const d = await api(`/api/manage/skills?profile=${profile}`);
  const skills = d.skills;
  sub(`${skills.length} skills in ~/.hermes/${profile === 'default' ? '' : `profiles/${profile}/`}skills${state.boot.allow_writes ? '' : ' · read-only deployment'}`);
  const newBtn = el('button', { class: 'btn sm primary', type: 'button', disabled: state.boot.allow_writes ? null : true }, icon('plus'), 'New skill');
  newBtn.addEventListener('click', () => createSkill(profile));
  actions(newBtn);
  clear(root);
  const search = el('input', { type: 'search', placeholder: 'Filter skills', 'aria-label': 'Filter skills' });
  const list = el('div');
  root.append(el('label', { class: 'search', style: { marginBottom: '14px', maxWidth: '420px' } }, icon('search'), search), list);
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    clear(list);
    const groups = new Map();
    for (const s of skills) {
      if (q && !`${s.name} ${s.description} ${s.path}`.toLowerCase().includes(q)) continue;
      const g = s.category || 'uncategorised';
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(s);
    }
    if (!groups.size) list.append(emptyState('book', 'No skills', q ? 'Nothing matches your filter.' : 'This profile has no skills yet.'));
    for (const [g, items] of [...groups.entries()].sort()) {
      list.append(el('div', { class: 'section-title' }, g, el('span', { class: 'faint', text: String(items.length) })));
      const tbl = el('div', { class: 'stack', style: { gap: '6px' } });
      for (const s of items) {
        const row = el('a', { class: 'item', href: '#', style: { background: 'var(--panel)', border: '1px solid var(--border)' } },
          el('span', { class: 'lead' }, icon('book')),
          el('span', { class: 't', text: s.name }),
          el('span', { class: 'when', text: ago(s.mtime) }),
          el('span', { class: 'meta' }, s.readonly ? el('span', { class: 'tag amber', title: s.readonly_reason, text: 'linked · read-only' }) : null, el('span', { class: 'ell', text: s.description || s.path })));
        row.addEventListener('click', (e) => { e.preventDefault(); openSkill(root, profile, s); });
        tbl.append(row);
      }
      list.append(tbl);
    }
  };
  search.addEventListener('input', debounce(draw, 100));
  draw();
}

async function openSkill(root, profile, s) {
  clear(root).append(skeletonList(3));
  const d = await api(`/api/manage/skill?profile=${profile}&path=${encodeURIComponent(s.path)}`);
  const back = el('button', { class: 'btn sm ghost', type: 'button' }, icon('back'), 'All skills');
  back.addEventListener('click', () => skillsView(root, profile));
  sub(el('span', { class: 'mono', text: `skills/${s.path}` }));
  const editBtn = el('button', { class: 'btn sm', type: 'button', disabled: d.writable ? null : true, title: d.writable ? '' : (s.readonly_reason ? `Read-only: ${s.readonly_reason}` : 'Read-only') }, icon('edit'), 'Edit');
  const delBtn = el('button', { class: 'btn sm danger', type: 'button', disabled: d.writable ? null : true }, icon('trash'), 'Delete');
  actions(editBtn, delBtn);
  const view = el('div', { class: 'card' }, renderMarkdown(stripFrontmatter(d.content)));
  const fm = el('div', { class: 'kv', style: { marginBottom: '14px' } });
  for (const [k, v] of Object.entries(d.frontmatter || {})) fm.append(el('div', { class: 'k', text: k }), el('div', { class: 'v', text: v }));
  clear(root).append(el('div', { class: 'row', style: { marginBottom: '12px' } }, back, s.readonly ? el('span', { class: 'tag amber', text: s.readonly_reason || 'read-only' }) : null), fm, view);
  editBtn.addEventListener('click', () => editSkill(root, profile, s, d));
  delBtn.addEventListener('click', async () => {
    const ok = await confirmDialog({ title: `Delete skill “${s.name}”?`, body: el('div', { class: 'stack' }, el('p', { style: { margin: 0 }, text: 'This changes what the agent can do. The skill folder is moved into backups/, not destroyed, so it can be put back by hand.' })), confirmLabel: 'Delete skill', danger: true, requireText: s.name, iconName: 'trash' });
    if (!ok) return;
    try { const r = await api('/api/manage/skill/delete', { body: { profile, path: s.path, base_sha256: d.sha256, confirm: true } }); toast(`Deleted. Moved to ${r.moved_to}`, 'ok'); skillsView(root, profile); }
    catch (e) { toast(e.message, 'err'); }
  });
}

function stripFrontmatter(t) { return t.startsWith('---') ? t.replace(/^---[\s\S]*?\n---\s*\n?/, '') : t; }

function editSkill(root, profile, s, d) {
  const ta = el('textarea', { class: 'editor', spellcheck: 'false', style: { minHeight: '60vh' } });
  ta.value = d.content;
  const cancel = el('button', { class: 'btn sm ghost', type: 'button' }, 'Cancel');
  const review = el('button', { class: 'btn sm primary', type: 'button' }, icon('eye'), 'Review changes');
  actions(cancel, review);
  clear(root).append(el('div', { class: 'banner info', style: { marginBottom: '12px' } }, icon('info'), el('div', { text: 'Edits change how the agent behaves. You’ll see a diff and confirm before anything is written; a timestamped backup is kept in backups/.' })), ta);
  ta.focus();
  cancel.addEventListener('click', () => openSkill(root, profile, s));
  review.addEventListener('click', async () => {
    try {
      const pv = await api('/api/manage/skill/preview', { body: { profile, path: s.path, content: ta.value, base_sha256: d.sha256 } });
      if (!pv.changed) { toast('No changes'); return; }
      const ok = await confirmDialog({ title: `Save changes to “${s.name}”?`, body: diffView(pv.diff), confirmLabel: 'Save skill', wide: true, iconName: 'edit' });
      if (!ok) return;
      const r = await api('/api/manage/skill/save', { body: { profile, path: s.path, content: ta.value, base_sha256: d.sha256, confirm: true } });
      toast(`Saved${r.backup ? ` · backup ${r.backup}` : ''}`, 'ok');
      openSkill(root, profile, s);
    } catch (e) { toast(e.message, 'err'); }
  });
}

async function createSkill(profile) {
  const v = await promptDialog({ title: 'New skill', confirmLabel: 'Review', fields: [
    { name: 'name', label: 'Name', placeholder: 'e.g. weekly-report', help: 'Lowercase letters, digits, “-”, “_”, “.”' },
    { name: 'category', label: 'Category (optional)', placeholder: 'e.g. productivity' },
    { name: 'description', label: 'Description', placeholder: 'When should the agent use this skill?' },
  ] });
  if (!v) return;
  const ok = await confirmDialog({ title: `Create skill “${v.name}”?`, body: `A new SKILL.md will be added to the ${pLabel(profile)} profile${v.category ? ` under ${v.category}/` : ''}. The agent can start using it on its next turn.`, confirmLabel: 'Create skill', iconName: 'plus' });
  if (!ok) return;
  try {
    const r = await api('/api/manage/skill/create', { body: { profile, name: v.name.trim(), category: v.category.trim() || null, description: v.description, confirm: true } });
    toast(`Created skills/${r.path}`, 'ok');
    go(`#/manage/skills/${profile}`);
    const root = document.querySelector('.pane-scroll');
    if (root) skillsView(root, profile);
  } catch (e) { toast(e.message, 'err'); }
}

// ---------------------------------------------------------------------------- memory
async function memoryView(root, profile) {
  const d = await api(`/api/manage/memory?profile=${profile}`);
  sub('Core notes injected into every session’s system prompt (frozen at session start).');
  actions();
  clear(root);
  const grid = el('div', { class: 'grid', style: { gridTemplateColumns: 'repeat(auto-fit, minmax(min(380px, 100%), 1fr))' } });
  for (const target of ['memory', 'user']) {
    const m = d[target];
    const pct = Math.min(100, Math.round(m.chars / m.limit * 100));
    const meter = el('div', { class: `meter ${pct > 100 ? 'over' : pct > 85 ? 'warn' : ''}` }, el('i', { style: { width: `${pct}%` } }));
    const entries = m.content.split(/^\s*§\s*$/m).map(x => x.trim()).filter(Boolean);
    const body = el('div', { class: 'stack', style: { gap: '8px' } });
    if (!entries.length) body.append(el('div', { class: 'faint', text: m.exists ? 'Empty.' : 'File does not exist yet.' }));
    for (const e of entries) body.append(el('div', { style: { padding: '9px 11px', border: '1px solid var(--border)', borderRadius: '9px', background: 'var(--panel-2)', fontSize: '13px', whiteSpace: 'pre-wrap' }, text: e }));
    const edit = el('button', { class: 'btn sm', type: 'button', disabled: d.writable ? null : true }, icon('edit'), 'Edit');
    const card = el('div', { class: 'card' },
      el('h3', null, icon(target === 'memory' ? 'memory' : 'user'), m.file, el('span', { class: 'spacer' }), edit),
      el('div', { class: 'row', style: { justifyContent: 'space-between', fontSize: '12px', color: 'var(--muted)', marginBottom: '6px' } }, el('span', { text: `${m.entries} entries` }), el('span', { class: 'mono', text: `${num(m.chars)} / ${num(m.limit)} chars` })),
      meter, el('div', { style: { height: '12px' } }), body);
    edit.addEventListener('click', () => editMemory(card, profile, target, m));
    grid.append(card);
  }
  root.append(grid);
}

function editMemory(card, profile, target, m) {
  const ta = el('textarea', { class: 'editor', spellcheck: 'true', style: { minHeight: '320px' } });
  ta.value = m.content;
  const count = el('span', { class: 'mono' });
  const meter = el('div', { class: 'meter' }, el('i'));
  const upd = () => {
    const n = ta.value.split(/^\s*§\s*$/m).map(x => x.trim()).filter(Boolean).join('\n§\n').length;
    const pct = Math.round(n / m.limit * 100);
    count.textContent = `${num(n)} / ${num(m.limit)} chars`;
    meter.className = `meter ${n > m.limit ? 'over' : pct > 85 ? 'warn' : ''}`;
    meter.firstChild.style.width = `${Math.min(100, pct)}%`;
  };
  ta.addEventListener('input', upd); upd();
  const cancel = el('button', { class: 'btn sm ghost', type: 'button' }, 'Cancel');
  const review = el('button', { class: 'btn sm primary', type: 'button' }, 'Review changes');
  clear(card).append(el('h3', null, icon('edit'), `Editing ${m.file}`), el('div', { class: 'faint', style: { fontSize: '12px', marginBottom: '8px' }, text: 'Separate entries with a line containing only §. Running sessions keep the old snapshot until they restart.' }), ta,
    el('div', { class: 'row', style: { margin: '10px 0 6px' } }, count, el('span', { class: 'spacer' }), cancel, review), meter);
  cancel.addEventListener('click', () => memoryView(card.closest('.pane-scroll'), profile));
  review.addEventListener('click', async () => {
    try {
      const pv = await api('/api/manage/memory/preview', { body: { profile, target, content: ta.value, base_sha256: m.sha256 } });
      if (!pv.changed) { toast('No changes'); return; }
      if (pv.over_limit) { toast(`Over the ${num(pv.limit)}-character budget (${num(pv.chars)}). Trim it first.`, 'err'); return; }
      const ok = await confirmDialog({ title: `Save ${m.file}?`, body: el('div', { class: 'stack' }, el('p', { style: { margin: 0 }, text: 'This changes what the agent remembers about you and your setup.' }), diffView(pv.diff)), confirmLabel: 'Save memory', wide: true });
      if (!ok) return;
      const r = await api('/api/manage/memory/save', { body: { profile, target, content: ta.value, base_sha256: m.sha256, confirm: true } });
      toast(`Saved${r.backup ? ` · backup ${r.backup}` : ''}`, 'ok');
      memoryView(card.closest('.pane-scroll'), profile);
    } catch (e) { toast(e.message, 'err'); }
  });
}

// ---------------------------------------------------------------------------- cron
async function cronView(root) {
  const d = await api('/api/manage/cron?profile=all');
  sub(`${d.jobs.length} scheduled jobs · read-only (managed by the agents’ cronjob tool)`);
  actions();
  clear(root);
  if (!d.jobs.length) { root.append(emptyState('calendar', 'No cron jobs', 'None of the profiles has scheduled jobs.')); return; }
  const stack = el('div', { class: 'stack' });
  for (const j of d.jobs) {
    const status = !j.enabled ? ['grey', 'paused'] : j.last_status === 'error' || j.last_error ? ['red', 'failing'] : ['green', j.state || 'scheduled'];
    const card = el('div', { class: 'card' },
      el('div', { class: 'row', style: { marginBottom: '10px' } }, el('span', { class: `dot ${status[0]}` }), el('strong', { text: j.name || j.id }), el('span', { class: 'tag', text: pLabel(j.profile).toLowerCase() }), el('span', { class: 'tag mono', text: j.schedule || '' }), el('span', { class: 'spacer' }), el('span', { class: 'faint', style: { fontSize: '12px' }, text: status[1] })),
      el('div', { class: 'kv' },
        el('div', { class: 'k', text: 'Next run' }), el('div', { class: 'v', text: j.next_run_at ? fullStamp(j.next_run_at) : '—' }),
        el('div', { class: 'k', text: 'Last run' }), el('div', { class: 'v', text: j.last_run_at ? `${fullStamp(j.last_run_at)} · ${j.last_status || ''}` : 'never' }),
        el('div', { class: 'k', text: 'Delivers to' }), el('div', { class: 'v', text: j.deliver || '—' }),
        el('div', { class: 'k', text: 'Model · skills' }), el('div', { class: 'v', text: `${j.model || 'default'} · ${(j.skills || []).join(', ') || '—'}` }),
        j.workdir ? el('div', { class: 'k', text: 'Workdir' }) : null, j.workdir ? el('div', { class: 'v', text: j.workdir }) : null,
        j.last_error ? el('div', { class: 'k', text: 'Last error' }) : null, j.last_error ? el('div', { class: 'v', style: { color: 'var(--red)' }, text: j.last_error }) : null),
      el('details', { class: 'fold', style: { marginTop: '10px' } }, el('summary', null, icon('chev', 'chev'), 'Prompt'), el('pre', { class: 'out wrap', style: { marginTop: '6px' }, text: j.prompt })));
    stack.append(card);
  }
  root.append(stack);
}

// ---------------------------------------------------------------------------- config
async function configView(root, profile) {
  const d = await api(`/api/manage/config?profile=${profile}`);
  const s = d.summary;
  sub('Read-only. Secrets are redacted; .env values are never shown.');
  actions(copyButton(() => d.yaml, 'btn sm', 'Copy redacted YAML'));
  clear(root);
  const kv = el('div', { class: 'kv' });
  const add = (k, v) => kv.append(el('div', { class: 'k', text: k }), el('div', { class: 'v', text: v === undefined || v === null || v === '' ? '—' : typeof v === 'object' ? JSON.stringify(v) : String(v) }));
  add('Model', s.model); add('Provider', s.provider); add('Approvals', s.approvals); add('Timezone', s.timezone);
  add('Compression', s.compression); add('TTS', s.tts); add('STT', s.stt); add('Memory', s.memory); add('Platforms', (s.platforms || []).join(', '));
  add('Webapp', s.webapp);
  root.append(el('div', { class: 'card', style: { marginBottom: '16px' } }, el('h3', null, icon('sliders'), 'Summary'), kv));
  const ts = el('div', { class: 'card', style: { marginBottom: '16px' } }, el('h3', null, icon('tool'), 'Toolsets by platform'));
  for (const [plat, list] of Object.entries(s.toolsets || {})) ts.append(el('div', { style: { marginBottom: '10px' } }, el('div', { class: 'k', style: { marginBottom: '6px' }, text: plat }), el('div', { class: 'toolset-list' }, list.map(t => el('span', { class: 'tag mono', text: t })))));
  root.append(ts);
  root.append(el('details', { class: 'fold' }, el('summary', null, icon('chev', 'chev'), 'Full config.yaml (redacted, comments removed)'), el('pre', { class: 'out', style: { marginTop: '8px', maxHeight: '70vh' }, text: d.yaml })));
}

// ---------------------------------------------------------------------------- system
async function systemView(root) {
  const sys = await api('/api/manage/system');
  const gw = sys.gateway, disk = sys.disk, br = sys.bridge;
  sub(`Hermes gateway ${gw.service}${gw.version ? ` · v${gw.version}` : ''}`);
  const refresh = el('button', { class: 'btn sm', type: 'button' }, icon('refresh'), 'Refresh');
  refresh.addEventListener('click', () => systemView(root));
  actions(refresh);
  clear(root);
  const gwUp = gw.service === 'active' || gw.pid_alive;
  const cards = el('div', { class: 'grid' },
    statCard('Gateway', gwUp ? 'Running' : gw.service, gwUp ? 'green' : 'red', `${gw.manager}: ${gw.service} · state: ${gw.state || '—'}`),
    statCard('Uptime', duration(gw.uptime), null, gw.updated_at ? `state updated ${ago(gw.updated_at)}` : ''),
    statCard('Web bridge', br.connected ? 'Connected' : 'Disconnected', br.connected ? 'green' : 'amber', br.connected ? `since ${ago(br.connected_at)} · ${br.capabilities.length} capabilities` : (br.error || (br.token_present ? 'reconnecting' : 'Hermes is not running'))),
    statCard('~/.hermes', disk.hermes_bytes !== null ? bytes(disk.hermes_bytes) : 'measuring…', null, `disk: ${bytes(disk.fs_used)} used of ${bytes(disk.fs_total)} · ${bytes(disk.fs_free)} free`));
  root.append(cards);
  root.append(el('div', { class: 'section-title', text: 'Chat apps' }));
  const sigGrid = el('div', { class: 'grid' });
  for (const p of Object.keys(gw.chat || {})) {
    const s = gw.chat?.[p];
    if (!s) continue;
    sigGrid.append(statCard(`${pLabel(p)} · ${platformLabel(s.platform)}`, s.state === 'connected' ? 'Connected' : 'Disconnected', s.state === 'connected' ? 'green' : 'red', `last change ${s.at}`));
  }
  if (!sigGrid.childNodes.length) sigGrid.append(el('div', { class: 'faint', text: 'No chat app is connected.' }));
  root.append(sigGrid);

  root.append(el('div', { class: 'section-title' }, 'Logs', el('span', { class: 'faint', style: { textTransform: 'none', letterSpacing: 0, fontWeight: 500 }, text: '· secrets and phone numbers redacted' })));
  const sel = el('select', { class: 'chip' }, el('option', { value: 'gateway', text: 'gateway.log' }), el('option', { value: 'errors', text: 'errors.log' }), el('option', { value: 'agent', text: 'agent.log' }));
  const lvl = el('select', { class: 'chip' }, el('option', { value: '', text: 'All levels' }), el('option', { value: 'WARNING', text: 'Warnings+' }), el('option', { value: 'ERROR', text: 'Errors' }));
  const q = el('input', { type: 'search', placeholder: 'Filter lines', 'aria-label': 'Filter log lines' });
  const box = el('div', { class: 'logbox' }, 'Loading…');
  const fileLbl = el('span', { class: 'faint mono', style: { fontSize: '11.5px' } });
  root.append(el('div', { class: 'row wrap', style: { marginBottom: '10px' } }, sel, lvl, el('label', { class: 'search', style: { flex: '1', minWidth: '180px' } }, icon('search'), q), fileLbl), box);
  let lines = [];
  const draw = () => {
    const f = q.value.toLowerCase();
    const want = lvl.value;
    clear(box);
    const shown = lines.filter(l => (!f || l.toLowerCase().includes(f)) && (!want || (want === 'ERROR' ? / (ERROR|CRITICAL) /.test(l) : / (WARNING|ERROR|CRITICAL) /.test(l))));
    for (const l of shown) {
      const m = l.match(/ (DEBUG|INFO|WARNING|ERROR|CRITICAL) /);
      box.append(el('div', { class: m ? `lv-${m[1]}` : '', text: l }));
    }
    if (!shown.length) box.append(el('div', { class: 'faint', text: 'No lines.' }));
    box.scrollTop = box.scrollHeight;
  };
  const loadLog = async () => {
    try { const d = await api(`/api/manage/logs?name=${sel.value}&n=200`); lines = d.lines; fileLbl.textContent = d.file; draw(); }
    catch (e) { clear(box).append(el('div', { text: e.message })); }
  };
  sel.addEventListener('change', loadLog); lvl.addEventListener('change', draw); q.addEventListener('input', debounce(draw, 100));
  loadLog();
}

function statCard(label, value, dot, foot) {
  return el('div', { class: 'card' },
    el('div', { class: 'stat' }, el('span', { class: 'lbl', text: label }), el('span', { class: 'num', style: { fontSize: '19px' } }, dot ? el('span', { class: `dot ${dot}`, style: { marginRight: '9px', verticalAlign: '3px' } }) : null, value)),
    foot ? el('div', { class: 'faint', style: { fontSize: '12px', marginTop: '6px' }, text: foot }) : null);
}
