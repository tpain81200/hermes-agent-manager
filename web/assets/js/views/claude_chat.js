// Claude Code session view: transcript (keyed, flicker-free) + interactive live session.
//
// The transcript file is the source of truth; while a managed `claude` process runs, its streamed
// messages arrive over the WebSocket with the same keys (<uuid>:<block>) the file uses, so a reload
// after every turn swaps nothing on screen. Everything Claude prints is untrusted text: it is only
// ever rendered through textContent / renderMarkdown (DOM-only).
import { el, icon, clear, reconcile, morphChildren, api, toast, timeShort, timeOfDay, fullStamp, bytes, num, compact, duration,
  copyButton, emptyState, storage, sameDay, dateLong, app } from '../util.js';
import { renderMarkdown } from '../md.js';
import { confirmDialog, promptDialog, diffView } from '../ui.js';
import { registerDropTarget } from '../dropzone.js';
import { state, go, on, live, setPref } from '../app.js';

export const MODES = { auto: 'Auto', default: 'Ask first', acceptEdits: 'Accept edits', plan: 'Plan only' };
const MODE_HELP = {
  auto: 'Auto: Claude runs commands and edits files itself, like your terminal session; actions its safety check flags as risky still ask you here.',
  default: 'Ask first: every file edit and command waits for your approval.',
  acceptEdits: 'Accept edits: file edits go through, commands still ask.',
  plan: 'Plan only: Claude reads and plans but changes nothing.',
};
const SA_CLS = { running: 'running', finished: '', completed: '', failed: 'red', stopped: 'amber', killed: 'amber' };
const openFolds = new Set(); // fold keys the user opened; survive re-renders

export class ClaudeChat {
  constructor(main, sid, agent, ctx) {
    this.sid = sid; this.agent = agent; this.main = main; this.ctx = ctx;
    this.showMeta = storage.get('claude.showMeta', false);
    this.mode = storage.get('claude.mode', 'auto');
    this.live = null; this.liveItems = new Map(); this.partial = null; this.optimistic = []; this.attachments = [];
    this.subsFile = []; this.unsubs = [];
    this.root = el('div', { class: 'chat cc-chat' });
    clear(main).append(this.root);
    this.head = el('div', { class: 'pane-head' });
    this.thread = el('div', { class: 'thread' });
    this.inner = el('div', { class: 'thread-inner' }, el('div', { class: 'skel skel-line', style: { width: '50%' } }), el('div', { class: 'skel skel-line', style: { width: '80%' } }));
    this.thread.append(this.inner);
    this.footer = el('div', { class: 'composer-wrap' });
    this.root.append(this.head, this.thread, this.footer);
    if (!agent) {
      this.unsubs.push(on('ws:cc', (m) => { if (m.sid === this.sid) this.onCc(m.ev); }));
      this.unsubs.push(on('ws:cc_state', (m) => { if (m.sid === this.sid) this.setLive(m.state); }));
      this.unsubs.push(on('cc:attached', (m) => { if (m.sid === this.sid) this.setLive(m.state); }));
      this.unsubs.push(on('ws:claude_running', () => { this.renderHead(); this.renderFooter(); }));
      this.unsubs.push(on('live', (m) => { m.connected ? this.refreshSubagents(true) : this.renderFooter(); }));
      live.ccAttach(sid).then(r => this.setLive(r.state)).catch(() => {});
    }
    this.poll = setInterval(() => this.tick(), 5000);
    this.load();
  }

  destroy() {
    this.gone = true;
    this.unDrop?.();
    this.unsubs.forEach(u => u()); this.unsubs = [];
    clearInterval(this.poll); clearTimeout(this.reloadT); clearTimeout(this.subT);
    if (!this.agent) live.ccDetach(this.sid);
    this.drawer?.remove();
    this.attachments.forEach(a => a.preview && URL.revokeObjectURL(a.preview));
  }

  // ------------------------------------------------------------------ data
  async load(before) {
    try {
      const d = this.agent
        ? await api(`/api/claude/subagent?id=${this.sid}&agent=${this.agent}`)
        : await api(`/api/claude/transcript?id=${this.sid}&limit=400${before !== undefined ? `&before=${before}` : ''}`);
      if (this.agent) {
        const parent = this.ctx.listSession(this.sid);
        Object.assign(d, { title: d.info?.description || this.agent, state: parent?.state || 'saved', project_label: parent?.project_label || '', size: d.info?.file_size || 0, running: d.info?.status === 'running', subagent_by_tool: {} });
      }
      if (before !== undefined && this.data) d.items = [...d.items, ...this.data.items];
      this.data = d;
      if (d.subagents) this.subsFile = d.subagents;
      // Between turns the file is complete: drop every streamed item (a message queued mid-turn is stored
      // under a different uuid than it streamed with). During a turn keep the ones the file lacks.
      if (!this.busy()) this.liveItems.clear();
      else { const fileKeys = new Set(d.items.map(i => i.key)); for (const k of [...this.liveItems.keys()]) if (fileKeys.has(k)) this.liveItems.delete(k); }
      if (d.live && !this.live) this.setLive(d.live, true);
    } catch (e) {
      if (!this.data) clear(this.inner).append(emptyState('alert', 'Couldn’t open this session', e.message));
      return;
    }
    this.renderHead();
    this.renderFooter();
    const prevH = this.thread.scrollHeight;
    this.renderThread(before === undefined && !this.rendered);
    if (before !== undefined) this.thread.scrollTop = this.thread.scrollHeight - prevH;
    if (this.drawer?.isConnected) this.drawSubagents();
  }

  reloadSoon(ms = 350) { clearTimeout(this.reloadT); this.reloadT = setTimeout(() => this.load(), ms); }

  tick() {
    if (!this.data) return;
    // A session open in another claude process: follow its file (read-only).
    if (!this.agent && this.runningElsewhere()) this.load();
    else if (this.agent && this.data.running) this.load();
    if (this.live?.managed) this.renderHead(); // idle countdown, usage
  }

  setLive(st, quiet) {
    if (!st) return;
    const was = this.live;
    this.live = st;
    // Safety net: once the session is idle and the message is no longer waiting, the transcript has it.
    if (this.optimistic.some(o => o.steered) && !this.busy()) {
      const waiting = new Set((st.queue || []).map(q => q.uuid));
      this.optimistic = this.optimistic.filter(o => !o.steered || !o.uuid || waiting.has(o.uuid));
    }
    if (st.partial && (!this.partial || this.partial.msg !== st.partial.msg)) {
      this.partial = { msg: st.partial.msg, done: st.partial.done, blocks: new Map(st.partial.blocks.map(b => [b.index, { type: b.type, name: b.name, text: b.text }])) };
    }
    if (!st.managed || st.state === 'exited') this.partial = null;
    if (was?.managed && !st.managed) {
      if (st.exit?.reason === 'idle') toast('Claude Code stopped after 10 idle minutes. Send a message to continue.');
      else if (st.exit?.detail) toast(`Claude Code exited: ${st.exit.detail}`, 'err');
      this.reloadSoon(200);
      this.ctx.reloadList();
    }
    if (quiet) return;
    this.renderHead(); this.renderFooter(); this.scheduleRender();
    if (this.drawer?.isConnected) this.drawSubagents();
  }

  onCc(ev) {
    switch (ev.k) {
      case 'stream':
        for (const op of ev.ops) {
          if (op.k === 'pstart') this.partial = { msg: op.msg, done: 0, blocks: new Map() };
          else if (!this.partial || this.partial.msg !== op.msg) continue;
          else if (op.k === 'pblock') this.partial.blocks.set(op.index, { type: op.type, name: op.name, text: '' });
          else if (op.k === 'delta') { const b = this.partial.blocks.get(op.index); if (b) b.text += op.text; }
        }
        break;
      case 'items':
        for (const it of ev.items) {
          this.liveItems.set(it.key, it);
          // A Send now bubble also goes when Claude takes a message with its text (it may carry another uuid).
          if (it.kind === 'user') this.optimistic = this.optimistic.filter(o => !it.key.startsWith(o.uuid + ':') && !(o.steered && sameText(o.text, it.text)));
        }
        if (ev.msg && this.partial && this.partial.msg === ev.msg && typeof ev.done === 'number') this.partial.done = ev.done;
        break;
      case 'result':
        this.partial = null;
        // A Send now that ended the turn ('stopped') runs next: its bubble stays until Claude takes it.
        this.optimistic = this.optimistic.filter(o => o.state === 'queued' || o.steered);
        if (ev.error && ev.subtype !== 'error_during_execution') toast(`Claude Code: ${ev.error}`, 'err');
        this.reloadSoon();
        this.ctx.reloadList();
        break;
      case 'approval': if (document.hidden) document.title = `⚠ Approval needed · ${app.name}`; break;
      case 'approval_done': if (ev.by === 'timeout') toast('An approval timed out after 10 minutes and was denied', 'err'); document.title = app.name; break;
      case 'note': if (ev.level !== 'info') toast(ev.text, ev.level === 'err' ? 'err' : ''); break;
      case 'taken_over': if (ev.prev === live.clientId) toast('Another tab took over this Claude Code session'); break;
    }
    this.scheduleRender();
  }

