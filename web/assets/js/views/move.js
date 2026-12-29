// Settings, "Move conversations from one app to another" (server/move_run.py).
import { el, icon, clear, api, toast } from '../util.js';
import { confirmDialog } from '../ui.js';

const many = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

export function movePart(row, button, section) {
  const box = el('div', { id: 'move' });
  let seen = null, source = '', chosen = new Set(), plan = null, timer = 0;

  async function load() {
    clearTimeout(timer);
    try { seen = await api('/api/platform-move'); }
    catch { if (seen?.job?.state === 'running') timer = setTimeout(load, 2000); return; }
    draw();
    // goes on while the page is open; the run itself does not need the page
    if (seen.job?.state === 'running') timer = setTimeout(() => { if (box.isConnected) load(); }, 2000);
  }

  async function start(body, question) {
    if (!await confirmDialog(question)) return;
    try { seen = await api('/api/platform-move/start', { body: { ...body, confirm: true } }); plan = null; draw(); load(); }
    catch (e) { toast(e.message, 'err'); load(); }
  }

  const banner = (kind, ic, ...words) => el('div', { class: `banner ${kind}`, style: { margin: '0 0 10px' } }, icon(ic), el('div', { style: { flex: 1 } }, ...words));

  function jobLine(job) {
    if (!job) return null;
    const what = job.action === 'undo' ? 'Undo' : 'Move';
    if (job.state === 'running') return el('div', { class: 'banner', role: 'status', style: { margin: '0 0 10px' } }, el('span', { class: 'spinner' }), el('div', { text: `${job.step}… Agents do not answer until Hermes is back.` }));
    if (job.state === 'done') return banner('', 'bubble', `${what} done.`);
    if (job.state === 'interrupted') {
      return banner('warn', 'alert', 'The last run was ended before it finished. ',
        job.can_recover ? button('Put everything back', () => start({ action: 'recover' }, { title: 'Put everything back?', body: 'The copies made before the run are restored and Hermes is started.', confirmLabel: 'Put back' })) : 'Hermes is running; use Undo below if something is not right.');
    }
    return banner('warn', 'alert', `${what} did not happen. ${job.step} ${job.error || ''}`);
  }

  function planBlock() {
    const label = seen.agents.flatMap(a => a.apps).find(a => a.id === source)?.label || source;
    const ready = seen.supported && !plan.working && plan.agents.every(a => !a.blocker);
    const lines = plan.agents.map(a => el('div', { style: { margin: '0 0 8px' } }, el('b', { text: a.label }),
      a.blocker ? el('div', { class: 'set-msg err', style: { textAlign: 'left' }, text: `Cannot be moved: ${a.blocker}` })
        : el('div', { class: 'faint', text: `${many(a.conversations, 'conversation')} with ${many(a.messages, 'message')}. Scheduled jobs that will report here: ${a.jobs.join(', ') || 'none'}. ${label} is switched off for this agent.` }),
      a.mentions.length ? el('div', { class: 'set-msg err', style: { textAlign: 'left' }, text: `The instructions of these jobs still mention ${label}; have a look at them afterwards: ${a.mentions.join(', ')}` }) : null));
    const go = button('Move now', () => start({ action: 'move', source, agents: plan.agents.map(a => a.id) },
      { title: `Move from ${label} into this app?`, body: 'Hermes is stopped for a minute or two, so no agent answers during that time. If anything goes wrong, everything is put back. Undo brings the conversations back later.', confirmLabel: 'Move' }), 'primary');
    go.disabled = !ready;
    return el('div', { class: 'card', style: { padding: '12px', margin: '8px 0' } }, el('div', { style: { margin: '0 0 8px', fontWeight: 650 }, text: 'What would change (nothing has changed yet)' }),
      ...lines, plan.working ? el('div', { class: 'set-msg err', style: { textAlign: 'left' }, text: plan.working }) : null, go);
  }

  function draw() {
    const apps = [...new Map(seen.agents.flatMap(a => a.apps).map(a => [a.id, a.label]))];
    if (!apps.some(([id]) => id === source)) source = apps[0]?.[0] || '';
    const movable = seen.agents.filter(a => a.apps.some(x => x.id === source) && !a.moved);
    chosen = new Set([...chosen].filter(id => movable.some(a => a.id === id)));
    const busy = seen.job?.state === 'running';
    const parts = [section('Move conversations from one app to another'),
      el('p', { class: 'faint', text: 'Takes a chat app’s conversation, with its history and scheduled jobs, into this app. Undo takes it back. Moving straight from one other chat app to another cannot be done safely, so it is not offered.' }),
      jobLine(seen.job), seen.supported ? null : banner('warn', 'alert', seen.reason)];
    if (!busy && apps.length && movable.length) {
      const pick = el('select', { class: 'input', 'aria-label': 'Move from' }, apps.map(([v, l]) => el('option', { value: v, text: l })));
      pick.value = source;
      pick.addEventListener('change', () => { source = pick.value; plan = null; draw(); });
      const checks = movable.map(a => {
        const c = el('input', { type: 'checkbox', checked: chosen.has(a.id) ? true : null });
        c.addEventListener('change', () => { c.checked ? chosen.add(a.id) : chosen.delete(a.id); plan = null; draw(); });
        return el('label', { class: 'chip', style: { display: 'inline-flex', gap: '6px', alignItems: 'center' } }, c, a.label);
      });
      const look = button('Show what would change', async () => {
        try { plan = await api('/api/platform-move/plan', { body: { source, agents: [...chosen] } }); draw(); }
        catch (e) { toast(e.message, 'err'); }
      });
      look.disabled = !chosen.size;
      look.style.marginTop = '10px';
      parts.push(row('From', 'Into this app.', pick), row('Agents', null, el('div', { class: 'chips' }, checks)), look, plan ? planBlock() : null);
    } else if (!busy && !seen.agents.some(a => a.moved)) {
      parts.push(el('div', { class: 'faint', text: 'No agent has a conversation in another chat app.' }));
    }
    for (const a of seen.agents.filter(x => x.moved)) {
      const undo = button('Undo', () => start({ action: 'undo', source: a.moved.source, agents: [a.id] },
        { title: `Take ${a.label} back to ${a.moved.label}?`, body: `Hermes is stopped for a minute or two. Everything said since the move goes back with the conversation.`, confirmLabel: 'Undo the move' }));
      undo.disabled = busy || !seen.supported;
      parts.push(row(a.label, `Moved here from ${a.moved.label}.`, undo));
    }
    clear(box).append(...parts.filter(Boolean));
  }

  load();
  return box;
}
