// Cron: every Hermes cron job across profiles, recent run output, and read-only system schedules.
// All changes go through Hermes' own cron routes on the gateway, each behind a confirm dialog.
import { el, icon, clear, morphChildren, api, toast, ago, fullStamp, emptyState, skeletonList, storage, debounce, copyButton, avatarFor, toDate, app } from '../util.js';
import { renderMarkdown } from '../md.js';
import { confirmDialog, diffView } from '../ui.js';
import { state, go } from '../app.js';
import { openTranscript } from './chats.js';

export const hasList = true;
export const hasDetail = (route) => route.parts.length > 0;

let data = null;
let q = '';
let agentFilter = storage.get('cron.agent', 'all');
let timer = null;

const STATE_DOT = { scheduled: 'green', paused: 'grey', completed: 'grey', error: 'red' };

export function renderList(container) {
  const search = el('input', { type: 'search', placeholder: 'Search jobs', 'aria-label': 'Search jobs' });
  search.addEventListener('input', debounce(() => { q = search.value.trim().toLowerCase(); draw(); }, 100));
  const chips = el('div', { class: 'chips' });
  for (const p of [{ id: 'all', label: 'All agents' }, ...(state.boot?.profiles || [])]) {
    const c = el('button', { class: `chip ${agentFilter === p.id ? 'on' : ''}`, type: 'button' }, p.label);
    c.addEventListener('click', () => { agentFilter = p.id; storage.set('cron.agent', p.id); chips.querySelectorAll('.chip').forEach(x => x.classList.remove('on')); c.classList.add('on'); draw(); });
    chips.append(c);
  }
  const refresh = el('button', { class: 'icon-btn sm', type: 'button', title: 'Refresh', 'aria-label': 'Refresh' }, icon('refresh'));
  refresh.addEventListener('click', () => load(true));
  container.append(
    el('div', { class: 'list-head' }, el('div', { class: 'list-title' }, el('h2', { text: 'Cron' }), refresh),
      el('label', { class: 'search' }, icon('search'), search, el('span', { class: 'kbd' }, '/')), chips),
    el('div', { class: 'list-body', id: 'cron-list' }, skeletonList(5)));
  clearInterval(timer); timer = setInterval(() => load(), 30000);
  load();
}

export function leave() { clearInterval(timer); runView?.destroy(); runView = null; }

let runView = null; // the read-only transcript of one run (#/cron/run/<profile>/<session>/<job>)

export async function load(manual, rerender) {
  try {
    if (!data) rerender = true; // first load: render the page that was waiting for data
    data = await api('/api/cron/jobs');
    draw();
    if (manual) toast('Refreshed');
    const r = state.route;
    if (rerender && r.view === 'cron' && r.parts[0] === 'job') renderJob(document.getElementById('main'), r.parts[1], r.parts[2], true);
  } catch (e) {
    const b = document.getElementById('cron-list');
    if (b && !data) clear(b).append(emptyState('alert', 'Couldn’t load cron jobs', e.message));
  }
}