  // ------------------------------------------------------------------ derived state
  runningElsewhere() {
    const p = state.claudeRunning.find(x => x.session_id === this.sid && !x.managed);
    if (p) return p;
    if (!this.live?.managed && this.data?.running && !this.data?.pending_file) return { pid: null };
    return null;
  }
  mine() { return !!this.live?.managed && (this.live.owner === live.clientId || !this.live.owner); }
  lockedElsewhere() { return !!this.live?.managed && !!this.live.owner && this.live.owner !== live.clientId; }
  busy() { return !!(this.live?.managed && (this.live.busy || this.live.state === 'busy')); }
  canChat() {
    const d = this.data;
    return !this.agent && !!d && d.state === 'saved' && !!state.boot?.allow_writes && !this.runningElsewhere();
  }
  liveTasks() { return (this.live?.tasks || []).filter(t => t.subagent_type || /agent/.test(t.task_type || '')); }

  // ------------------------------------------------------------------ header
  renderHead() {
    const d = this.data;
    if (!d) return;
    if (this.agent) return this.renderAgentHead();
    const s = this.ctx.listSession(this.sid);
    const L = this.live || {};
    const subN = this.subCount();
    const headSig = JSON.stringify([d.title, d.state, d.running, d.remote_on, d.remote_used, d.helper, d.launcher_label, d.helper_source, d.project_label, d.size, d.total, s?.mtime, this.showMeta,
      L.managed, L.state, L.busy, L.mode, L.remote, L.owner === live.clientId, L.cost, L.context?.percentage, subN, !!this.runningElsewhere(),
      state.boot?.allow_writes, this.mode, L.status_line]);
    if (headSig === this._headSig) return;
    this._headSig = headSig;
    const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
    back.addEventListener('click', () => go('#/claude'));
    const actions = el('div', { class: 'actions' });
    // Sub-agents (same button + drawer as the Hermes chats)
    const subs = el('button', { class: 'btn ghost sm', type: 'button', title: 'Sub-agents of this session' }, icon('layers'), el('span', { class: 'hide-sm', text: 'Sub-agents' }));
    if (subN.total) subs.append(el('span', { class: `tag ${subN.running ? 'running' : ''}` }, subN.running ? el('span', { class: 'dot green pulse', style: { marginRight: '4px' } }) : null, subN.running ? `${subN.running} running` : String(subN.total)));
    subs.addEventListener('click', () => this.openSubagents());
    actions.append(subs);
    if (this.canChat() || L.managed) actions.append(this.remoteSwitch(), this.modeSelect());
    if (L.managed && this.mine()) {
      const stop = el('button', { class: 'icon-btn', type: 'button', title: 'Stop the Claude Code process (the conversation is kept)', 'aria-label': 'Stop Claude Code process' }, icon('stop'));
      stop.addEventListener('click', () => this.stopProcess());
      actions.append(stop);
    }
    const metaT = el('button', { class: `icon-btn cc-wide ${this.showMeta ? 'on' : ''}`, type: 'button', title: 'Show system / meta entries', 'aria-label': 'Show system entries' }, icon('eye'));
    metaT.addEventListener('click', () => { this.showMeta = !this.showMeta; storage.set('claude.showMeta', this.showMeta); this._headSig = null; this.renderHead(); this.renderThread(); });
    actions.append(el('span', { class: 'row cc-wider', style: { gap: '2px' } }, el('span', { class: 'tag mono', text: this.sid.slice(0, 8) }), copyButton(() => this.sid, 'icon-btn sm', 'Copy session id')), metaT);
    if (!d.pending_file) {
      // Rare admin actions as small icon buttons where the pane is wide; folded into one menu where it isn't.
      const admin = el('span', { class: 'row cc-wide cc-admin', style: { gap: '2px' } });
      for (const a of this.adminActions()) {
        const b = el('button', { class: `icon-btn ${a.on ? 'on' : ''}`, type: 'button', title: a.title || a.label, 'aria-label': a.aria || a.label, 'aria-pressed': a.pressed, disabled: a.disabled ? true : null }, icon(a.icon));
        b.addEventListener('click', a.run);
        admin.append(b);
      }
      const more = el('button', { class: 'icon-btn cc-narrow', type: 'button', title: 'More actions', 'aria-label': 'More actions' }, icon('sliders'));
      more.addEventListener('click', () => this.moreMenu(more));
      actions.append(admin, more);
    }
    const live_ = L.managed;
    const statusTxt = live_ ? (L.state === 'starting' ? 'starting…' : L.state === 'stopping' ? 'stopping…' : this.busy() ? (L.status_line === 'compacting' ? 'compacting…' : 'working…') : 'live · idle')
      : this.runningElsewhere() ? 'open in another process' : null;
    const usage = live_ && (L.context || L.cost) ? el('span', { class: 'hide-sm faint', title: 'Context used · cost of this web session so far' },
      `· ${L.context?.percentage !== undefined ? `${L.context.percentage}% context` : ''}${L.cost ? ` · $${Number(L.cost).toFixed(2)}` : ''}`) : null;
    const remoteLink = L.remote?.enabled && L.remote.session_url ? el('a', { class: 'tag accent', href: L.remote.session_url, target: '_blank', rel: 'noopener noreferrer', title: 'Open this session on claude.ai / the Claude app' }, icon('external'), 'remote') : null;
    clear(this.head).append(back, el('div', { class: 'titles' },
      el('h1', { text: d.title }),
      el('div', { class: 'subline' },
        statusTxt ? el('span', { class: `tag ${this.busy() ? 'running' : live_ ? 'accent' : 'amber'}` }, live_ ? el('span', { class: `dot ${this.busy() ? 'green pulse' : 'green'}`, style: { marginRight: '5px' } }) : null, statusTxt)
          : el('span', { class: `tag ${d.state === 'archived' ? '' : 'accent'}`, text: d.state }),
        remoteLink,
        !remoteLink && d.remote_on ? el('span', { class: 'tag accent', title: 'A live claude process has this session open with Remote Control on', text: 'Remote control: ON' }) : null,
        !remoteLink && !d.remote_on && d.remote_used ? el('span', { class: 'hide-sm faint', title: 'Remote Control was used in this session earlier; it is not on now', text: 'used remote control ·' }) : null,
        d.helper ? el('span', { class: 'tag helper-badge', title: `Helper agent launched by ${d.launcher_label}${d.helper_source === 'marked' ? ' (marked by you)' : ' (started by a program, not from your terminal)'}`, text: d.launcher === 'agent' ? 'helper' : d.launcher_label }) : null,
        d.helper ? el('span', { class: 'hide-sm faint', text: `Helper agent launched by ${d.launcher_label} ·` }) : null,
        el('span', { class: 'mono', text: d.project_label }),
        live_ ? el('span', { class: 'hide-sm faint', text: `· ${MODES[L.mode] || L.mode} mode` }) : null,
        usage,
        !live_ ? el('span', { class: 'hide-sm', text: `· ${bytes(d.size)} · ${num(d.total)} entries${s ? ' · last active ' + fullStamp(s.mtime) : ''}` }) : null)), actions);
  }

  renderAgentHead() {
    const d = this.data;
    const i = d.info || {};
    const parent = this.ctx.listSession(this.sid);
    const task = (i.goal || '').split('\n').find(l => l.trim()) || '';
    const back = el('button', { class: 'icon-btn back-btn', type: 'button', 'aria-label': 'Back' }, icon('back'));
    back.addEventListener('click', () => go(`#/claude/${this.sid}`));
    clear(this.head).append(back, el('div', { class: 'titles' }, el('h1', { text: `Sub-agent · ${d.title}` }),
      el('div', { class: 'subline' },
        el('span', { class: 'parent-label' }, 'Parent: ', el('a', { href: `#/claude/${this.sid}`, text: d.parent?.title || parent?.title || 'session' }), el('span', { class: 'mono faint', text: ` ${this.sid.slice(0, 8)}` })),
        el('span', { class: `tag ${SA_CLS[i.status] || ''}`, text: i.status || '?' }), el('span', { class: 'tag', text: i.type || 'agent' }),
        i.first_at ? el('span', { class: 'hide-sm faint', text: `started ${fullStamp(i.first_at)}` }) : null,
        task ? el('span', { class: 'hide-sm faint', text: `· ${task.slice(0, 90)}` }) : null)),
      el('div', { class: 'actions' }, el('a', { class: 'btn sm', href: `#/claude/${this.sid}` }, icon('back'), 'Parent session')));
  }

