// Capabilities: what each agent can do, and adding skills — all through Hermes' own APIs, every change confirmed.
// Registry content (hub search results, SKILL.md previews, scan findings) is untrusted data: rendered as text only.
import { el, icon, clear, api, toast, emptyState, skeletonList, storage, debounce, avatarFor, num, app, platformLabel } from '../util.js';
import { renderMarkdown } from '../md.js';
import { confirmDialog } from '../ui.js';
import { state, go } from '../app.js';

export const hasList = true;
export const hasDetail = (route) => route.parts.length > 1;

const SECTIONS = [
  ['overview', 'Overview', 'activity'], ['skills', 'Installed skills', 'book'], ['discover', 'Discover skills', 'search'],
  ['create', 'Create a skill', 'plus'], ['toolsets', 'Toolsets', 'tool'], ['mcp', 'MCP servers', 'cpu'],
  ['plugins', 'Plugins', 'layers'], ['platforms', 'Platforms', 'bubble'],
];
const cache = new Map(); // profile -> overview

const curProfile = () => state.route.parts[0] || storage.get('caps.profile', state.boot?.profiles?.[0]?.id || 'default');
const pLabel = (p) => (state.boot?.profiles || []).find(x => x.id === p)?.label || p;

export function renderList(container) {
  container.append(el('div', { class: 'list-head' }, el('div', { class: 'list-title' }, el('h2', { text: 'Capabilities' }))),
    el('div', { class: 'list-body', id: 'caps-list' }));
  drawNav();
}
export function leave() { }

function drawNav() {
  const body = document.getElementById('caps-list');
  if (!body) return;
  const [p = curProfile(), sec] = state.route.parts;
  clear(body);
  body.append(el('div', { class: 'group-label', text: 'Agent' }));
  for (const pr of state.boot?.profiles || []) {
    body.append(el('a', { class: `nav-item ${p === pr.id ? 'selected' : ''}`, href: `#/caps/${pr.id}/${sec || 'overview'}` }, avatarFor(pr.id, pr.label, 'sm'), pr.label));
  }
  body.append(el('div', { class: 'group-label', text: pLabel(p) }));
  for (const [id, label, ic] of SECTIONS) body.append(el('a', { class: `nav-item ${sec === id ? 'selected' : ''}`, href: `#/caps/${p}/${id}` }, icon(ic), label));
}

async function overview(profile, force) {
  if (!force && cache.has(profile) && Date.now() - cache.get(profile).at < 30000) return cache.get(profile).data;
  const data = await api(`/api/caps/overview?profile=${profile}`);
  cache.set(profile, { at: Date.now(), data });
  return data;
}

export function renderMain(main, route) {
  let [profile, sec, ...rest] = route.parts;
  drawNav();
  if (!profile || !sec) {
    if (matchMedia('(max-width: 820px)').matches && !profile) { clear(main); return; }
    profile = profile || curProfile(); sec = 'overview';
  }
  storage.set('caps.profile', profile);
  storage.set('last.caps', location.hash);
  const label = SECTIONS.find(s => s[0] === sec)?.[1] || 'Capabilities';
  const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
  back.addEventListener('click', () => go('#/caps'));
  const sub = el('div', { class: 'subline' });
  const acts = el('div', { class: 'actions' });
  const scroll = el('div', { class: 'pane-scroll' }, skeletonList(4));
  clear(main).append(el('div', { class: 'pane-head' }, back, avatarFor(profile, pLabel(profile)), el('div', { class: 'titles' }, el('h1', { text: `${label} · ${pLabel(profile)}` }), sub), acts),
    el('div', { class: 'pane-body' }, scroll));
  const ctx = { profile, scroll, sub, acts, rest };
  const fn = { overview: viewOverview, skills: viewSkills, discover: viewDiscover, create: viewCreate, toolsets: viewToolsets, mcp: viewMcp, plugins: viewPlugins, platforms: viewPlatforms }[sec] || viewOverview;
  fn(ctx).catch(e => clear(scroll).append(emptyState('alert', 'Couldn’t load this page', e.message)));
}

function sw(on, onChange, disabled) {
  const b = el('button', { class: `switch ${on ? 'on' : ''}`, type: 'button', role: 'switch', 'aria-checked': on ? 'true' : 'false', disabled: disabled ? true : null }, el('i'));
  b.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); onChange(!on, b); });
  return b;
}

