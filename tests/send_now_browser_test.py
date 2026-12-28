"""Headless-Chrome test of the 'Send now' bubble in both chat views, fully offline.

The real web/ files are served by a throwaway static server (no backend, no gateway, no Claude process):
`fetch` and the live WebSocket object (`live.request`, `live.cc`, ...) are mocked in the page, and gateway /
Claude events are injected with the app's own event bus. Nothing is ever sent to an agent.

Checks that a steered message shows in the thread at once, in the right place (after the stored rows, before
the streaming reply), tagged as a steer, stays there while the turn keeps working, and is replaced (never
duplicated) by the stored row when it lands, including when Hermes stores several steers as one joined row and
when the text equals an older message.

Usage: .venv/bin/python tests/send_now_browser_test.py   (exit 1 on failure)"""
import asyncio, json, os, random, subprocess, sys, tempfile
from pathlib import Path
import aiohttp

WEB = Path(__file__).resolve().parent.parent / "web"

TEST = r"""
(async () => {
  const out = []; const ok = (c, m) => out.push((c ? 'ok   ' : 'FAIL ') + m);
  const tick = (ms = 60) => new Promise(r => setTimeout(r, ms));
  const app = await import('/assets/js/app.js');
  const { openTranscript } = await import('/assets/js/views/chats.js');
  const { ClaudeChat } = await import('/assets/js/views/claude_chat.js');
  const { state, live, emit } = app;
  state.boot = { profiles: [{ id: 'bravo', label: 'Bravo' }], agents: [], allow_writes: true, home: '/home/someone' };
  state.gatewayConnected = true; state.claudeRunning = [];
  live.connected = true;
  const sent = [];
  live.watch = () => {}; live.unwatch = () => {}; live.raw = (m) => sent.push(m);
  live.ccAttach = () => Promise.resolve({ state: null }); live.ccDetach = () => {};

  // ------------------------------------------------------------------ Hermes chat (chats.js)
  const SID = 'sess_test';
  const T0 = Date.now() / 1000 - 600;
  let rows = [
    { id: 1934, kind: 'user', text: 'RATE 0', ts: T0, submission_id: 'ham-old', admission_id: 'admold', media: [], meta: { via_app: true } },
    { id: 1935, kind: 'assistant', text: 'Rated 0.', ts: T0 + 5, tool_calls: [], media: [] },
    { id: 1942, kind: 'user', text: 'RATE 9', ts: T0 + 60, submission_id: 'ham-9', admission_id: 'adm9', media: [], meta: { via_app: true } },
    { id: 1943, kind: 'assistant', text: '', ts: T0 + 61, tool_calls: [{ id: 'call1', name: 'agentline', args: '{"text":"ask juliet"}' }], media: [] },
  ];
  const realFetch = window.fetch;
  window.fetch = async (url, init) => {
    const u = String(url);
    const j = (o) => new Response(JSON.stringify(o), { status: 200, headers: { 'Content-Type': 'application/json' } });
    if (u.startsWith('/api/hermes/session?')) return j({ id: SID, source: 'signal', routed: true, can_send: true, title: 'Bravo', message_count: rows.length, lineage: [] });
    if (u.startsWith('/api/hermes/messages?')) return j({ rows: /after_id/.test(u) ? [] : rows, has_more: false });
    if (u.startsWith('/api/hermes/subagents?')) return j({ subagents: [] });
    if (u.startsWith('/api/claude/transcript?')) return j({ items: [], title: 'cc test', state: 'saved', project_label: '~/x', start: 0, size: 0, total: 0 });
    return new Response('{"error":"offline test"}', { status: 404 });
  };
  let ack = null;
  live.request = async (m) => { sent.push(m); if (typeof ack === 'function') return ack(m); return ack; };

  const host = document.createElement('div'); host.style.cssText = 'position:fixed;inset:0;display:flex;flex-direction:column;background:var(--bg);z-index:5';
  document.body.append(host);
  const v = openTranscript(host, 'bravo', SID, {});
  for (let i = 0; i < 50 && !v.meta; i++) await tick(40);
  const W = (extra) => emit('ws:watch', { profile: 'bravo', session_id: SID, attached: true, running: true, pending: [], prompts: [], ...extra });
  W();
  // the turn is working: a tool is running
  emit('ws:event', { profile: 'bravo', session_id: SID, event: { type: 'tool.start', payload: { tool_id: 'call1', name: 'agentline', args: 'ask juliet' } } });
  await tick();

  const users = () => [...v.inner.querySelectorAll('.msg.user')];
  const bubbleOf = (text) => users().filter(n => n.querySelector('.bubble')?.textContent === text);
  const kids = () => [...v.inner.children];
  const isSteer = (n) => !!n && [...n.querySelectorAll('.stamp .tag')].some(t => /steer/i.test(t.textContent));
  const beforeStream = (n) => { const s = v.inner.querySelector('.msg.streaming'); return !!n && !!s && kids().indexOf(n) < kids().indexOf(s); };
  const afterStored = (n) => { const lastStored = users().filter(x => !/opt/.test(x.dataset.k || ''))[0]; return !!n && kids().indexOf(n) > kids().indexOf(v.inner.querySelector('.msg.assistant:not(.streaming)')); };

  // 1) Composer Send now with a text that equals an OLDER message
  ack = { ok: true, op: 'steer', steer: { mode: 'steered', status: 'queued' }, receipt: null };
  v.textarea.value = 'RATE 0';
  await v.send({ now: true });
  await tick();
  let b = bubbleOf('RATE 0');
  ok(sent.some(m => m.op === 'steer' && m.text === 'RATE 0'), 'composer Send now uses op steer');
  ok(b.length === 2, `repeat text: steered bubble shows next to the old "RATE 0" (bubbles: ${b.length})`);
  const steerRate = b[1];
  ok(isSteer(steerRate), 'steered bubble is tagged "steer"');
  ok(/current work/i.test(steerRate?.textContent || ''), 'steered bubble says it went into the current work');
  ok(beforeStream(steerRate) && afterStored(steerRate), 'steered bubble sits after the stored rows and before the streaming reply');
  await tick(400);
  const rect = steerRate?.getBoundingClientRect(), tr = v.thread.getBoundingClientRect();
  ok(!!rect && rect.height > 0 && getComputedStyle(steerRate).visibility !== 'hidden' && getComputedStyle(steerRate).opacity !== '0'
     && rect.bottom <= tr.bottom + 1 && rect.top >= tr.top - 1, 'steered bubble is visible and scrolled into view');
  // the turn keeps working: deltas, tool rows land, a second tool runs
  emit('ws:event', { profile: 'bravo', session_id: SID, event: { type: 'tool.complete', payload: { tool_id: 'call1', summary: 'done' } } });
  emit('ws:rows', { profile: 'bravo', session_id: SID, rows: [{ id: 1944, kind: 'tool_result', tool_call_id: 'call1', name: 'agentline', text: 'ok', ts: T0 + 70 }] });
  emit('ws:event', { profile: 'bravo', session_id: SID, event: { type: 'message.delta', payload: { text: 'Working on it' } } });
  await tick(100);
  ok(bubbleOf('RATE 0').length === 2 && isSteer(bubbleOf('RATE 0')[1]), 'steered bubble stays while the turn keeps working (rows + deltas)');

  // 2) A second, new steer in the same turn
  v.textarea.value = 'Ask juliet if the other plan would work better';
  await v.send({ now: true });
  await tick();
  b = bubbleOf('Ask juliet if the other plan would work better');
  ok(b.length === 1 && isSteer(b[0]) && beforeStream(b[0]), 'second steer shows at once, tagged, before the stream');
  // Hermes drains both steers at the next tool result and stores ONE joined steer row.
  emit('ws:rows', { profile: 'bravo', session_id: SID, rows: [
    { id: 1945, kind: 'user', steer: true, text: 'RATE 0\nAsk juliet if the other plan would work better', ts: T0 + 80, submission_id: null, admission_id: null, media: [], meta: {} },
    { id: 1946, kind: 'assistant', text: '', ts: T0 + 80, tool_calls: [{ id: 'call2', name: 'agentline', args: '{}' }], media: [] }] });
  await tick(100);
  const joined = users().filter(n => /Ask juliet if the other/.test(n.textContent));
  ok(joined.length === 1, `joined steer row replaces both bubbles, no duplicate (bubbles with the text: ${joined.length})`);
  ok(isSteer(joined[0]), 'stored steer row is tagged "steer"');
  ok(bubbleOf('RATE 0').length === 1, `no leftover optimistic "RATE 0" (count ${bubbleOf('RATE 0').length})`);
  ok(v.optimistic.length === 0, `optimistic list emptied (${v.optimistic.length})`);

  // 3) Queued row (e.g. sent from Signal, or after a reload: no optimistic bubble of ours) -> Send now
  W({ pending: [{ admission_id: 'admQ', input_id: 'subQ', status: 'queued', text: 'check the invoice too', mine: false }] });
  await tick();
  ok(!bubbleOf('check the invoice too').length && !!v.footer.querySelector('.queue .now-btn'), 'queued message is in the queue strip, not the thread');
  ack = { ok: true, op: 'steer_queued', steer: { mode: 'steered', via: 'cancel+steer' }, receipt: null };
  v.footer.querySelector('.queue .now-btn').click();
  await tick();
  W({ pending: [] });  // the gateway drops the queued row
  await tick();
  b = bubbleOf('check the invoice too');
  ok(sent.some(m => m.op === 'steer_queued' && m.admission_id === 'admQ'), 'queued-row Send now uses op steer_queued');
  ok(b.length === 1 && isSteer(b[0]) && beforeStream(b[0]), 'queued-row Send now: bubble appears in the thread at once, tagged, before the stream');

  // 4) Queued from this web page (Enter while working), then Send now on its queue row
  ack = { ok: true, op: 'send', receipt: { admission_id: 'admW', submission_id: 'ham-W', status: 'queued' } };
  v.textarea.value = 'and the deposit';
  await v.send();
  W({ pending: [{ admission_id: 'admW', input_id: 'ham-W', status: 'queued', text: 'and the deposit', mine: true }] });
  await tick();
  ok(!bubbleOf('and the deposit').length, 'queued web message waits in the queue strip (not duplicated in the thread)');
  ack = { ok: true, op: 'steer_queued', steer: { mode: 'steered', via: 'gateway' }, receipt: null };
  const nowBtn = [...v.footer.querySelectorAll('.queue-item')].find(q => /and the deposit/.test(q.textContent))?.querySelector('.now-btn');
  nowBtn.click();
  await tick();
  W({ pending: [] });
  await tick();
  b = bubbleOf('and the deposit');
  ok(b.length === 1 && isSteer(b[0]) && beforeStream(b[0]), 'web-queued then Send now: one tagged bubble before the stream');
  // stored late, as one joined steer row; then the turn ends
  emit('ws:rows', { profile: 'bravo', session_id: SID, rows: [
    { id: 1950, kind: 'user', steer: true, text: 'check the invoice too\nand the deposit', ts: T0 + 120, media: [], meta: {} },
    { id: 1951, kind: 'assistant', text: 'All done.', ts: T0 + 125, tool_calls: [], media: [] }] });
  emit('ws:event', { profile: 'bravo', session_id: SID, event: { type: 'message.complete', payload: { text: 'All done.', status: 'complete' } } });
  await tick(150);
  ok(users().filter(n => /and the deposit/.test(n.textContent)).length === 1 && users().filter(n => /check the invoice/.test(n.textContent)).length === 1, 'late stored steer row replaces both bubbles exactly once');

  // 5) Normal send still settles by id (regression guard), and a fallback-to-queue steer stays a queued message
  W({ running: false });
  ack = { ok: true, op: 'send', receipt: { admission_id: 'admN', submission_id: 'ham-N', status: 'accepted' } };
  v.textarea.value = 'RATE 9';
  await v.send();
  await tick();
  ok(bubbleOf('RATE 9').length === 2, 'normal send of a repeated text shows its own bubble');
  emit('ws:rows', { profile: 'bravo', session_id: SID, rows: [{ id: 1960, kind: 'user', text: 'RATE 9', ts: T0 + 200, submission_id: 'ham-N', admission_id: 'admN', media: [], meta: { via_app: true } }] });
  await tick(100);
  ok(bubbleOf('RATE 9').length === 2 && v.optimistic.length === 0, 'normal send replaced by its stored row (by id), no duplicate');
  W({ running: true });
  ack = { ok: true, op: 'steer', steer: { mode: 'queued', why: 'unsupported', message: 'cannot be steered' }, receipt: { admission_id: 'admF', submission_id: 'ham-F', status: 'queued' } };
  v.textarea.value = 'fallback text';
  await v.send({ now: true });
  W({ pending: [{ admission_id: 'admF', input_id: 'ham-F', status: 'queued', text: 'fallback text', mine: true }] });
  await tick();
  ok(!bubbleOf('fallback text').length && [...v.footer.querySelectorAll('.queue-item')].some(q => /fallback text/.test(q.textContent)), 'steer that fell back to the queue shows as a queued row, not a steer bubble');
  v.destroy(); host.remove();

  // ------------------------------------------------------------------ Claude Code chat (claude_chat.js)
  const host2 = document.createElement('div'); host2.style.cssText = host.style.cssText; document.body.append(host2);
  const CS = '11111111-2222-3333-4444-555555555555';
  const cc = new ClaudeChat(host2, CS, null, { listSession: () => null, reloadList: () => {} });
  for (let i = 0; i < 50 && !cc.data; i++) await tick(40);
  const L = (extra) => emit('ws:cc_state', { sid: CS, state: { managed: true, busy: true, state: 'busy', owner: live.clientId, mode: 'auto', queue: [], approvals: [], tasks: [], ...extra } });
  L();
  emit('ws:cc', { sid: CS, ev: { k: 'items', items: [{ key: 'u0:0', kind: 'user', text: 'run the loop', ts: new Date().toISOString() }, { key: 'a0:0', kind: 'assistant', text: 'Running it', ts: new Date().toISOString() }] } });
  await tick();
  const ccUsers = () => [...cc.inner.querySelectorAll('.msg.user')];
  const ccBubble = (t) => ccUsers().filter(n => n.querySelector('.bubble')?.textContent === t);
  const ccBeforeStream = (n) => { const k = [...cc.inner.children]; const s = cc.inner.querySelector('.msg.streaming, .msg.assistant:last-child'); return !!n && k.indexOf(n) > k.indexOf(cc.inner.querySelector('.msg.assistant')); };
  live.cc = async (op, p) => { sent.push({ op, ...p }); if (op === 'cc.send_now' && p.text) return { uuid: 'u1', queued: true, send_now: 'delivering', sent_now: true }; if (op === 'cc.send_now') return { uuid: p.uuid, send_now: 'stopped', sent_now: true }; if (op === 'cc.send') return { uuid: 'u2', queued: true }; return {}; };
  cc.textarea.value = 'PIVOT now';
  await cc.send({ now: true });
  L({ queue: [{ uuid: 'u1', text: 'PIVOT now', images: 0, state: 'queued' }] });
  await tick(100);
  b = ccBubble('PIVOT now');
  ok(sent.some(m => m.op === 'cc.send_now' && m.text === 'PIVOT now'), 'Claude: composer Send now uses cc.send_now');
  ok(b.length === 1, `Claude: Send now bubble shows in the thread at once (count ${b.length})`);
  ok(isSteer(b[0]) && ccBeforeStream(b[0]), 'Claude: bubble tagged as sent now, after the existing reply');
  ok(![...cc.footer.querySelectorAll('.queue-item')].some(q => /PIVOT now/.test(q.textContent)), 'Claude: not shown a second time in the queue strip');
  // 'stopped': the running turn ends first; the bubble must survive that result until Claude takes the message
  emit('ws:cc', { sid: CS, ev: { k: 'result', subtype: 'success' } });
  await tick(100);
  ok(ccBubble('PIVOT now').length === 1, 'Claude: bubble survives the end of the interrupted turn');
  emit('ws:cc', { sid: CS, ev: { k: 'items', items: [{ key: 'u1:0', kind: 'user', text: 'PIVOT now', ts: new Date().toISOString() }] } });
  L({ queue: [] });
  await tick(100);
  ok(ccBubble('PIVOT now').length === 1 && !cc.optimistic.length, 'Claude: replaced by the real message once Claude takes it (no duplicate)');
  // queued row -> Send now
  cc.textarea.value = 'queued then pushed';
  await cc.send();
  L({ queue: [{ uuid: 'u2', text: 'queued then pushed', images: 0, state: 'queued' }] });
  await tick(100);
  ok(!ccBubble('queued then pushed').length && [...cc.footer.querySelectorAll('.queue-item')].some(q => /queued then pushed/.test(q.textContent)), 'Claude: Enter while busy still queues (queue strip only)');
  [...cc.footer.querySelectorAll('.queue-item')].find(q => /queued then pushed/.test(q.textContent)).querySelector('.now-btn').click();
  await tick(100);
  b = ccBubble('queued then pushed');
  ok(b.length === 1 && isSteer(b[0]), 'Claude: queued-row Send now moves it into the thread at once, tagged');
  ok(![...cc.footer.querySelectorAll('.queue-item')].some(q => /queued then pushed/.test(q.textContent)), 'Claude: and out of the queue strip');
  emit('ws:cc', { sid: CS, ev: { k: 'items', items: [{ key: 'u2x:0', kind: 'user', text: 'queued then pushed', ts: new Date().toISOString() }] } });
  L({ queue: [] });
  await tick(100);
  ok(ccBubble('queued then pushed').length === 1 && !cc.optimistic.length, 'Claude: replaced once taken, even under another uuid (no duplicate)');
  cc.destroy(); host2.remove();
  window.fetch = realFetch;
  return JSON.stringify(out);
})()
"""