function draw() {
  const target = document.getElementById('cron-list');
  if (!target || !data) return;
  const parts = state.route.parts;
  // while a run is open, its job stays highlighted in the list
  const sel = parts[0] === 'run' ? `job/${parts[1]}/${parts[3] || ''}` : parts.join('/');
  const body = document.createElement('div'); // built off-screen, then morphed in
  const jobs = data.jobs.filter(j => (agentFilter === 'all' || j.profile === agentFilter) &&
    (!q || `${j.name} ${j.prompt} ${j.schedule_text} ${j.agent} ${(j.skills || []).join(' ')}`.toLowerCase().includes(q)));
  const groups = new Map();
  for (const j of jobs) { if (!groups.has(j.agent)) groups.set(j.agent, []); groups.get(j.agent).push(j); }
  if (!jobs.length) body.append(el('div', { class: 'empty', style: { height: 'auto', padding: '30px 10px' } }, el('p', { text: q ? 'No jobs match.' : 'No Hermes cron jobs for this filter.' })));
  for (const [agent, list] of groups) {
    body.append(el('div', { class: 'group-label' }, agent, el('span', { class: 'count', text: String(list.length) })));
    for (const j of list) {
      const key = `job/${j.profile}/${j.id}`;
      body.append(el('a', { class: `item ${sel === key ? 'selected' : ''}`, href: `#/cron/${key}`, title: j.name },
        el('span', { class: 'lead' }, el('span', { class: `dot ${j.last_status && /error|fail/.test(j.last_status) ? 'red' : STATE_DOT[j.state] || 'amber'}` })),
        el('span', { class: 't', text: j.name }),
        el('span', { class: 'when', text: j.state === 'paused' ? 'paused' : j.next_run_at ? relTime(j.next_run_at) : '—' }),
        el('span', { class: 'meta' }, el('span', { class: 'ell', text: j.schedule_text }), j.deliver ? el('span', { class: `tag ${app.platforms[j.deliver] ? 'chatapp' : ''}`, text: j.deliver }) : null)));
    }
  }
  body.append(el('div', { class: 'group-label', text: 'System (read-only)' }),
    el('a', { class: `nav-item ${sel === 'system' ? 'selected' : ''}`, href: '#/cron/system' }, icon('terminal'), 'System schedules'));
  morphChildren(target, [...body.childNodes]);
}

function relTime(t) {
  const d = toDate(t); if (!d) return '';
  const s = (d - Date.now()) / 1000;
  if (s < 0) return 'due';
  if (s < 3600) return `in ${Math.max(1, Math.round(s / 60))}m`;
  if (s < 86400) return `in ${Math.round(s / 3600)}h`;
  return `in ${Math.round(s / 86400)}d`;
}

export function renderMain(main, route) {
  draw();
  const [kind, a, b, c] = route.parts;
  if (kind !== 'run') { runView?.destroy(); runView = null; }
  if (kind === 'run') { storage.set('last.cron', location.hash); renderRun(main, a, b, c); return; }
  if (kind === 'system') { storage.set('last.cron', location.hash); renderSystem(main); return; }
  if (kind === 'job') { storage.set('last.cron', location.hash); renderJob(main, a, b); return; }
  const n = data?.jobs?.length;
  clear(main).append(emptyState('calendar', 'Scheduled jobs', `${n ?? 'All'} Hermes cron job${n === 1 ? '' : 's'}. Pick one to see its schedule, recent runs and output. Changes go through Hermes’ own cron interface and always ask first.`));
}

function head(main, title, sub, actions) {
  const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
  back.addEventListener('click', () => go('#/cron'));
  const scroll = el('div', { class: 'pane-scroll' });
  clear(main).append(el('div', { class: 'pane-head' }, back, el('div', { class: 'titles' }, el('h1', { text: title }), el('div', { class: 'subline' }, sub)), el('div', { class: 'actions' }, actions || [])),
    el('div', { class: 'pane-body' }, scroll));
  return scroll;
}