function errs(ctx, d) {
  for (const [k, v] of Object.entries(d.errors || {})) ctx.scroll.prepend(el('div', { class: 'banner warn', style: { marginBottom: '10px' } }, icon('alert'), el('div', { text: `${k}: ${v}` })));
}

// ------------------------------------------------------------------ overview
async function viewOverview(ctx) {
  const d = await overview(ctx.profile, true);
  ctx.sub.append('What this agent can do right now, read from Hermes.');
  clear(ctx.scroll);
  errs(ctx, d);
  const stat = (label, value, sub, href) => {
    const c = el('a', { class: 'card', href, style: { textDecoration: 'none', color: 'inherit' } }, el('div', { class: 'stat' }, el('span', { class: 'lbl', text: label }), el('span', { class: 'num', text: value })), sub ? el('div', { class: 'faint', style: { fontSize: '12px', marginTop: '6px' }, text: sub }) : null);
    return c;
  };
  const en = d.skills.filter(s => s.enabled).length;
  const used = state.status?.gateway?.chat?.[ctx.profile]?.platform; // the chat app this agent is really on
  const chatPlat = d.platform_toolsets[used] ? used : Object.keys(d.platform_toolsets).find(p => app.platforms[p]) || 'cli';
  const sig = d.platform_toolsets[chatPlat]?.enabled || [];
  const plats = d.messaging.filter(p => p.enabled || p.configured);
  const p = ctx.profile;
  ctx.scroll.append(el('div', { class: 'grid' },
    stat('Skills', `${en} / ${d.skills.length}`, 'enabled / installed', `#/caps/${p}/skills`),
    stat(`${platformLabel(chatPlat)} toolsets`, String(sig.length), sig.slice(0, 6).join(', '), `#/caps/${p}/toolsets`),
    stat('MCP servers', String(d.mcp.length), d.mcp.map(m => m.name).join(', ') || 'none configured', `#/caps/${p}/mcp`),
    stat('Plugins', `${d.plugins.filter(x => x.enabled).length} / ${d.plugins.length}`, 'enabled / available', `#/caps/${p}/plugins`),
    stat('Platforms', String(plats.length), plats.map(x => `${x.name}${x.state && x.state !== 'running' && x.state !== 'connected' ? ` (${x.state.replace(/_/g, ' ')})` : ''}`).join(', ') || 'none', `#/caps/${p}/platforms`)));
  ctx.scroll.append(el('div', { class: 'section-title', text: 'Add capabilities' }),
    el('div', { class: 'row wrap' }, el('a', { class: 'btn', href: `#/caps/${p}/discover` }, icon('search'), 'Search the skills hub'), el('a', { class: 'btn', href: `#/caps/${p}/create` }, icon('plus'), 'Create a skill')));
}

// ------------------------------------------------------------------ installed skills
async function viewSkills(ctx) {
  const d = await overview(ctx.profile, true);
  clear(ctx.scroll);
  errs(ctx, d);
  ctx.sub.append(`${d.skills.length} skills · disabled skills stay installed but the agent won’t load them`);
  const search = el('input', { type: 'search', placeholder: 'Filter skills', 'aria-label': 'Filter skills' });
  const list = el('div');
  ctx.scroll.append(el('label', { class: 'search', style: { marginBottom: '14px', maxWidth: '420px' } }, icon('search'), search), list);
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    clear(list);
    const groups = new Map();
    for (const s of d.skills) {
      if (q && !`${s.name} ${s.description} ${s.category}`.toLowerCase().includes(q)) continue;
      const g = s.category || 'uncategorised';
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(s);
    }
    if (!groups.size) list.append(el('div', { class: 'faint', text: 'No skills match.' }));
    for (const [g, items] of [...groups.entries()].sort()) {
      list.append(el('div', { class: 'section-title' }, g, el('span', { class: 'faint', text: String(items.length) })));
      for (const s of items) {
        const row = el('div', { class: 'cap-row' },
          el('div', { class: 'cap-main' }, el('div', { class: 'cap-name' }, s.name, s.provenance ? el('span', { class: 'tag', text: s.provenance }) : null, s.locked ? el('span', { class: 'tag amber', text: 'locked' }) : null),
            el('div', { class: 'cap-desc', text: s.description || '' })),
          sw(!!s.enabled, async (next, btn) => {
            const ok = await confirmDialog({ title: `${next ? 'Enable' : 'Disable'} “${s.name}”?`, body: next ? `${pLabel(ctx.profile)} will be able to load this skill again.` : `${pLabel(ctx.profile)} will stop loading this skill. It stays installed and can be turned back on.`, confirmLabel: next ? 'Enable' : 'Disable', danger: !next });
            if (!ok) return;
            btn.disabled = true;
            try { await api('/api/caps/skill/toggle', { body: { profile: ctx.profile, name: s.name, enabled: next, confirm: true } }); s.enabled = next; cache.delete(ctx.profile); toast(`${s.name} ${next ? 'enabled' : 'disabled'}`, 'ok'); draw(); }
            catch (e) { toast(e.message, 'err'); btn.disabled = false; }
          }, !state.boot?.allow_writes || s.name === 'hermes-agent'));
        list.append(row);
      }
    }
  };
  search.addEventListener('input', debounce(draw, 100));
  draw();
}