  remoteSwitch() {
    const R = this.live?.remote || {};
    const on_ = !!R.enabled;
    const pending = R.state === 'connecting' || R.state === 'disconnecting';
    const sw = el('button', { class: `switch ${on_ ? 'on' : ''}`, type: 'button', role: 'switch', 'aria-checked': on_ ? 'true' : 'false', 'aria-label': 'Remote Control',
      disabled: pending || this.lockedElsewhere() || !state.boot?.allow_writes ? true : null }, el('i'));
    sw.addEventListener('click', () => this.toggleRemote(!on_));
    const tip = on_ ? `Remote Control is on${R.session_url ? ': open the session on claude.ai/code or in the Claude app' : ''}. It ends when this session’s process stops (after ${Math.round((this.live?.idle_limit || 3600) / 60)} idle minutes, or when you stop it).`
      : 'Remote Control: continue this session from claude.ai/code or the Claude app on your phone. Starts the session here if needed; the session keeps running on this server.';
    return el('label', { class: 'row cc-remote', title: tip, style: { gap: '6px', fontSize: '12px' } }, pending ? el('span', { class: 'spinner' }) : icon('external'), el('span', { class: 'hide-sm', text: 'Remote' }), sw);
  }

  modeSelect() {
    const cur = this.live?.managed ? this.live.mode : this.mode;
    const sel = el('select', { class: 'input sm cc-mode', 'aria-label': 'Permission mode', title: MODE_HELP[cur] || '', disabled: this.lockedElsewhere() ? true : null });
    for (const [k, v] of Object.entries(MODES)) sel.append(el('option', { value: k, selected: k === cur ? true : null }, v));
    sel.addEventListener('change', async () => {
      const m = sel.value;
      const ok = await confirmDialog({ title: `Switch to “${MODES[m]}” mode?`, body: MODE_HELP[m] + (this.live?.managed ? ' Applies from the next action.' : ' Used when this session starts here.'), confirmLabel: 'Switch', iconName: 'sliders' });
      if (!ok) { sel.value = cur; return; }
      this.mode = m; storage.set('claude.mode', m);
      if (this.live?.managed) {
        try { await live.cc('cc.mode', { sid: this.sid, mode_value: m }); toast(`${MODES[m]} mode`, 'ok'); }
        catch (e) { toast(e.message, 'err'); sel.value = cur; }
      } else { this._headSig = null; this.renderHead(); }
    });
    return sel;
  }

  /** Mark as helper/mine, Rename, Archive/Restore, Delete: icon buttons when wide, menu items when narrow. */
  adminActions() {
    const d = this.data;
    const runningAny = d.running || this.live?.managed;
    const busyTip = runningAny ? ' (stop the session first)' : '';
    const acts = [d.helper
      ? { icon: 'cpu', on: true, pressed: 'true', label: 'Mark as mine', aria: 'Mark as mine', title: `Helper agent (launched by ${d.launcher_label}): click to mark as mine`, run: () => this.toggleHelper() }
      : { icon: 'cpu', pressed: 'false', label: 'Mark as helper', title: 'Mark as helper', run: () => this.toggleHelper() }];
    if (state.boot?.allow_writes) {
      acts.push({ icon: 'edit', label: 'Rename', title: 'Rename' + busyTip, disabled: runningAny, run: () => this.rename() });
      acts.push(d.state === 'saved'
        ? { icon: 'archive', label: 'Archive', title: 'Archive' + busyTip, disabled: runningAny, run: () => this.move('archive') }
        : { icon: 'restore', label: 'Restore', title: 'Restore' + busyTip, disabled: runningAny, run: () => this.move('restore') });
      acts.push({ icon: 'trash', label: 'Delete permanently', title: 'Delete permanently' + busyTip, disabled: runningAny, run: () => this.remove() });
    }
    return acts;
  }

  moreMenu(anchor) {
    const pop = el('div', { class: 'menu-pop', role: 'menu' });
    for (const a of this.adminActions()) {
      const b = el('button', { class: `menu-item ${a.on ? 'on' : ''}`, type: 'button', role: 'menuitem', disabled: a.disabled ? true : null, title: a.title || '' }, icon(a.icon), a.label);
      b.addEventListener('click', () => { close(); a.run(); });
      pop.append(b);
    }
    const r = anchor.getBoundingClientRect();
    Object.assign(pop.style, { top: `${r.bottom + 4}px`, right: `${Math.max(8, window.innerWidth - r.right)}px` });
    const close = () => { pop.remove(); document.removeEventListener('pointerdown', outside, true); };
    const outside = (e) => { if (!pop.contains(e.target)) close(); };
    document.body.append(pop);
    setTimeout(() => document.addEventListener('pointerdown', outside, true), 0);
    pop.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
    pop.querySelector('button:not([disabled])')?.focus();
  }

  // ------------------------------------------------------------------ thread
  scheduleRender() {
    if (this._raf) return;
    this._raf = requestAnimationFrame(() => { this._raf = null; this.renderThread(); });
  }

  allItems() {
    const file = this.data?.items || [];
    if (!this.liveItems.size) return file;
    const keys = new Set(file.map(i => i.key));
    return file.concat([...this.liveItems.values()].filter(i => !keys.has(i.key)));
  }

  renderThread(initial) {
    const d = this.data;
    if (!d) return;
    const atBottom = initial || this.thread.scrollHeight - this.thread.scrollTop - this.thread.clientHeight < 120;
    const out = [];
    if (this.agent && d.info) out.push({ key: 'sa-info', sig: JSON.stringify([d.info.status, d.info.summary, d.info.messages]), render: () => claudeSubCard(this.sid, d.info, { inline: true }) });
    if (d.start > 0) out.push({ key: 'more', sig: String(d.start), render: () => { const b = el('button', { class: 'btn sm load-earlier', type: 'button' }, icon('chevDown'), `Load earlier (${d.start} more)`); b.addEventListener('click', () => { b.disabled = true; this.load(d.start); }); return b; } });
    const items = this.allItems();
    const results = new Map(items.filter(i => i.kind === 'tool_result').map(i => [i.tool_use_id, i]));
    let prevTs = null; let group = null;
    const close = () => { if (group) { out.push(this.groupBlock(group, results)); group = null; } };
    for (const it of items) {
      if (it.kind === 'tool_result') continue;
      if (it.sidechain && !this.showMeta) continue;
      if ((it.kind === 'meta' || it.kind === 'system') && !this.showMeta) continue;
      if (it.ts && (!prevTs || !sameDay(prevTs, it.ts))) { close(); const day = dateLong(it.ts); out.push({ key: `day:${day}`, sig: '', render: () => el('div', { class: 'day-sep', text: day }) }); }
      if (it.ts) prevTs = it.ts;
      if (it.kind === 'user') { close(); out.push({ key: `u:${it.key}`, sig: `${it.text.length}:${it.images || 0}`, render: () => userNode(it) }); continue; }
      if (it.kind === 'meta' || it.kind === 'system' || it.kind === 'agent_report') { close(); out.push({ key: `m:${it.key}`, sig: '', render: () => metaNode(it) }); continue; }
      (group ||= []).push(it);
    }
    close();
    for (const o of this.optimistic) out.push({ key: `opt:${o.id}`, sig: o.state, render: () => userNode({ text: o.text, images: o.images, ts: o.at }, o.state) });
    if (this.streaming()) out.push({ key: 'stream', sig: 's', render: () => { const n = buildStream(); this.patchStream(n); return n; }, update: (n) => this.patchStream(n) });
    if (!out.length || (!items.length && !this.optimistic.length && !this.streaming())) {
      out.push({ key: 'empty', sig: String(this.canChat()), render: () => this.canChat()
        ? emptyState('code', d.pending_file ? 'New Claude Code session' : 'Empty transcript', `Working in ${d.project_label}. Type below to start; Claude runs here on your server in ${MODES[this.live?.mode || this.mode]} mode.`)
        : emptyState('code', 'Empty transcript', 'This session has no messages yet.') });
    }
    reconcile(this.inner, out);
    this.rendered = true;
    if (atBottom) this.thread.scrollTop = this.thread.scrollHeight;
  }

  streaming() {
    if (!this.live?.managed) return false;
    return this.busy() || (this.partial && [...this.partial.blocks.keys()].some(i => i >= this.partial.done));
  }

  patchStream(node) {
    const p = node.__parts;
    const blocks = this.partial ? [...this.partial.blocks.entries()].filter(([i]) => i >= this.partial.done).sort((a, b) => a[0] - b[0]) : [];
    const thinking = blocks.filter(([, b]) => b.type === 'thinking' || b.type === 'redacted_thinking').map(([, b]) => b.text).join('');
    const text = blocks.filter(([, b]) => b.type === 'text').map(([, b]) => b.text).join('');
    const tool = blocks.find(([, b]) => b.type === 'tool_use');
    const showThinking = !!thinking && !text;
    p.thinking.style.display = showThinking ? '' : 'none';
    if (showThinking) p.thinking.firstChild.textContent = thinking.slice(-600);
    if (text !== p.text) { p.text = text; p.content.replaceChildren(...(text ? renderMarkdown(text).childNodes : [])); }
    p.content.style.display = text ? '' : 'none';
    p.content.classList.toggle('caret', !!text);
    const toolName = tool ? tool[1].name || 'tool' : '';
    if (p.tool.dataset.v !== toolName) {
      p.tool.dataset.v = toolName;
      p.tool.replaceChildren(...(toolName ? [el('span', { class: 'spinner' }), el('span', { text: `Preparing ${toolName}…` })] : []));
    }
    p.tool.style.display = toolName ? '' : 'none';
    const waiting = (this.live?.approvals || []).length > 0;
    p.typing.style.display = !text && !toolName && !waiting ? '' : 'none';
    const st = waiting ? 'waiting for your approval' : this.live?.status_line && this.live.status_line !== 'requesting' ? this.live.status_line : '';
    if (p.status.dataset.v !== st) { p.status.dataset.v = st; p.status.replaceChildren(...(st ? [el('span', { class: 'tag amber', text: st })] : [])); }
  }