async function renderJob(main, profile, id, quiet) {
  if (!data) { clear(main).append(skeletonList(3)); return; }
  const j = data.jobs.find(x => x.profile === profile && x.id === id);
  if (!j) { clear(main).append(emptyState('calendar', 'Job not found', 'It may have been removed.')); return; }
  const scrollTop = main.querySelector('.pane-body')?.scrollTop;
  const can = state.boot?.allow_writes;
  const acts = [];
  const mk = (label, ic, fn, cls = '') => { const b = el('button', { class: `btn sm ${cls}`, type: 'button', disabled: can ? null : true }, icon(ic), label); b.addEventListener('click', fn); acts.push(b); return b; };
  if (j.enabled) mk('Pause', 'stop', () => act(j, 'pause'));
  else mk('Resume', 'restore', () => act(j, 'resume'));
  mk('Run now', 'bolt', () => act(j, 'trigger'));
  mk('Edit', 'edit', () => edit(main, j));
  mk('Delete', 'trash', () => act(j, 'delete'), 'danger');
  const badge = el('span', { class: `tag ${j.state === 'scheduled' ? 'running' : j.state === 'error' ? 'red' : ''}`, text: j.state });
  const scroll = head(main, j.name, [avatarFor(j.profile, j.agent, 'sm'), el('span', { text: j.agent }), badge, el('span', { class: 'tag mono hide-sm', text: j.id })], acts);
  const kv = el('div', { class: 'kv' });
  const add = (k, v, mono = true) => kv.append(el('div', { class: 'k', text: k }), el('div', { class: 'v', style: mono ? null : { fontFamily: 'var(--font)', fontSize: '13px' } }, v ?? '—'));
  add('Schedule', el('span', null, el('strong', { text: j.schedule_text }), el('span', { class: 'faint', text: `  ·  ${j.schedule_raw || ''}  ·  ${j.timezone}` })), false);
  add('Next run', j.enabled ? (j.next_run_at ? `${fullStamp(j.next_run_at)} (${relTime(j.next_run_at)})` : '—') : 'paused');
  add('Last run', j.last_run_at ? `${fullStamp(j.last_run_at)} · ${j.last_status || 'no result recorded'}` : 'never');
  if (j.last_error) add('Last error', el('span', { style: { color: 'var(--red)' }, text: j.last_error }));
  if (j.last_delivery_error) add('Delivery error', el('span', { style: { color: 'var(--amber)' }, text: j.last_delivery_error }));
  add('Delivers to', j.deliver || '—');
  add('Skills', j.skills?.length ? el('span', { class: 'toolset-list' }, j.skills.map(s => el('span', { class: 'tag mono', text: s }))) : '—');
  add('Model', j.model || 'profile default');
  if (j.workdir) add('Working dir', j.workdir);
  if (j.paused_reason) add('Paused because', j.paused_reason);
  if (j.failure_streak) add('Failure streak', String(j.failure_streak));
  scroll.append(el('div', { class: 'card', style: { marginBottom: '14px' } }, kv));
  scroll.append(el('div', { class: 'banner info', style: { marginBottom: '14px' } }, icon('info'),
    el('div', null, `Cron runs have no one present to approve anything. Commands that need approval are refused (approvals.cron_mode: ${j.cron_mode}).`)));
  scroll.append(el('details', { class: 'fold', open: true }, el('summary', null, icon('chev', 'chev'), 'Prompt'),
    el('div', { class: 'card', style: { marginTop: '8px' } }, renderMarkdown(j.prompt))));
  scroll.append(el('div', { class: 'section-title', text: 'Recent runs' }));
  const runsBox = el('div', { class: 'stack' }, skeletonList(2));
  scroll.append(runsBox);
  if (scrollTop) main.querySelector('.pane-body').scrollTop = scrollTop;
  try {
    const r = await api(`/api/cron/runs?profile=${j.profile}&job=${encodeURIComponent(j.id)}`);
    clear(runsBox);
    const runs = r.runs || [];
    if (!runs.length) runsBox.append(el('div', { class: 'faint', text: 'No runs yet. Each run shows up here with its status, duration and result.' }));
    for (const run of runs) runsBox.append(runCard(j, run));
  } catch (e) { clear(runsBox).append(el('div', { class: 'faint', text: e.message })); }
}

const RUN_OK = /^(completed|ok|complete|success)/i;
const RUN_BAD = /fail|error|unknown|missed|cancel/i;