// ------------------------------------------------------------------ discover (hub search / catalog / identifier)
const TRUST_CLS = { builtin: 'running', official: 'running', trusted: 'accent', community: 'amber' };
const VERDICT_CLS = { safe: 'running', caution: 'amber', dangerous: 'red' };

async function viewDiscover(ctx) {
  const ident = ctx.rest.length ? decodeURIComponent(ctx.rest.join('/')) : null;
  if (ident) return viewHubSkill(ctx, ident);
  ctx.sub.append('Search Hermes’ public skills hub and the official optional-skills catalog. Searches run inside Hermes; nothing installs without your confirmation.');
  clear(ctx.scroll);
  const input = el('input', { type: 'search', placeholder: 'Search skills, e.g. “calendar”, “pdf”, “home assistant”', 'aria-label': 'Search skills' });
  input.value = storage.get('caps.q', '');
  const source = el('select', { class: 'chip', 'aria-label': 'Source' }, ['all', 'official', 'skills-sh', 'github', 'clawhub', 'lobehub', 'well-known', 'browse-sh', 'anthropic', 'openai', 'huggingface'].map(s => el('option', { value: s, text: s === 'all' ? 'All sources' : s })));
  source.value = storage.get('caps.source', 'all');
  const go1 = el('button', { class: 'btn primary', type: 'button' }, 'Search');
  const ident2 = el('input', { class: 'input', placeholder: 'GitHub URL, owner/repo/path, hub identifier, or https://…/SKILL.md', style: { flex: '1', minWidth: '220px' } });
  const reviewUrl = el('button', { class: 'btn', type: 'button' }, icon('eye'), 'Review');
  const results = el('div', { class: 'stack' });
  ctx.scroll.append(
    el('div', { class: 'row wrap', style: { marginBottom: '10px' } }, el('label', { class: 'search', style: { flex: '1', minWidth: '240px' } }, icon('search'), input), source, go1),
    el('div', { class: 'row wrap', style: { marginBottom: '18px' } }, icon('external'), ident2, reviewUrl),
    results);
  const openIdent = (id) => go(`#/caps/${ctx.profile}/discover/${encodeURIComponent(id)}`);
  reviewUrl.addEventListener('click', () => { const v = ident2.value.trim(); if (v) openIdent(v); });
  ident2.addEventListener('keydown', (e) => { if (e.key === 'Enter') reviewUrl.click(); });
  const row = (r) => {
    const a = el('a', { class: 'cap-row', href: `#/caps/${ctx.profile}/discover/${encodeURIComponent(r.identifier)}` },
      el('div', { class: 'cap-main' }, el('div', { class: 'cap-name' }, r.name, el('span', { class: `tag ${TRUST_CLS[r.trust_level] || ''}`, text: r.trust_level || 'unknown trust' }), el('span', { class: 'tag', text: r.source }), r.installed ? el('span', { class: 'tag running', text: 'installed' }) : null),
        el('div', { class: 'cap-desc', text: r.description || '' }), el('div', { class: 'faint mono', style: { fontSize: '11px' }, text: r.identifier })),
      icon('chev'));
    return a;
  };
  const search = async () => {
    const q = input.value.trim();
    storage.set('caps.q', q); storage.set('caps.source', source.value);
    clear(results).append(skeletonList(4));
    try {
      if (!q) {
        const d = await api(`/api/caps/hub/official?profile=${ctx.profile}`);
        clear(results).append(el('div', { class: 'section-title' }, 'Official optional-skills catalog', el('span', { class: 'faint', text: String(d.skills.length) })));
        const groups = new Map();
        for (const s of d.skills) { const g = s.category || 'other'; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(s); }
        for (const [g, items] of [...groups.entries()].sort()) { results.append(el('div', { class: 'group-label', text: g })); items.forEach(s => results.append(row(s))); }
        return;
      }
      const d = await api(`/api/caps/hub/search?profile=${ctx.profile}&q=${encodeURIComponent(q)}&source=${source.value}`);
      clear(results);
      if (d.timed_out) results.append(el('div', { class: 'banner warn' }, icon('clock'), el('div', { text: 'Some sources timed out; results may be incomplete.' })));
      if (!d.results.length) results.append(el('div', { class: 'faint', text: 'No skills found.' }));
      d.results.forEach(r => results.append(row(r)));
    } catch (e) { clear(results).append(el('div', { class: 'banner err' }, icon('alert'), el('div', { text: e.message }))); }
  };
  go1.addEventListener('click', search);
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') search(); });
  search();
}