  groupBlock(items, results) {
    const toolSig = (c) => { const r = results.get(c.id); return `${c.key}${r ? (r.is_error ? 'E' : 'R') + r.text.length : '-'}${this.agentForTool(c.id) ? 'S' : ''}`; };
    const sig = items.map(i => (i.kind === 'tool_use' ? toolSig(i) : `${i.key}:${i.text.length}`)).join(',');
    const fill = (body) => {
      const subs = []; let run = [];
      const flush = () => {
        if (!run.length) return;
        const calls = run; run = [];
        if (calls.length === 1) subs.push({ key: `t:${calls[0].key}`, sig: toolSig(calls[0]), render: () => this.toolBlock(calls[0], results.get(calls[0].id)) });
        else {
          const names = [...new Set(calls.map(c => c.name))];
          const k = `tg:${calls[0].key}`;
          subs.push({ key: k, sig: calls.map(toolSig).join(','), render: () => fold(k, 'toolgroup', [icon('tool'), el('span', { text: `Used ${calls.length} tools` }), el('span', { class: 'faint', text: `· ${names.slice(0, 4).join(', ')}` }),
            calls.some(c => !results.has(c.id)) && this.live?.managed ? el('span', { class: 'spinner' }) : null],
          () => el('div', { class: 'tools' }, calls.map(c => this.toolBlock(c, results.get(c.id))))) });
        }
      };
      for (const it of items) {
        if (it.kind === 'tool_use') {
          if (it.name === 'TodoWrite') { flush(); subs.push({ key: `todo:${it.key}`, sig: String(it.text.length), render: () => todoNode(it) }); continue; }
          run.push(it); continue;
        }
        flush();
        if (it.kind === 'thinking') subs.push({ key: `th:${it.key}`, sig: '', render: () => fold(`th:${it.key}`, 'thinking', [icon('brain'), el('span', { text: 'Thinking' })], () => el('div', { class: 'tbody', text: it.text })) });
        else if (it.kind === 'assistant') subs.push({ key: `tx:${it.key}`, sig: String(it.text.length), render: () => textNode(it) });
      }
      flush();
      reconcile(body, subs);
    };
    return {
      key: `a:${items[0].key}`, sig,
      render: () => { const body = el('div', { class: 'body' }); const node = el('div', { class: 'msg assistant' }, el('div', { class: 'gutter' }, el('div', { class: 'avatar sm df' }, 'C')), body); node.__body = body; fill(body); return node; },
      update: (node) => fill(node.__body),
    };
  }

  agentForTool(toolUseId) {
    return this.data?.subagent_by_tool?.[toolUseId] || null;
  }