/** One run: when, status, duration, delivery, the result summary, and links to the transcript / full output. */
function runCard(j, run) {
  const at = run.at ? run.at * 1000 : null;
  const status = run.status || run.output_status || (run.session_id ? 'finished' : 'unknown');
  const dot = RUN_BAD.test(status) || run.error ? 'red' : RUN_OK.test(status) ? 'green' : /running|claimed/.test(status) ? 'accent pulse' : 'amber';
  const card = el('div', { class: 'card run-card' });
  card.append(el('div', { class: 'row', style: { gap: '8px', flexWrap: 'wrap', fontSize: '13px' } },
    el('span', { class: `dot ${dot}` }), el('strong', { text: at ? fullStamp(at) : 'unknown time' }),
    el('span', { class: `tag ${RUN_BAD.test(status) ? 'red' : ''}`, text: status.replace(/_/g, ' ') }),
    run.duration_s ? el('span', { class: 'faint', text: `· ${fmtDuration(run.duration_s)}` }) : null,
    run.delivery ? el('span', { class: 'faint', text: `· delivery ${run.delivery}` }) : null,
    run.messages ? el('span', { class: 'faint hide-sm', text: `· ${run.messages} msgs` }) : null,
    typeof run.cost_usd === 'number' ? el('span', { class: 'faint hide-sm', text: `· ~$${run.cost_usd.toFixed(2)}` }) : null));
  if (run.error) card.append(el('div', { style: { color: 'var(--red)', fontSize: '12.5px', marginTop: '6px' }, text: run.error }));
  if (run.preview) card.append(el('div', { class: 'run-preview', text: run.preview }));
  const acts = el('div', { class: 'row', style: { gap: '6px', marginTop: '8px', flexWrap: 'wrap' } });
  if (run.session_id) acts.append(el('a', { class: 'btn sm', href: `#/cron/run/${j.profile}/${encodeURIComponent(run.session_id)}/${encodeURIComponent(j.id)}` }, icon('eye'), 'Open run'));
  else acts.append(el('span', { class: 'faint', style: { fontSize: '12px' }, text: 'Transcript not kept (the run’s session was deleted or never stored).' }));
  if (run.output_file) {
    const d = el('details', { class: 'fold', style: { width: '100%' } }, el('summary', null, icon('chev', 'chev'), icon('file'), 'Full output'));
    let filled = false;
    d.addEventListener('toggle', async () => {
      if (!d.open || filled) return; filled = true;
      try { const t = await api(`/api/cron/output?profile=${j.profile}&job=${encodeURIComponent(j.id)}&file=${encodeURIComponent(run.output_file)}`); d.append(el('div', { class: 'card', style: { marginTop: '8px' } }, el('div', { class: 'row', style: { justifyContent: 'flex-end' } }, copyButton(() => t.text)), renderMarkdown(t.text))); }
      catch (e) { d.append(el('div', { class: 'faint', text: e.message })); }
    });
    acts.append(d);
  }
  card.append(acts);
  return card;
}

function fmtDuration(sec) {
  if (sec < 60) return `${Math.round(sec)} s`;
  if (sec < 3600) return `${Math.floor(sec / 60)} min ${Math.round(sec % 60)} s`;
  return `${Math.floor(sec / 3600)} h ${Math.round((sec % 3600) / 60)} min`;
}

/** A run's Hermes session in the same transcript viewer as Chats (read-only: the session has ended). */
function renderRun(main, profile, sid, jobId) {
  if (runView && runView.profile === profile && runView.sid === sid && main.contains(runView.root)) return;
  runView?.destroy();
  const backHash = jobId ? `#/cron/job/${profile}/${encodeURIComponent(jobId)}` : '#/cron';
  runView = openTranscript(main, profile, sid, { backHash, onReplace: (v) => { runView = v; }, onChanged: () => load() });
}

async function act(j, action) {
  const text = {
    pause: ['Pause this job?', `“${j.name}” will not run until you resume it.`, 'Pause'],
    resume: ['Resume this job?', `“${j.name}” will run again on its schedule (${j.schedule_text}).`, 'Resume'],
    trigger: ['Run this job now?', `${j.agent} will run “${j.name}” right away${j.deliver ? ` and deliver the result to ${j.deliver}` : ''}.${j.enabled ? '' : ' Running a paused job through Hermes also resumes it.'}`, 'Run now'],
    delete: ['Delete this job?', `Hermes removes “${j.name}” and its saved run output. This can’t be undone from here.`, 'Delete job'],
  }[action];
  const ok = await confirmDialog({ title: text[0], body: text[1], confirmLabel: text[2], danger: action === 'delete' || action === 'trigger', requireText: action === 'delete' ? j.name : null, iconName: 'calendar' });
  if (!ok) return;
  try {
    await api(`/api/cron/${action}`, { body: { profile: j.profile, job: j.id, confirm: true } });
    toast(action === 'trigger' ? 'Started — the result arrives when the run finishes' : 'Done', 'ok');
    if (action === 'delete') go('#/cron');
    load(false, action !== 'delete');
  } catch (e) { toast(e.message, 'err'); }
}