async function viewHubSkill(ctx, ident) {
  const back = el('a', { class: 'btn sm ghost', href: `#/caps/${ctx.profile}/discover` }, icon('back'), 'Results');
  clear(ctx.scroll).append(back, el('div', { class: 'faint', style: { margin: '14px 0' }, text: 'Fetching the skill and running Hermes’ security scan…' }), skeletonList(3));
  let d;
  try { d = await api(`/api/caps/hub/preview?profile=${ctx.profile}&identifier=${encodeURIComponent(ident)}`); }
  catch (e) { clear(ctx.scroll).append(back, el('div', { class: 'banner err', style: { marginTop: '12px' } }, icon('alert'), el('div', { text: e.message }))); return; }
  const scan = d.scan || {};
  const blocked = scan.policy === 'block';
  clear(ctx.scroll);
  ctx.sub.append(el('span', { class: 'mono', text: d.identifier }));
  const install = el('button', { class: 'btn primary', type: 'button', disabled: (blocked || !state.boot?.allow_writes || scan.error) ? true : null }, icon('plus'), `Install into ${pLabel(ctx.profile)}`);
  const profSel = el('select', { class: 'chip', 'aria-label': 'Install into profile' }, (state.boot?.profiles || []).map(p => el('option', { value: p.id, text: p.label })));
  profSel.value = ctx.profile;
  profSel.addEventListener('change', () => { install.replaceChildren(icon('plus'), `Install into ${pLabel(profSel.value)}`); });
  ctx.acts.append(profSel, install);
  const verdict = scan.verdict || (scan.error ? 'scan failed' : 'unknown');
  const sc = scan.severity_counts || {};
  ctx.scroll.append(el('div', { class: 'card', style: { marginBottom: '14px' } },
    el('div', { class: 'row wrap', style: { marginBottom: '10px' } }, el('strong', { style: { fontSize: '15px' }, text: d.name || ident }),
      el('span', { class: `tag ${TRUST_CLS[d.trust_level] || ''}`, text: `trust: ${d.trust_level || 'unknown'}` }), el('span', { class: 'tag', text: d.source || '' }),
      el('span', { class: `tag ${VERDICT_CLS[scan.verdict] || 'amber'}`, text: `scan: ${verdict}` }), scan.policy ? el('span', { class: `tag ${scan.policy === 'allow' ? 'running' : scan.policy === 'block' ? 'red' : 'amber'}`, text: `policy: ${scan.policy}` }) : null),
    el('div', { class: 'cap-desc', style: { whiteSpace: 'normal' }, text: d.description || '' }),
    d.repo ? el('div', { class: 'faint mono', style: { fontSize: '11.5px', marginTop: '6px' }, text: d.repo }) : null));
  const scanCard = el('div', { class: `banner ${scan.verdict === 'safe' ? 'info' : blocked || scan.verdict === 'dangerous' ? 'err' : 'warn'}`, style: { marginBottom: '14px' } }, icon(scan.verdict === 'safe' ? 'check' : 'alert'),
    el('div', null, el('div', { style: { fontWeight: 600 }, text: scan.error ? `Security scan unavailable: ${scan.error}` : `Security scan: ${verdict}${scan.summary ? ' — ' + scan.summary : ''}` }),
      scan.policy_reason ? el('div', { text: scan.policy_reason }) : null,
      Object.keys(sc).length ? el('div', { class: 'faint', text: `critical ${sc.critical || 0} · high ${sc.high || 0} · medium ${sc.medium || 0} · low ${sc.low || 0}` }) : null,
      blocked ? el('div', { style: { fontWeight: 600, marginTop: '4px' }, text: 'Hermes’ install policy blocks this skill, so it can’t be installed from here.' }) : null));
  ctx.scroll.append(scanCard);
  if (scan.findings?.length) {
    const t = el('div', { class: 'stack', style: { gap: '4px' } });
    for (const f of scan.findings) t.append(el('div', { class: 'row', style: { fontSize: '12.5px', alignItems: 'flex-start' } }, el('span', { class: `tag ${f.severity === 'critical' || f.severity === 'high' ? 'red' : f.severity === 'medium' ? 'amber' : ''}`, text: f.severity }), el('span', { class: 'mono faint', text: `${f.file}${f.line ? ':' + f.line : ''}` }), el('span', { text: `${f.category}: ${f.description}` })));
    ctx.scroll.append(el('details', { class: 'fold', open: true, style: { marginBottom: '14px' } }, el('summary', null, icon('chev', 'chev'), `Findings (${scan.findings.length})`), t));
  }
  if (d.files?.length) ctx.scroll.append(el('details', { class: 'fold', style: { marginBottom: '14px' } }, el('summary', null, icon('chev', 'chev'), `Files (${d.files.length})`), el('pre', { class: 'out', text: d.files.join('\n') })));
  const mdView = el('div', { class: 'card' }, renderMarkdown(d.skill_md || '(no SKILL.md content returned)'));
  const raw = el('pre', { class: 'out wrap', style: { display: 'none', maxHeight: '70vh' }, text: d.skill_md || '' });
  const toggleRaw = el('button', { class: 'btn ghost sm', type: 'button' }, 'Show raw');
  toggleRaw.addEventListener('click', () => { const r = raw.style.display === 'none'; raw.style.display = r ? '' : 'none'; mdView.style.display = r ? 'none' : ''; toggleRaw.textContent = r ? 'Show rendered' : 'Show raw'; });
  ctx.scroll.append(el('div', { class: 'section-title' }, 'SKILL.md', el('span', { class: 'spacer' }), toggleRaw), mdView, raw);
  const logBox = el('div');
  ctx.scroll.prepend(logBox);
  install.addEventListener('click', async () => {
    const target = profSel.value;
    const body = el('div', { class: 'stack' },
      el('p', { style: { margin: 0 }, text: `Hermes will download “${d.name || ident}” from ${d.source || 'its source'} and install it into ${pLabel(target)}. The agent can use it from its next turn.` }),
      el('div', { class: 'kv' }, el('div', { class: 'k', text: 'Identifier' }), el('div', { class: 'v', text: d.identifier }), el('div', { class: 'k', text: 'Trust' }), el('div', { class: 'v', text: d.trust_level || '?' }), el('div', { class: 'k', text: 'Scan' }), el('div', { class: 'v', text: `${verdict} · policy ${scan.policy || '?'}` })),
      scan.verdict !== 'safe' ? el('div', { class: 'banner warn' }, icon('alert'), el('div', { text: 'The scan did not mark this skill safe. Read the findings and SKILL.md above before installing.' })) : null);
    const ok = await confirmDialog({ title: 'Install this skill?', body, confirmLabel: 'Install', danger: scan.verdict !== 'safe', iconName: 'plus' });
    if (!ok) return;
    install.disabled = true;
    try {
      const r = await api('/api/caps/hub/install', { body: { profile: target, identifier: d.identifier, reviewed: true, confirm: true } });
      await pollAction(r.action, logBox, target);
    } catch (e) { toast(e.message, 'err'); install.disabled = false; }
  });
}