async def main():
    wport = random.randint(20000, 40000)
    web = subprocess.Popen([sys.executable, "-m", "http.server", str(wport), "--bind", "127.0.0.1", "--directory", str(WEB)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port = random.randint(40001, 60000)
    proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={port}",
                             "--remote-debugging-address=127.0.0.1", f"--user-data-dir={tempfile.mkdtemp(prefix='ham-sendnow-')}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(50):
                try:
                    page = next(t for t in await (await s.get(f"http://127.0.0.1:{port}/json")).json() if t.get("type") == "page"); break
                except Exception:
                    await asyncio.sleep(0.2)
            ws = await s.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0)
            n = 0

            async def cmd(m, **p):
                nonlocal n; n += 1; i = n
                await ws.send_json({"id": i, "method": m, "params": p})
                while True:
                    msg = json.loads((await ws.receive()).data)
                    if msg.get("id") == i:
                        return msg.get("result")
            await cmd("Page.enable"); await cmd("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)
            await cmd("Page.navigate", url=f"http://127.0.0.1:{wport}/#/settings"); await asyncio.sleep(2)
            r = await cmd("Runtime.evaluate", expression=TEST, awaitPromise=True, returnByValue=True)
            if "exceptionDetails" in r:
                print(json.dumps(r["exceptionDetails"], indent=1)[:3000]); sys.exit(1)
            lines = json.loads(r["result"]["value"]); print("\n".join(lines))
            if any(l.startswith("FAIL") for l in lines):
                sys.exit(1)
    finally:
        proc.terminate(); web.terminate()

asyncio.run(main())