function edit(main, j) {
  const scroll = head(main, `Edit · ${j.name}`, [el('span', { text: j.agent })]);
  const f = (label, value, opts = {}) => {
    const inp = opts.multi ? el('textarea', { class: 'editor', style: { minHeight: '260px' } }) : el('input', { class: 'input', autocomplete: 'off', spellcheck: 'false' });
    inp.value = value ?? '';
    scroll.append(el('div', { class: 'field', style: { marginBottom: '12px' } }, el('label', { text: label }), inp, opts.help ? el('div', { class: 'faint', style: { fontSize: '12px' }, text: opts.help }) : null));
    return inp;
  };
  const name = f('Name', j.name);
  const sched = f('Schedule', j.schedule_kind === 'cron' ? j.schedule_raw : '', { help: `Cron expression (minute hour day month weekday), e.g. “0 8 * * 1”, or “every 2h”. Leave blank to keep: ${j.schedule_text}.` });
  const tz = f('Timezone', j.timezone);
  const deliver = f('Deliver to', j.deliver || '', { help: 'the chat app’s name (e.g. telegram), local or origin' });
  const skills = f('Skills (comma separated)', (j.skills || []).join(', '));
  const prompt = f('Prompt', j.prompt, { multi: true });
  const cancel = el('button', { class: 'btn ghost', type: 'button' }, 'Cancel');
  const review = el('button', { class: 'btn primary', type: 'button' }, icon('eye'), 'Review changes');
  scroll.append(el('div', { class: 'row', style: { justifyContent: 'flex-end' } }, cancel, review));
  cancel.addEventListener('click', () => renderJob(main, j.profile, j.id));
  review.addEventListener('click', async () => {
    const updates = {};
    if (name.value.trim() && name.value.trim() !== j.name) updates.name = name.value.trim();
    if (sched.value.trim() && sched.value.trim() !== j.schedule_raw) updates.schedule = sched.value.trim();
    if (tz.value.trim() && tz.value.trim() !== j.timezone) updates.timezone = tz.value.trim();
    if (deliver.value.trim() !== (j.deliver || '')) updates.deliver = deliver.value.trim();
    const sk = skills.value.split(',').map(s => s.trim()).filter(Boolean);
    if (sk.join(',') !== (j.skills || []).join(',')) updates.skills = sk;
    if (prompt.value !== j.prompt) updates.prompt = prompt.value;
    if (!Object.keys(updates).length) { toast('No changes'); return; }
    const body = el('div', { class: 'stack' }, el('p', { style: { margin: 0 }, text: 'Hermes will save these changes to the job. It changes what the agent does when the job runs.' }));
    for (const [k, v] of Object.entries(updates)) {
      if (k === 'prompt') body.append(el('div', { class: 'k', text: 'Prompt' }), diffView(simpleDiff(j.prompt, v)));
      else body.append(el('div', { class: 'kv' }, el('div', { class: 'k', text: k }), el('div', { class: 'v', text: `${k === 'skills' ? (j.skills || []).join(', ') : (k === 'schedule' ? j.schedule_raw : j[k]) || '—'}  →  ${Array.isArray(v) ? v.join(', ') : v || '(clear)'}` })));
    }
    const ok = await confirmDialog({ title: 'Save job changes?', body, confirmLabel: 'Save', wide: true, iconName: 'edit' });
    if (!ok) return;
    try { await api('/api/cron/update', { body: { profile: j.profile, job: j.id, updates, confirm: true } }); toast('Saved', 'ok'); await load(); renderJob(main, j.profile, j.id); }
    catch (e) { toast(e.message, 'err'); }
  });
}