async function pollAction(name, box, profile) {
  const pre = el('pre', { class: 'out', style: { maxHeight: '260px' } });
  const status = el('div', { class: 'row' }, el('span', { class: 'spinner' }), 'Installing…');
  clear(box).append(el('div', { class: 'card', style: { marginBottom: '14px' } }, status, pre));
  for (let i = 0; i < 180; i++) {
    await new Promise(r => setTimeout(r, 1500));
    let s;
    try { s = await api(`/api/caps/hub/action?name=${encodeURIComponent(name)}`); } catch (e) { continue; }
    pre.textContent = s.lines.join('\n'); pre.scrollTop = pre.scrollHeight;
    if (!s.running) {
      const ok = s.exit_code === 0 && !s.blocked;
      clear(status).append(icon(ok ? 'check' : 'alert'), ok ? `Installed into ${pLabel(profile)}.` : (s.blocked || `Install failed (exit ${s.exit_code}).`));
      toast(ok ? 'Skill installed' : 'Install did not complete', ok ? 'ok' : 'err');
      cache.delete(profile);
      return;
    }
  }
  clear(status).append(icon('clock'), 'Still running; check the skills list later.');
}

// ------------------------------------------------------------------ create
async function viewCreate(ctx) {
  ctx.sub.append('A new SKILL.md, created through Hermes’ own skills API.');
  clear(ctx.scroll);
  const name = el('input', { class: 'input', placeholder: 'e.g. weekly-summary', autocomplete: 'off', spellcheck: 'false' });
  const category = el('input', { class: 'input', placeholder: 'optional, e.g. productivity', autocomplete: 'off', spellcheck: 'false' });
  const desc = el('input', { class: 'input', placeholder: 'When should the agent use this skill? (one line)' });
  const bodyTa = el('textarea', { class: 'editor', style: { minHeight: '260px' }, placeholder: '# Steps\n\n1. …' });
  const field = (l, i, h) => el('div', { class: 'field', style: { marginBottom: '12px' } }, el('label', { text: l }), i, h ? el('div', { class: 'faint', style: { fontSize: '12px' }, text: h }) : null);
  const review = el('button', { class: 'btn primary', type: 'button', disabled: state.boot?.allow_writes ? null : true }, icon('eye'), 'Review & create');
  ctx.scroll.append(field('Name', name, 'Letters, digits, “-”, “_”, “.”'), field('Category', category), field('Description', desc), field('Instructions (Markdown)', bodyTa), el('div', { class: 'row', style: { justifyContent: 'flex-end' } }, review));
  review.addEventListener('click', async () => {
    const n = name.value.trim(), c = category.value.trim(), de = desc.value.trim().replace(/\s+/g, ' ');
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(n)) { toast('Name: letters, digits, “-”, “_”, “.”', 'err'); return; }
    if (c && !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(c)) { toast('Category: lowercase letters, digits, “-”, “_”, “.”', 'err'); return; }
    if (!de) { toast('Add a description', 'err'); return; }
    const content = `---\nname: ${n}\ndescription: ${JSON.stringify(de)}\n---\n\n${bodyTa.value.trim() || `# ${n}\n\nDescribe the steps.`}\n`;
    const ok = await confirmDialog({ title: `Create “${n}” for ${pLabel(ctx.profile)}?`, wide: true, iconName: 'plus', confirmLabel: 'Create skill',
      body: el('div', { class: 'stack' }, el('p', { style: { margin: 0 }, text: 'The agent can start using it on its next turn.' }), el('pre', { class: 'out wrap', text: content })) });
    if (!ok) return;
    try { await api('/api/caps/skill/create', { body: { profile: ctx.profile, name: n, category: c || null, content, confirm: true } }); cache.delete(ctx.profile); toast('Skill created', 'ok'); go(`#/caps/${ctx.profile}/skills`); }
    catch (e) { toast(e.message, 'err'); }
  });
}