  toolBlock(call, result) {
    let args = {};
    try { args = JSON.parse(call.text); } catch { args = {}; }
    const isAgent = call.name === 'Task' || call.name === 'Agent';
    let label = isAgent ? (args.description || args.subagent_type || '') : (args.command || args.file_path || args.path || args.pattern || args.url || args.description || args.prompt || '');
    label = String(label).split('\n')[0].slice(0, 160);
    let link = null;
    if (isAgent) {
      link = el('button', { class: 'tag accent', type: 'button', title: 'Show this sub-agent in the Sub-agents panel' }, icon('layers'), 'sub-agent');
      link.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); this.openSubagents({ tool_use_id: call.id }); });
    }
    const pending = !result && this.live?.managed && this.busy();
    return fold(`tool:${call.key}`, `tool ${result?.is_error ? 'err' : ''}`, [icon(isAgent ? 'layers' : 'tool'), el('span', { class: 'tname', text: call.name }), el('span', { class: 'targ', text: label }), pending ? el('span', { class: 'spinner' }) : null, link],
      () => el('div', { class: 'tbody' }, toolInput(call, args),
        result ? el('div', { class: 'label', text: result.is_error ? 'Error' : 'Output' }) : el('div', { class: 'faint', text: pending ? 'Running…' : 'No result recorded' }),
        result ? out(result.text, result.truncated) : null));
  }

  // ------------------------------------------------------------------ footer: approvals, queue, banners, composer
  renderFooter() {
    if (!this.data) return;
    if (this.agent) { this.footer.style.display = 'none'; return; }
    if (!this.fp) {
      this.fp = { approvals: el('div'), strip: el('div'), queue: el('div'), banner: el('div'), composer: this.buildComposer() };
      this.footer.append(this.fp.approvals, this.fp.strip, this.fp.queue, this.fp.banner, this.fp.composer);
    }
    const f = this.fp;
    const L = this.live || {};
    const mine = this.mine();
    // approvals
    const aps = L.managed ? L.approvals || [] : [];
    const apSig = JSON.stringify([aps.map(a => a.id), mine]);
    if (apSig !== this._apSig) { this._apSig = apSig; reconcile(f.approvals, aps.map(a => ({ key: a.id, sig: String(mine), render: () => this.approvalCard(a, mine) }))); }
    // running sub-agents strip
    const running = this.liveTasks().filter(t => t.status === 'running').length;
    const stripSig = String(running);
    if (stripSig !== this._stripSig) {
      this._stripSig = stripSig;
      clear(f.strip);
      if (running) {
        const view = el('button', { class: 'btn ghost sm', type: 'button' }, 'View');
        view.addEventListener('click', () => this.openSubagents());
        f.strip.append(el('div', { class: 'agent-strip' }, el('span', { class: 'spinner' }), `${running} sub-agent${running > 1 ? 's' : ''} working`, el('span', { class: 'spacer' }), view));
      }
    }
    // queue
    // A message pushed with Send now shows in the thread (tagged), so not here a second time.
    const pushed = new Set(this.optimistic.filter(o => o.steered && o.uuid).map(o => o.uuid));
    const q = (L.managed ? L.queue || [] : []).filter(item => !pushed.has(item.uuid));
    const qSig = JSON.stringify([q, mine]);
    if (qSig !== this._qSig) {
      this._qSig = qSig;
      clear(f.queue);
      if (q.length) {
        const box = el('div', { class: 'queue' });
        for (const item of q) {
          const cancel = el('button', { class: 'icon-btn sm', title: 'Take back this message', 'aria-label': 'Remove from queue', type: 'button', disabled: mine ? null : true }, icon('x'));
          cancel.addEventListener('click', async () => {
            cancel.disabled = true;
            try { const r = await live.cc('cc.cancel', { sid: this.sid, uuid: item.uuid }); toast(r.cancelled ? 'Removed from queue' : 'Too late: Claude already picked it up'); }
            catch (e) { toast(e.message, 'err'); cancel.disabled = false; }
          });
          const now = el('button', { class: 'now-btn', type: 'button', title: 'Send now: Claude takes this into its current work right away instead of waiting for its next step', 'aria-label': 'Send now', disabled: mine ? null : true }, icon('zap'), 'Send now');
          now.addEventListener('click', async () => {
            now.disabled = true; cancel.disabled = true;
            try {
              const r = await live.cc('cc.send_now', { sid: this.sid, uuid: item.uuid }, 60000);
              this.sendNowToast(r);
              // Into the thread now (tagged), out of the queue strip; replaced when Claude takes it.
              if (!this.liveItems.has(`${item.uuid}:0`) && !this.optimistic.some(o => o.uuid === item.uuid)) {
                this.optimistic.push({ id: Math.random().toString(36).slice(2), uuid: item.uuid, text: item.text || '', images: item.images || 0,
                  at: new Date().toISOString(), state: 'steered', steered: true });
              }
              this._qSig = null; this.renderFooter(); this.scheduleRender();
            }
            catch (e) { toast(e.message, e.data?.code === 'gone' ? undefined : 'err'); now.disabled = false; cancel.disabled = false; }
          });
          box.append(el('div', { class: 'queue-item' }, icon('clock'), el('span', { class: 'qt', text: item.text || '(image)' }), el('span', { class: 'qwhy', text: 'queued' }), el('span', { class: 'spacer-q' }), now, cancel));
        }
        f.queue.append(box);
      }
    }
    // banner + composer visibility
    const elsewhere = this.runningElsewhere();
    let banner = null;
    if (this.data.state === 'archived') banner = ['info', 'archive', 'Archived sessions are read-only. Restore it to continue the conversation here.', null];
    else if (!state.boot?.allow_writes) banner = ['info', 'eye', 'This deployment is read-only.', null];
    else if (elsewhere) banner = ['warn', 'terminal', `This session is open in another Claude Code process${elsewhere.pid ? ` (pid ${elsewhere.pid}${elsewhere.uptime ? `, running ${duration(elsewhere.uptime)}` : ''}${elsewhere.entrypoint ? `, ${elsewhere.entrypoint}` : ''})` : ''}. Close it there to chat here; until then this view follows it read-only.`, null];
    else if (this.lockedElsewhere()) banner = ['warn', 'keyboard', 'This session is being driven from another tab or device.', 'take'];
    else if (L.exit && !L.managed && L.exit.detail && L.exit.reason !== 'idle') banner = ['err', 'alert', `Claude Code stopped: ${L.exit.detail}`, null];
    const bSig = JSON.stringify(banner);
    if (bSig !== this._bSig) {
      this._bSig = bSig;
      clear(f.banner);
      if (banner) {
        const [cls, ic, text, action] = banner;
        const b = el('div', { class: `banner ${cls}`, style: { maxWidth: '820px', margin: '0 auto 8px' } }, icon(ic), el('div', { style: { flex: 1 }, text }));
        if (action === 'take') {
          const t = el('button', { class: 'btn sm', type: 'button' }, 'Take over here');
          t.addEventListener('click', () => this.takeOver());
          b.append(t);
        }
        f.banner.append(b);
      }
    }
    const show = this.canChat() && !this.lockedElsewhere();
    f.composer.style.display = show ? '' : 'none';
    const ph = !L.managed ? 'Message Claude Code… (starts the session on this server)' : this.busy() ? 'Claude is working. Type to queue a message…' : 'Message Claude Code…';
    if (this.textarea.placeholder !== ph) this.textarea.placeholder = ph;
    const hint = !live.connected ? 'Reconnecting to the server…' : L.managed ? `${MODES[L.mode] || L.mode} mode · runs in ${this.data.project_label}` : `Resumes this session in ${this.data.project_label} · ${MODES[this.mode]} mode`;
    if (this.hintEl.dataset.v !== hint) { this.hintEl.dataset.v = hint; clear(this.hintEl).append(icon(L.managed ? 'terminal' : 'info'), el('span', { text: hint })); }
    const chipSig = this.attachments.map(a => `${a.name}:${a.pending ? 1 : 0}`).join('|');
    if (chipSig !== this._chipSig) {
      this._chipSig = chipSig;
      clear(this.chipsEl);
      for (const a of this.attachments) {
        const x = el('button', { class: 'icon-btn sm', type: 'button', 'aria-label': 'Remove attachment' }, icon('x'));
        x.addEventListener('click', () => { this.attachments = this.attachments.filter(y => y !== a); this.renderFooter(); });
        this.chipsEl.append(el('span', { class: 'attach-chip' }, a.pending ? el('span', { class: 'spinner' }) : icon('image'), a.name, x));
      }
    }
    this.chipsEl.style.display = this.attachments.length ? '' : 'none';
    this.updateSendBtn();
  }

  approvalCard(a, mine) {
    const card = el('div', { class: 'prompt-card cc-approval' });
    let args = {};
    try { args = JSON.parse(a.input); } catch { args = {}; }
    card.append(el('div', { class: 'ptitle' }, icon('alert'), `Claude wants to use ${a.tool}`, el('span', { class: 'spacer' }),
      el('span', { class: 'faint', style: { fontSize: '11.5px', fontWeight: 400 }, title: 'Unanswered approvals are denied automatically', text: `auto-deny ${timeOfDay(a.expires * 1000)}` })));
    if (a.description) card.append(el('div', { text: a.description }));
    if (a.input_truncated) card.append(el('div', { class: 'banner err' }, icon('alert'), el('div', { text: `This request is too large to show in full (${num(a.input_size)} characters; the first ${num(a.input.length)} are shown below as raw text). Approving runs ALL of it. Deny unless you are sure.` })));
    card.append(toolInput({ name: a.tool_name, text: a.input }, args, true));
    if (a.blocked_path) card.append(el('div', { class: 'faint', style: { fontSize: '12px' } }, 'Path: ', el('span', { class: 'mono', text: a.blocked_path })));
    if (a.reason) card.append(el('details', { class: 'fold' }, el('summary', null, icon('chev', 'chev'), 'Why Claude asks'), el('div', { class: 'tbody', style: { whiteSpace: 'pre-wrap', fontSize: '12.5px', margin: '4px 0 0 18px' }, text: a.reason })));
    const actions = el('div', { class: 'pactions' });
    if (!mine) actions.append(el('span', { class: 'faint', text: 'Waiting for the tab that drives this session.' }));
    else {
      const note = el('input', { class: 'input', placeholder: 'Optional note to Claude when denying', style: { flex: '1', minWidth: '160px' } });
      const allow = el('button', { class: 'btn sm primary', type: 'button' }, icon('check'), 'Approve');
      const deny = el('button', { class: 'btn sm danger', type: 'button' }, icon('x'), 'Deny');
      const respond = async (decision) => {
        allow.disabled = deny.disabled = true;
        try { await live.cc('cc.respond', { sid: this.sid, request_id: a.id, decision, message: decision === 'deny' ? note.value.trim() : '' }); document.title = app.name; }
        catch (e) { toast(e.message, 'err'); allow.disabled = deny.disabled = false; }
      };
      allow.addEventListener('click', () => respond('allow'));
      deny.addEventListener('click', () => respond('deny'));
      note.addEventListener('keydown', (e) => { if (e.key === 'Enter') respond('deny'); });
      actions.append(allow, deny, note);
    }
    card.append(actions);
    return card;
  }

  buildComposer() {
    const ta = el('textarea', { rows: 1, 'aria-label': 'Message Claude Code', enterkeyhint: 'send' });
    this.textarea = ta;
    const resize = () => { ta.style.height = 'auto'; ta.style.height = Math.min(ta.scrollHeight, window.innerHeight * 0.4) + 'px'; };
    ta.addEventListener('input', () => { resize(); this.updateSendBtn(); storage.set(`draft.claude.${this.sid}`, ta.value); });
    ta.addEventListener('keydown', (e) => {
      const phone = matchMedia('(max-width: 820px)').matches;
      if (e.key === 'Enter' && e.shiftKey && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); this.send({ now: true }); return; }
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && (!phone || e.ctrlKey || e.metaKey)) { e.preventDefault(); this.send(); }
      if (e.key === 'Escape' && this.busy()) { e.preventDefault(); this.interrupt(); }
    });
    ta.addEventListener('paste', (e) => {
      const files = [...(e.clipboardData?.files || [])].filter(f => f.type.startsWith('image/'));
      if (files.length) { e.preventDefault(); files.forEach(f => this.attach(f)); }
    });
    ta.value = storage.get(`draft.claude.${this.sid}`, '');
    setTimeout(resize, 0);
    const file = el('input', { type: 'file', accept: 'image/png,image/jpeg,image/gif,image/webp', multiple: true, style: { display: 'none' } });
    file.addEventListener('change', () => { [...file.files].forEach(f => this.attach(f)); file.value = ''; });
    const clip = el('button', { class: 'icon-btn', type: 'button', title: 'Attach image', 'aria-label': 'Attach image' }, icon('clip'));
    clip.addEventListener('click', () => file.click());
    this.sendBtn = el('button', { class: 'send-btn', type: 'button' });
    this.sendBtn.addEventListener('click', () => (this.sendBtn.classList.contains('stop') ? this.interrupt() : this.send()));
    this.nowBtn = el('button', { class: 'now-btn', type: 'button', hidden: true, title: 'Send now (Ctrl+Shift+Enter): Claude takes this into its current work right away instead of queueing it', 'aria-label': 'Send now' }, icon('zap'), 'Send now');
    this.nowBtn.addEventListener('click', () => this.send({ now: true }));
    this.hintEl = el('div', { class: 'hint' });
    this.chipsEl = el('div', { class: 'attach-chips' });
    const comp = el('div', { class: 'composer' }, this.chipsEl, ta, el('div', { class: 'bar' }, clip, file, this.hintEl, this.nowBtn, this.sendBtn));
    this.unDrop?.(); this.unDrop = registerDropTarget({ comp, attach: (f) => this.attach(f) });
    return comp;
  }

  updateSendBtn() {
    if (!this.sendBtn) return;
    const has = !!this.textarea?.value.trim() || this.attachments.some(a => a.handle);
    const stop = this.busy() && !has && this.mine();
    this.sendBtn.classList.toggle('stop', stop);
    if (this.sendBtn.dataset.icon !== (stop ? 'stop' : 'send')) { this.sendBtn.dataset.icon = stop ? 'stop' : 'send'; clear(this.sendBtn).append(icon(stop ? 'stop' : 'send')); }
    this.sendBtn.title = stop ? 'Stop this turn (Esc)' : this.busy() ? 'Queue message (Enter)' : 'Send (Enter)';
    this.sendBtn.setAttribute('aria-label', this.sendBtn.title);
    this.sendBtn.disabled = !live.connected || this.sending || (!stop && !has) || this.attachments.some(a => a.pending);
    if (this.nowBtn) { this.nowBtn.hidden = !(this.busy() && has && this.mine()); this.nowBtn.disabled = this.sendBtn.disabled; }
  }

  sendNowToast(r) {
    const v = r?.send_now;
    if (v === 'stopped' || v === 'delivering') toast('Sent now: Claude is taking it into its current work', 'ok');
    else if (v === 'nothing_waiting') toast('Claude had already picked it up');
    else if (v === 'idle') toast('Claude was idle, so it was sent normally');
    else toast('Sent now');
  }

  async attach(f) {
    if (f.size > 5 * 1024 * 1024) { toast('Images up to 5 MB', 'err'); return; }
    const a = { name: f.name || 'image', pending: true, preview: URL.createObjectURL(f) };
    this.attachments.push(a); this.renderFooter();
    try {
      const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(',')[1]); r.onerror = rej; r.readAsDataURL(f); });
      const outp = await api('/api/claude/live/stage', { body: { filename: a.name, data_b64: b64 } });
      a.handle = outp.handle; a.pending = false;
    } catch (e) {
      toast(`Couldn’t attach ${a.name}: ${e.message}`, 'err');
      this.attachments = this.attachments.filter(x => x !== a);
    }
    this.renderFooter();
  }

  async send({ now = false } = {}) {
    const text = this.textarea.value.trim();
    const atts = this.attachments.filter(a => a.handle);
    if ((!text && !atts.length) || this.sending) return;
    const queued = this.busy();
    now = now && queued;
    // Send now while Claude works: show the message in the thread at once (tagged), not only in the queue strip
    // until Claude takes it (which, when the CLI ends the turn for it, is only after the reply finished).
    const opt = { id: Math.random().toString(36).slice(2), text, images: atts.length, at: new Date().toISOString(),
      state: now ? 'steered' : queued ? 'queued' : (this.live?.managed ? 'sending' : 'starting'), steered: now };
    if (!queued || now) this.optimistic.push(opt);
    this.sending = true;
    this.textarea.value = ''; this.textarea.style.height = 'auto'; storage.set(`draft.claude.${this.sid}`, '');
    this.attachments = [];
    this.renderFooter(); this.renderThread(); this.thread.scrollTop = this.thread.scrollHeight;
    try {
      const r = await live.cc(now ? 'cc.send_now' : 'cc.send', { sid: this.sid, text, images: atts.map(a => a.handle), mode: this.mode }, 120000);
      if (now) this.sendNowToast(r);
      opt.uuid = r.uuid; opt.state = opt.steered && r.send_now !== 'idle' ? 'steered' : r.queued ? 'queued' : 'sent';
      if (r.send_now === 'idle') opt.steered = false;
      if (r.queued && !opt.steered) this.optimistic = this.optimistic.filter(o => o !== opt);
      if (this.liveItems.has(`${r.uuid}:0`)) this.optimistic = this.optimistic.filter(o => o !== opt);
    } catch (e) {
      this.optimistic = this.optimistic.filter(o => o !== opt);
      if (!this.textarea.value) { this.textarea.value = text; }
      await this.explainError(e);
    }
    this.sending = false;
    this.renderFooter(); this.scheduleRender();
  }

  async explainError(e) {
    const data = e.data || {};
    if (data.code === 'capacity' && data.live?.length) {
      const body = el('div', { class: 'stack' }, el('p', { style: { margin: 0 }, text: data.error }));
      for (const s of data.live) {
        const b = el('button', { class: 'btn sm danger', type: 'button' }, icon('stop'), 'Stop');
        b.addEventListener('click', async () => {
          b.disabled = true;
          try { await live.cc('cc.stop', { sid: s.sid }); toast('Stopped', 'ok'); b.replaceWith(el('span', { class: 'tag', text: 'stopped' })); }
          catch (err) { toast(err.message, 'err'); b.disabled = false; }
        });
        body.append(el('div', { class: 'row', style: { gap: '8px' } }, el('span', { class: `dot ${s.busy ? 'green pulse' : 'green'}` }), el('a', { href: `#/claude/${s.sid}`, text: this.ctx.listSession(s.sid)?.title || s.title || s.sid.slice(0, 8) }), el('span', { class: 'faint mono', text: (state.boot?.home ? s.cwd.replace(state.boot.home, '~') : s.cwd) }), b));
      }
      await confirmDialog({ title: 'Too many live sessions', body, confirmLabel: 'OK' });
      return;
    }
    if (data.code === 'locked') { toast(data.error, 'err'); this.renderFooter(); return; }
    toast(`Not sent: ${e.message}`, 'err');
  }

  async interrupt() {
    try { await live.cc('cc.interrupt', { sid: this.sid }); toast('Stopping…'); }
    catch (e) { toast(e.message, 'err'); }
  }

  async takeOver() {
    const ok = await confirmDialog({ title: 'Drive this session from here?', body: 'The other tab or device becomes read-only for this session. Only one place can send messages and answer approvals at a time.', confirmLabel: 'Take over', iconName: 'keyboard' });
    if (!ok) return;
    try { const r = await live.cc('cc.claim', { sid: this.sid }); this.setLive(r.state); toast('You are driving this session now', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  }

  async stopProcess() {
    const ok = await confirmDialog({ title: 'Stop Claude Code for this session?', body: 'The process on the server stops (and Remote Control with it). The conversation is saved; send a message any time to continue it.', confirmLabel: 'Stop process', danger: true, iconName: 'stop' });
    if (!ok) return;
    try { await live.cc('cc.stop', { sid: this.sid }); toast('Stopped', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  }

  async toggleRemote(enable) {
    if (enable) {
      const body = el('div', { class: 'stack' },
        el('p', { style: { margin: 0 }, text: 'Remote Control registers this session with your Claude account so you can continue it from claude.ai/code or the Claude app (for example on your phone). Claude keeps running here, on this server, with the same permission mode; approvals can then also be answered there.' }),
        el('p', { style: { margin: 0 }, class: 'faint', text: `It stays on while this session’s process runs. Hermes Agent Manager stops a session after ${Math.round((state.ccLimits?.idle_timeout || 600) / 60)} idle minutes (60 while Remote Control is on), which also ends Remote Control. Your separate Claude remote-control host is not touched.` }),
        !this.live?.managed ? el('p', { style: { margin: 0 }, text: 'This starts the session on the server first.' }) : null);
      const ok = await confirmDialog({ title: 'Turn on Remote Control?', body, confirmLabel: 'Turn on', iconName: 'external' });
      if (!ok) return;
    }
    try {
      const r = await live.cc('cc.remote', { sid: this.sid, enabled: enable, confirm: true, mode: this.mode }, 90000);
      toast(enable ? (r.session_url ? 'Remote Control is on' : 'Remote Control is on (no link returned)') : 'Remote Control is off', 'ok');
    } catch (e) { await this.explainError(e); }
  }

  // ------------------------------------------------------------------ sub-agents drawer
  subCount() {
    const fileIds = new Set(this.subsFile.map(x => x.tool_use_id).filter(Boolean));
    const liveOnly = this.liveTasks().filter(t => !t.tool_use_id || !fileIds.has(t.tool_use_id));
    const liveRunning = new Set(this.liveTasks().filter(t => t.status === 'running').map(t => t.tool_use_id));
    const running = this.subsFile.filter(x => x.status === 'running' || liveRunning.has(x.tool_use_id)).length + liveOnly.filter(t => t.status === 'running').length;
    return { total: this.subsFile.length + liveOnly.length, running };
  }

  openSubagents(focus) {
    this.subFocus = focus || null;
    if (this.drawer?.isConnected) { if (!focus) { this.drawer.remove(); return; } this.drawSubagents(); return; }
    const close = el('button', { class: 'icon-btn', type: 'button', 'aria-label': 'Close' }, icon('x'));
    this.drawerBody = el('div', { class: 'dbody' });
    this.drawer = el('aside', { class: 'drawer', role: 'dialog', 'aria-label': 'Sub-agents' }, el('div', { class: 'dh' }, icon('layers'), 'Sub-agents', el('span', { class: 'spacer' }), close), this.drawerBody);
    close.addEventListener('click', () => this.drawer.remove());
    document.body.append(this.drawer);
    this.drawer.addEventListener('keydown', (e) => { if (e.key === 'Escape') this.drawer.remove(); });
    this.drawSubagents();
    this.refreshSubagents(true);
  }

  refreshSubagents(now) {
    clearTimeout(this.subT);
    this.subT = setTimeout(async () => {
      if (!this.drawer?.isConnected && !this.subCount().running) return;
      try { const r = await api(`/api/claude/subagents?id=${this.sid}`); this.subsFile = r.subagents || []; }
      catch { if (!this.gone) this.refreshSubagents(); return; } // it asks on until it knows
      if (this.gone) return;
      this._headSig = null; this.renderHead();
      if (this.drawer?.isConnected) this.drawSubagents();
      if (this.drawer?.isConnected || this.subCount().running) this.refreshSubagents();
    }, now ? 0 : 4000);
  }

  drawSubagents() {
    if (!this.drawerBody) return;
    const body = document.createElement('div');
    const liveBy = new Map(this.liveTasks().map(t => [t.tool_use_id || t.task_id, t]));
    const rows = this.subsFile.map(x => ({ ...x, live: liveBy.get(x.tool_use_id) || null }));
    const fileIds = new Set(this.subsFile.map(x => x.tool_use_id).filter(Boolean));
    for (const t of this.liveTasks()) if (!t.tool_use_id || !fileIds.has(t.tool_use_id)) rows.unshift({ agent_id: null, tool_use_id: t.tool_use_id, description: t.description, type: t.subagent_type || t.task_type, status: t.status, live: t, first_at: t.started_at ? new Date(t.started_at * 1000).toISOString() : null });
    const showHidden = this.showHiddenSubs;
    const hidden = (x) => x.agent_id && !!state.prefs.hidden?.[`claude:${this.sid}:${x.agent_id}`];
    const visible = rows.filter(x => showHidden || !hidden(x) || (this.subFocus && x.tool_use_id === this.subFocus.tool_use_id));
    if (!rows.length) body.append(emptyState('layers', 'No sub-agents', 'When Claude delegates work (the Task / Agent tool), the helpers show up here with their status, type, start time and token use.'));
    for (const x of visible) {
      const focus = this.subFocus && x.tool_use_id && x.tool_use_id === this.subFocus.tool_use_id;
      const card = claudeSubCard(this.sid, x, { redraw: () => this.drawSubagents(), stop: x.live && x.live.status === 'running' && this.mine() ? () => this.stopSubagent(x.live) : null });
      card.dataset.key = `${x.agent_id || x.live?.task_id}`;
      if (focus) card.classList.add('focus');
      body.append(card);
    }
    const nh = rows.filter(hidden).length;
    if (nh) { const b = el('button', { class: 'btn ghost sm', type: 'button' }, showHidden ? 'Hide hidden' : `Show ${nh} hidden`); b.addEventListener('click', () => { this.showHiddenSubs = !showHidden; this.drawSubagents(); }); body.append(b); }
    morphChildren(this.drawerBody, [...body.childNodes]);
    if (this.subFocus) {
      const target = this.drawerBody.querySelector('.subagent-card.focus');
      if (target) target.scrollIntoView({ block: 'nearest' });
      else if (this.subFocus && !this._focusWarned) { this._focusWarned = true; toast('That sub-agent has no transcript yet'); }
    }
  }

  async stopSubagent(t) {
    const ok = await confirmDialog({ title: 'Stop this sub-agent?', body: `“${t.description || t.subagent_type || 'Sub-agent'}” stops; Claude gets told it was stopped and carries on with the main task.`, confirmLabel: 'Stop sub-agent', danger: true, iconName: 'stop' });
    if (!ok) return;
    try { const r = await live.cc('cc.stop_task', { sid: this.sid, task_id: t.task_id, confirm: true }); toast(r.already ? `It had already ${r.already}` : 'Stopping sub-agent…', 'ok'); }
    catch (e) { toast(e.message, 'err'); }
  }

  // ------------------------------------------------------------------ admin (rename / delete / archive / mark)
  async toggleHelper() {
    const d = this.data;
    try {
      const r = await api('/api/claude/helper', { body: { id: d.id, helper: !d.helper } });
      Object.assign(d, { helper: r.helper, helper_source: r.helper_source, launcher: r.launcher, launcher_label: r.launcher_label });
      toast(r.helper ? `Marked as a helper agent (launched by ${r.launcher_label})` : 'Marked as yours: it’s back among your own sessions', 'ok');
      this.ctx.reloadList(); this._headSig = null; this.renderHead();
    } catch (e) { toast(e.message, 'err'); }
  }

  async rename() {
    const d = this.data;
    const v = await promptDialog({ title: 'Rename Claude Code session', confirmLabel: 'Review', fields: [{ name: 'title', label: 'Title', value: d.title }] });
    if (!v || !v.title.trim() || v.title.trim() === d.title) return;
    const ok = await confirmDialog({ title: 'Rename this session?', body: `“${d.title}” → “${v.title.trim()}”. Saved the way Claude Code stores titles; a backup goes to the backups folder on the server.`, confirmLabel: 'Rename', iconName: 'edit' });
    if (!ok) return;
    try { await api('/api/claude/rename', { body: { id: d.id, project: d.project, title: v.title.trim(), confirm: true } }); toast('Renamed', 'ok'); this.ctx.reloadList(); this.load(); }
    catch (e) { toast(e.message, 'err'); }
  }

  async remove() {
    const d = this.data;
    const body = el('div', { class: 'stack' },
      el('div', { class: 'kv' }, el('div', { class: 'k', text: 'Session' }), el('div', { class: 'v', text: d.title }), el('div', { class: 'k', text: 'Entries' }), el('div', { class: 'v', text: num(d.total) }),
        el('div', { class: 'k', text: 'Sub-agents' }), el('div', { class: 'v', text: String(d.subagents?.length || 0) }), el('div', { class: 'k', text: 'Id' }), el('div', { class: 'v', text: d.id })),
      el('div', { class: 'banner err' }, icon('alert'), el('div', { text: 'This permanently deletes the transcript and its folder (sub-agents, tool results). It can’t be undone. Archive instead if you might want it back.' })));
    const typed = await confirmDialog({ title: 'Delete this session permanently?', body, confirmLabel: 'Delete forever', danger: true, requireText: ['DELETE', d.title], iconName: 'trash' });
    if (!typed) return;
    try { await api('/api/claude/delete', { body: { id: d.id, project: d.project, confirm: true, confirm_text: typed } }); toast('Deleted', 'ok'); this.ctx.reloadList(); go('#/claude'); }
    catch (e) { toast(e.message, 'err'); }
  }

  async move(direction) {
    const d = this.data;
    const body = el('div', { class: 'stack' },
      el('p', { style: { margin: 0 }, text: direction === 'archive'
        ? 'Moves the transcript (and its folder of sub-agents and tool results, if any) into ~/.claude/archived-projects. Nothing is deleted, and you can restore it any time.'
        : 'Moves the transcript back into ~/.claude/projects so Claude Code lists it again.' }),
      el('div', { class: 'kv' }, el('div', { class: 'k', text: 'Session' }), el('div', { class: 'v', text: d.title }), el('div', { class: 'k', text: 'Project' }), el('div', { class: 'v', text: d.project }), el('div', { class: 'k', text: 'Id' }), el('div', { class: 'v', text: d.id })));
    const ok = await confirmDialog({ title: direction === 'archive' ? 'Archive this session?' : 'Restore this session?', body, confirmLabel: direction === 'archive' ? 'Archive' : 'Restore', iconName: direction === 'archive' ? 'archive' : 'restore' });
    if (!ok) return;
    try {
      await api('/api/claude/move', { body: { id: d.id, project: d.project, direction, confirm: true } });
      toast(direction === 'archive' ? 'Archived' : 'Restored', 'ok');
      this.ctx.reloadList(); this.load();
    } catch (e) { toast(e.message, 'err'); }
  }
}

// ============================================================================ rendering helpers

const sameText = (a, b) => String(a || '').replace(/\s+/g, ' ').trim() === String(b || '').replace(/\s+/g, ' ').trim();

function userNode(it, pendingState) {
  const bubble = el('div', { class: 'bubble' });
  bubble.textContent = it.text;
  if (it.images) bubble.append(el('div', { class: 'media-row' }, el('span', { class: 'attach-chip' }, icon('image'), `${it.images} image${it.images > 1 ? 's' : ''}`)));
  return el('div', { class: 'msg user' }, el('div', { class: 'body', style: { display: 'flex', flexDirection: 'column', alignItems: 'flex-end' } }, bubble,
    el('div', { class: 'stamp' }, pendingState === 'steered'
      ? [el('span', { class: 'tag amber', title: 'Send now: Claude takes this into its current work', text: 'steer' }), el('span', { class: 'faint', text: 'sent into the current work' })]
      : pendingState ? el('span', { class: 'tag amber', text: pendingState === 'starting' ? 'starting Claude…' : pendingState }) : null,
      it.text ? el('span', { class: 'tools-row' }, copyButton(() => it.text)) : null, el('span', { title: fullStamp(it.ts), text: timeOfDay(it.ts) }))));
}

function metaNode(it) {
  const report = it.kind === 'agent_report';
  const label = report ? 'Sub-agent report' : it.kind === 'system' ? 'System' : 'Meta / injected context';
  const text = report ? agentReportText(it.text) : it.text;
  return el('div', { class: 'msg notice' }, el('div', { class: 'gutter' }), el('div', { class: 'body' }, el('div', { class: 'content' },
    fold(`m:${it.key}`, 'fold', [icon(report ? 'layers' : 'info'), el('span', { text: label }), report ? el('span', { class: 'faint', text: `· ${text.split('\n')[0].slice(0, 80)}` }) : null],
      () => report ? el('div', { class: 'tbody', style: { margin: '6px 0 0 18px' } }, renderMarkdown(text)) : el('pre', { class: 'out wrap', text: text.slice(0, 20000) })))));
}

/** The report inside Claude Code's <agent-message> hand-back frame (its lines are indented by the harness). */
function agentReportText(raw) {
  const m = /The report follows:\s*\n([\s\S]*?)<\/agent-message>\s*$/.exec(raw);
  const body = m ? m[1] : raw.replace(/^<agent-message[^>]*>/, '').replace(/<\/agent-message>\s*$/, '');
  const lines = body.split('\n');
  const indent = Math.min(...lines.filter(l => l.trim()).map(l => l.match(/^ */)[0].length), 8);
  return lines.map(l => l.slice(Number.isFinite(indent) ? indent : 0)).join('\n').trim() || raw;
}

function textNode(it) {
  const wrap = el('div', null, el('div', { class: 'content' }, renderMarkdown(it.text)));
  if (it.truncated) wrap.append(el('div', { class: 'trunc-note', text: 'Message truncated for display.' }));
  wrap.append(el('div', { class: 'stamp' }, el('span', { class: 'tools-row' }, copyButton(() => it.text)), el('span', { title: fullStamp(it.ts), text: timeOfDay(it.ts) }), it.model ? el('span', { class: 'faint', text: it.model }) : null));
  return wrap;
}

function todoNode(it) {
  let todos = [];
  try { todos = JSON.parse(it.text).todos || []; } catch { todos = []; }
  const done = todos.filter(t => t.status === 'completed').length;
  const box = el('div', { class: 'cc-todos' }, el('div', { class: 'cc-todos-h' }, icon('check'), `Plan · ${done}/${todos.length} done`));
  for (const t of todos.slice(0, 40)) {
    const st = t.status === 'completed' ? 'done' : t.status === 'in_progress' ? 'doing' : 'todo';
    box.append(el('div', { class: `cc-todo ${st}` }, el('span', { class: 'box', text: st === 'done' ? '✓' : st === 'doing' ? '▸' : '' }), el('span', { text: String(t.status === 'in_progress' && t.activeForm ? t.activeForm : t.content || '') })));
  }
  return box;
}

function buildStream() {
  const thinking = el('div', { class: 'thinking' }, el('div', { class: 'tbody', style: { margin: '2px 0 6px', maxHeight: '160px', overflow: 'hidden' } }));
  const content = el('div', { class: 'content' });
  const tool = el('div', { class: 'cc-preparing' });
  const typing = el('div', { class: 'typing', 'aria-label': 'Working' }, el('i'), el('i'), el('i'));
  const status = el('div', { class: 'stamp' });
  const body = el('div', { class: 'body' }, thinking, content, tool, typing, status);
  const node = el('div', { class: 'msg assistant streaming' }, el('div', { class: 'gutter' }, el('div', { class: 'avatar sm df' }, 'C')), body);
  node.__parts = { thinking, content, tool, typing, status, text: null };
  return node;
}

/** <details> whose open state survives re-renders (keyed), with its body built lazily on first open. */
export function fold(key, cls, summary, bodyFn) {
  const d = el('details', { class: cls });
  d.append(el('summary', null, icon('chev', 'chev'), ...summary));
  let filled = false;
  const fill = () => { if (!filled) { filled = true; d.append(bodyFn()); } };
  if (key && openFolds.has(key)) { d.open = true; fill(); }
  d.addEventListener('toggle', () => { if (d.open) { fill(); key && openFolds.add(key); } else if (key) openFolds.delete(key); });
  return d;
}

export function out(text, truncated) {
  const LIMIT = 4000;
  const pre = el('pre', { class: 'out wrap' });
  pre.textContent = text.length > LIMIT ? text.slice(0, LIMIT) : text;
  const wrap = el('div', { class: 'stack', style: { gap: '4px' } }, pre);
  if (text.length > LIMIT || truncated) {
    const note = el('div', { class: 'trunc-note' }, text.length > LIMIT ? `Showing ${LIMIT.toLocaleString()} of ${text.length.toLocaleString()} characters` : 'Truncated by the server');
    if (text.length > LIMIT) { const more = el('button', { class: 'btn ghost sm', type: 'button' }, 'Show all'); more.addEventListener('click', () => { pre.textContent = text; more.remove(); }); note.append(more); }
    note.append(copyButton(() => text));
    wrap.append(note);
  }
  return wrap;
}

function editDiff(oldS, newS) {
  const lines = [];
  for (const l of String(oldS ?? '').split('\n')) lines.push('-' + l);
  for (const l of String(newS ?? '').split('\n')) lines.push('+' + l);
  return lines.join('\n');
}

/** Tool input, shown the way a person reads it: commands as code, edits as a diff, writes as content. */
function toolInput(call, args, compactView) {
  const name = call.name || '';
  const wrap = el('div', { class: 'stack', style: { gap: '6px' } });
  if (name === 'Bash' && args.command) {
    wrap.append(el('div', { class: 'label', text: 'Command' }), out(String(args.command)));
    if (args.description && !compactView) wrap.append(el('div', { class: 'faint', text: String(args.description) }));
  } else if ((name === 'Edit' || name === 'MultiEdit') && args.file_path) {
    wrap.append(el('div', { class: 'label' }, 'Edit ', el('span', { class: 'mono', text: String(args.file_path) })));
    const edits = Array.isArray(args.edits) ? args.edits : [{ old_string: args.old_string, new_string: args.new_string }];
    const diff = edits.map(e => editDiff(e.old_string, e.new_string)).join('\n@@\n');
    wrap.append(diffView(diff.slice(0, 60000)));
    if (diff.length > 60000) wrap.append(el('div', { class: 'trunc-note' }, `Diff shown up to 60,000 of ${diff.length.toLocaleString()} characters`, copyButton(() => diff)));
  } else if (name === 'Write' && args.file_path) {
    wrap.append(el('div', { class: 'label' }, 'Write ', el('span', { class: 'mono', text: String(args.file_path) })), out(String(args.content ?? '')));
  } else {
    wrap.append(el('div', { class: 'label', text: 'Input' }), out(call.text, call.truncated));
    return wrap;
  }
  // Everything else in the input (e.g. run_in_background, replace_all, timeout) so nothing is approved unseen.
  const shown = new Set(['command', 'description', 'file_path', 'old_string', 'new_string', 'edits', 'content']);
  const rest = Object.fromEntries(Object.entries(args).filter(([k]) => !shown.has(k)));
  if (Object.keys(rest).length) wrap.append(el('div', { class: 'label', text: 'Other parameters' }), out(JSON.stringify(rest, null, 1)));
  return wrap;
}

export function claudeSubCard(sid, x, opts = {}) {
  const { inline = false, redraw = null, stop = null } = opts;
  const key = `claude:${sid}:${x.agent_id}`;
  const status = x.live?.status && x.live.status !== 'running' && x.status === 'running' ? x.live.status : (x.live?.status === 'running' ? 'running' : x.status);
  const tokens = x.live?.total_tokens || x.tokens;
  const card = el('div', { class: 'subagent-card' });
  card.append(el('div', { class: 'sa-head' }, el('span', { class: `dot ${status === 'running' ? 'green pulse' : status === 'failed' ? 'red' : (status === 'stopped' || status === 'killed') ? 'amber' : 'green'}` }),
    el('strong', { text: x.description || x.agent_id || 'Sub-agent' }), el('span', { class: `tag ${SA_CLS[status] || ''}`, text: status || '?' }), el('span', { class: 'tag', text: x.type || 'agent' }),
    x.background ? el('span', { class: 'tag', text: 'background' }) : null,
    el('span', { class: 'faint', style: { fontSize: '11.5px' }, text: [x.messages ? `${num(x.messages)} msgs` : null, tokens ? `${compact(tokens)} tokens` : null,
      x.live?.tool_uses ? `${x.live.tool_uses} tools` : null, x.live?.last_tool && status === 'running' ? `last ${x.live.last_tool}` : null,
      `started ${x.first_at ? fullStamp(x.first_at) : x.mtime ? timeShort(x.mtime) : '—'}`].filter(Boolean).join(' · ') })));
  if (x.goal) card.append(el('details', { class: 'fold', open: inline ? true : null }, el('summary', null, icon('chev', 'chev'), 'Goal / instructions'), el('pre', { class: 'out wrap', style: { marginTop: '6px', maxHeight: '260px' }, text: x.goal })));
  const summary = x.summary || x.live?.summary;
  if (summary) card.append(el('details', { class: 'fold', open: inline ? true : null }, el('summary', null, icon('chev', 'chev'), status === 'running' ? 'Latest' : 'Result'), el('div', { style: { margin: '6px 0 0 18px' } }, renderMarkdown(summary))));
  const acts = el('div', { class: 'sa-actions' });
  if (!inline && x.agent_id) acts.append(el('a', { class: 'btn sm', href: `#/claude/${sid}/${x.agent_id}` }, icon('eye'), 'Open transcript'));
  if (stop) {
    const b = el('button', { class: 'btn sm danger', type: 'button' }, icon('stop'), 'Stop');
    b.addEventListener('click', stop);
    acts.append(b);
  }
  if (!inline && x.agent_id && status !== 'running') {
    const h = !!state.prefs.hidden?.[key];
    const b = el('button', { class: 'btn sm ghost', type: 'button' }, icon(h ? 'eye' : 'archive'), h ? 'Unhide' : 'Hide');
    b.addEventListener('click', async () => { await setPref('hidden', key, !h); redraw && redraw(); });
    acts.append(b);
  }
  if (acts.childNodes.length) card.append(acts);
  return card;
}