function simpleDiff(a, b) {
  const A = a.split('\n'), B = b.split('\n');
  const out = ['--- before', '+++ after'];
  let i = 0, k = 0;
  while (i < A.length || k < B.length) {
    if (A[i] === B[k]) { out.push(' ' + A[i]); i++; k++; continue; }
    const nb = B.indexOf(A[i], k), na = A.indexOf(B[k], i);
    if (nb !== -1 && (na === -1 || nb - k <= na - i)) { while (k < nb) out.push('+' + B[k++]); }
    else if (na !== -1) { while (i < na) out.push('-' + A[i++]); }
    else { if (i < A.length) out.push('-' + A[i++]); if (k < B.length) out.push('+' + B[k++]); }
  }
  return out.join('\n');
}

async function renderSystem(main) {
  const scroll = head(main, 'System schedules', [el('span', { text: 'Read-only: this user’s crontab, and systemd timers on Linux' })]);
  scroll.append(skeletonList(3));
  let s;
  try { s = await api('/api/cron/system'); } catch (e) { clear(scroll).append(emptyState('alert', 'Couldn’t read system schedules', e.message)); return; }
  clear(scroll);
  scroll.append(el('div', { class: 'section-title', text: 'User crontab (server time)' }));
  if (s.crontab_source) scroll.append(el('div', { class: 'faint mono', style: { fontSize: '11.5px', marginBottom: '8px' }, text: `source: ${s.crontab_source}` }));
  if (s.crontab_error) {
    const e = typeof s.crontab_error === 'string' ? { message: s.crontab_error } : s.crontab_error;
    scroll.append(el('div', { class: 'banner warn', style: { marginBottom: '10px' } }, icon('alert'),
      el('div', null, el('div', { style: { fontWeight: 600 }, text: e.kind === 'refused' ? 'The crontab can’t be read from inside the service' : 'Crontab unavailable' }),
        el('div', { text: e.message || '' }), e.hint ? el('div', { class: 'faint', style: { marginTop: '4px' }, text: e.hint }) : null,
        el('div', { class: 'faint', style: { marginTop: '4px' }, text: 'Hermes cron jobs are not affected; this only hides the system crontab context.' }))));
  } else if (!s.crontab.length) scroll.append(el('div', { class: 'faint', text: 'No crontab entries.' }));
  const ct = el('div', { class: 'stack' });
  for (const c of s.crontab) {
    if (c.env) { ct.append(el('div', { class: 'mono faint', text: c.env })); continue; }
    ct.append(el('div', { class: 'card' }, el('div', { style: { fontWeight: 600 }, text: c.text }), el('div', { class: 'mono faint', style: { marginTop: '4px' }, text: c.schedule }), el('pre', { class: 'out wrap', style: { marginTop: '8px' }, text: c.command })));
  }
  scroll.append(ct);
  if (state.status?.gateway?.manager === 'launchd') return;
  scroll.append(el('div', { class: 'section-title', text: 'systemd timers' }));
  if (s.timers_error) scroll.append(el('div', { class: 'faint', text: s.timers_error }));
  if (s.timers.length) {
    const t = el('table', { class: 'table' }, el('thead', null, el('tr', null, ['Timer', 'Runs', 'Next', 'Last'].map(h => el('th', { text: h })))));
    const tb = el('tbody');
    const us = (v) => (typeof v === 'number' && v > 0 ? fullStamp(v / 1e6) : '—');
    for (const x of s.timers.sort((a, b) => (a.next || 9e18) - (b.next || 9e18))) tb.append(el('tr', null, el('td', { class: 'mono', text: x.unit }), el('td', { class: 'mono faint', text: x.activates || '' }), el('td', { text: us(x.next) }), el('td', { text: us(x.last) })));
    t.append(tb); scroll.append(el('div', { style: { overflowX: 'auto' } }, t));
  } else if (s.timers_text) scroll.append(el('pre', { class: 'out', text: s.timers_text }));
}