// ------------------------------------------------------------------ toolsets per platform
async function viewToolsets(ctx) {
  const d = await overview(ctx.profile, true);
  clear(ctx.scroll);
  errs(ctx, d);
  ctx.sub.append('Which tool groups the agent gets on each platform. Saved through Hermes’ config API.');
  const meta = new Map(d.toolsets.map(t => [t.name, t]));
  const used = state.status?.gateway?.chat?.[ctx.profile]?.platform;
  const plats = Object.keys(d.platform_toolsets).sort((a, b) => (a === used ? -1 : b === used ? 1 : app.platforms[a] && !app.platforms[b] ? -1 : app.platforms[b] && !app.platforms[a] ? 1 : a === 'cron' ? -1 : b === 'cron' ? 1 : a.localeCompare(b)));
  for (const plat of plats) {
    const cfg = d.platform_toolsets[plat];
    if (!cfg.known.length && cfg.enabled.every(x => x.startsWith('hermes-'))) continue;
    const universe = [...new Set([...cfg.known, ...cfg.enabled])].sort();
    const chosen = new Set(cfg.enabled);
    const grid = el('div', { class: 'toolset-grid' });
    for (const name of universe) {
      const t = meta.get(name);
      const cb = el('input', { type: 'checkbox' }); cb.checked = chosen.has(name);
      cb.addEventListener('change', () => { cb.checked ? chosen.add(name) : chosen.delete(name); save.disabled = sameSet(chosen, cfg.enabled); });
      grid.append(el('label', { class: 'toolset-opt', title: t?.description || '' }, cb, el('span', { class: 'mono', text: name }), t && t.available === false ? el('span', { class: 'tag amber', text: 'unavailable' }) : null));
    }
    const save = el('button', { class: 'btn sm primary', type: 'button', disabled: true }, 'Save');
    save.addEventListener('click', async () => {
      const next = universe.filter(n => chosen.has(n));
      const added = next.filter(n => !cfg.enabled.includes(n)), removed = cfg.enabled.filter(n => !next.includes(n));
      const ok = await confirmDialog({ title: `Change ${plat} toolsets for ${pLabel(ctx.profile)}?`, iconName: 'tool', confirmLabel: 'Save', danger: true,
        body: el('div', { class: 'stack' }, added.length ? el('div', null, el('strong', { text: 'Enable: ' }), added.join(', ')) : null, removed.length ? el('div', null, el('strong', { text: 'Disable: ' }), removed.join(', ')) : null,
          el('div', { class: 'faint', text: 'This changes what the agent is allowed to do on this platform. Running sessions may need a new turn or a gateway restart to pick it up.' })) });
      if (!ok) return;
      try { await api('/api/caps/toolsets/platform', { body: { profile: ctx.profile, platform: plat, toolsets: next, confirm: true } }); cfg.enabled = next; save.disabled = true; cache.delete(ctx.profile); toast('Saved', 'ok'); }
      catch (e) { toast(e.message, 'err'); }
    });
    ctx.scroll.append(el('div', { class: 'card', style: { marginBottom: '14px' } }, el('h3', null, icon(app.platforms[plat] ? 'bubble' : plat === 'cron' ? 'calendar' : 'terminal'), plat, el('span', { class: 'faint', style: { fontWeight: 500 }, text: `${cfg.enabled.length} enabled` }), el('span', { class: 'spacer' }), save), grid));
  }
}
function sameSet(set, arr) { return set.size === arr.length && arr.every(x => set.has(x)); }

// ------------------------------------------------------------------ MCP
async function viewMcp(ctx) {
  const d = await overview(ctx.profile, true);
  clear(ctx.scroll);
  errs(ctx, d);
  ctx.sub.append('Model Context Protocol servers configured for this agent.');
  if (!d.mcp.length) { ctx.scroll.append(emptyState('cpu', 'No MCP servers', 'This profile has no MCP servers configured.')); return; }
  for (const m of d.mcp) {
    const tools = el('div');
    const list = el('button', { class: 'btn sm', type: 'button' }, icon('tool'), 'List tools');
    list.addEventListener('click', async () => {
      list.disabled = true; clear(tools).append(el('div', { class: 'row faint' }, el('span', { class: 'spinner' }), 'Connecting to the server…'));
      try {
        const r = await api('/api/caps/mcp/tools', { body: { profile: ctx.profile, name: m.name } });
        clear(tools).append(r.ok ? el('div', { class: 'stack', style: { gap: '4px', marginTop: '10px' } }, r.tools.map(t => el('div', null, el('span', { class: 'mono', style: { color: 'var(--accent)' }, text: t.name }), el('span', { class: 'faint', text: `  ${t.description}` })))) : el('div', { class: 'banner err' }, icon('alert'), el('div', { text: r.error || 'Connection failed' })));
      } catch (e) { clear(tools).append(el('div', { class: 'faint', text: e.message })); }
      list.disabled = false;
    });
    ctx.scroll.append(el('div', { class: 'card', style: { marginBottom: '12px' } },
      el('div', { class: 'row' }, el('strong', { text: m.name }), el('span', { class: 'tag', text: m.transport || '' }), m.source === 'plugin' ? el('span', { class: 'tag', text: `plugin ${m.plugin || ''}` }) : null, el('span', { class: 'spacer' }), list,
        sw(m.enabled !== false, (next, btn) => toggleGeneric(ctx, `${next ? 'Enable' : 'Disable'} MCP server “${m.name}”?`, '/api/caps/mcp/toggle', { name: m.name, enabled: next }, btn, () => { m.enabled = next; viewMcp(ctx); }), !state.boot?.allow_writes)),
      el('div', { class: 'faint mono', style: { fontSize: '11.5px', marginTop: '6px' }, text: m.target || '' }),
      el('div', { class: 'faint', style: { fontSize: '12px', marginTop: '4px' }, text: Array.isArray(m.tools) ? `Allowed tools: ${m.tools.join(', ')}` : 'All tools allowed' }), tools));
  }
}

async function toggleGeneric(ctx, title, url, payload, btn, after) {
  const ok = await confirmDialog({ title, body: 'This changes what the agent can do. Hermes applies it on its next turn or restart.', confirmLabel: 'Confirm', danger: true });
  if (!ok) return;
  btn.disabled = true;
  try { await api(url, { body: { profile: ctx.profile, confirm: true, ...payload } }); cache.delete(ctx.profile); toast('Saved', 'ok'); after(); }
  catch (e) { toast(e.message, 'err'); btn.disabled = false; }
}

// ------------------------------------------------------------------ plugins
async function viewPlugins(ctx) {
  const d = await overview(ctx.profile, true);
  clear(ctx.scroll);
  errs(ctx, d);
  ctx.sub.append(`${d.plugins.filter(p => p.enabled).length} of ${d.plugins.length} enabled`);
  const search = el('input', { type: 'search', placeholder: 'Filter plugins', 'aria-label': 'Filter plugins' });
  const list = el('div');
  ctx.scroll.append(el('label', { class: 'search', style: { marginBottom: '14px', maxWidth: '420px' } }, icon('search'), search), list);
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    clear(list);
    for (const p of d.plugins.filter(p => !q || `${p.name} ${p.key} ${p.description}`.toLowerCase().includes(q)).sort((a, b) => (b.enabled - a.enabled) || a.name.localeCompare(b.name))) {
      list.append(el('div', { class: 'cap-row' },
        el('div', { class: 'cap-main' }, el('div', { class: 'cap-name' }, p.name, el('span', { class: 'tag', text: p.source || '' }), p.version ? el('span', { class: 'faint mono', style: { fontSize: '11px' }, text: `v${p.version}` }) : null),
          el('div', { class: 'cap-desc', text: (p.description || '').split('\n')[0] }), p.tools?.length ? el('div', { class: 'faint mono', style: { fontSize: '11px' }, text: p.tools.slice(0, 10).join(', ') + (p.tools.length > 10 ? '…' : '') }) : null),
        sw(p.enabled, (next, btn) => toggleGeneric(ctx, `${next ? 'Enable' : 'Disable'} plugin “${p.name}”?`, '/api/caps/plugin/toggle', { key: p.key, enabled: next }, btn, () => { p.enabled = next; draw(); }), !state.boot?.allow_writes)));
    }
  };
  search.addEventListener('input', debounce(draw, 100));
  draw();
}

// ------------------------------------------------------------------ platforms
async function viewPlatforms(ctx) {
  const d = await overview(ctx.profile, true);
  clear(ctx.scroll);
  errs(ctx, d);
  ctx.sub.append('Messaging platforms this agent is connected to (read-only here; credentials are never shown).');
  const on = d.messaging.filter(p => p.enabled || p.configured);
  const off = d.messaging.filter(p => !(p.enabled || p.configured));
  const card = (p) => el('div', { class: 'cap-row' }, el('div', { class: 'cap-main' }, el('div', { class: 'cap-name' }, p.name,
    el('span', { class: `tag ${p.enabled ? 'running' : ''}`, text: p.enabled ? 'enabled' : 'off' }), p.state ? el('span', { class: `tag ${/error|fail/.test(p.state) ? 'red' : /pending/.test(p.state) ? 'amber' : ''}`, text: p.state.replace(/_/g, ' ') }) : null),
    p.error_message ? el('div', { class: 'cap-desc', style: { color: 'var(--red)' }, text: p.error_message }) : null));
  ctx.scroll.append(el('div', { class: 'section-title', text: 'Connected' }));
  if (!on.length) ctx.scroll.append(el('div', { class: 'faint', text: 'None.' }));
  on.forEach(p => ctx.scroll.append(card(p)));
  ctx.scroll.append(el('details', { class: 'fold', style: { marginTop: '16px' } }, el('summary', null, icon('chev', 'chev'), `Not connected (${off.length})`), el('div', { style: { marginTop: '8px' } }, off.map(card))));
}
