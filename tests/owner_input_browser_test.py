"""Headless-Chrome test of the owner-input cards (ask-owner), fully offline.

The real web/ files are served by a throwaway static server (no backend, no gateway, no agent): `fetch`,
`window.open` and the clipboard are mocked in the page and requests are pushed with the module's own apply().
Checks the card in the right agent's chat (and only there), the banner for other agents, the masked field with
show/hide, Submit (value goes only into the one POST and the field is wiped), Cancel, the terminal card ('Run in
terminal' opens the terminal URL and copies the command, Done/It failed), yes/no, the countdown and expiry, the
top-bar pill, and that the value never lands in the DOM, title, storage or the snapshot state. Runs at desktop and
Pixel sizes and saves screenshots.

Usage: .venv/bin/python tests/owner_input_browser_test.py [--shots DIR]   (exit 1 on failure)"""
import asyncio, base64, json, random, subprocess, sys, tempfile
from pathlib import Path
import aiohttp

WEB = Path(__file__).resolve().parent.parent / "web"
SHOTS = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
SECRET = "pw-CANARY-" + "%06x" % random.randrange(16 ** 6)

TEST = r"""
(async (SECRET, PHASE) => {
  const out = []; const ok = (c, m) => out.push((c ? 'ok   ' : 'FAIL ') + `[${PHASE}] ` + m);
  const tick = (ms = 60) => new Promise(r => setTimeout(r, ms));
  const app = await import('/assets/js/app.js');
  const oi = await import('/assets/js/owner_input.js');
  const { openTranscript } = await import('/assets/js/views/chats.js');
  const { state, live } = app;
  state.boot = { profiles: [{ id: 'juliet', label: 'Juliet' }, { id: 'bravo', label: 'Bravo' }], agents: [], allow_writes: true, home: '/home/someone' };
  state.gatewayConnected = true; state.claudeRunning = [];
  live.connected = true; live.watch = () => {}; live.unwatch = () => {}; live.raw = () => {}; live.request = async () => ({});

  const posts = []; const opened = []; const copied = [];
  window.open = (...a) => { opened.push(a); return null; };
  try { Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (t) => { copied.push(t); } }, configurable: true }); } catch {}
  const now = Date.now() / 1000;
  const REQ = {
    s1: { id: 'sec_aaaaaaaaaaaaaaaaaaaaaaaa', profile: 'juliet', label_profile: 'Juliet', kind: 'secret', label: 'SSH password for user@192.0.2.10', purpose: 'Run ssh-copy-id so I can reach your desktop with my key.', command: '', watch_for: '', created: now, expires: now + 280, status: 'pending' },
    t1: { id: 'ter_bbbbbbbbbbbbbbbbbbbbbbbb', profile: 'juliet', label_profile: 'Juliet', kind: 'terminal', label: 'Please run this command in your terminal', purpose: 'Adds my key to the desktop; type your password at the prompt.', command: 'ssh-copy-id -i ~/.ssh/id_ed25519.pub user@192.0.2.10', watch_for: 'Number of key(s) added', created: now, expires: now + 590, status: 'pending' },
    c1: { id: 'cg_ccccccccccccccccccccccc', profile: 'bravo', label_profile: 'Bravo', kind: 'secret', label: 'Payment API key', purpose: 'Rotate the key', command: '', watch_for: '', created: now, expires: now + 100, status: 'pending' },
  };
  let snap = { pending: [REQ.s1, REQ.t1, REQ.c1], recent: [], terminal_url: 'https://terminal.example.com/', now };
  const SID = 'sess_oi';
  window.fetch = async (url, init) => {
    const u = String(url);
    const j = (o, st = 200) => new Response(JSON.stringify(o), { status: st, headers: { 'Content-Type': 'application/json' } });
    if (u === '/api/owner-input' && (!init || !init.method || init.method === 'GET')) return j(snap);
    if (u === '/api/owner-input/respond') { posts.push({ headers: init.headers, body: JSON.parse(init.body) }); return j({ ok: true, status: 'answered' }); }
    if (u.startsWith('/api/hermes/session?')) return j({ id: SID, source: 'signal', routed: true, can_send: true, title: 'Juliet', message_count: 1, lineage: [] });
    if (u.startsWith('/api/hermes/messages?')) return j({ rows: [{ id: 1, kind: 'user', text: 'can you get onto my desktop?', ts: now - 60, media: [], meta: {} }, { id: 2, kind: 'assistant', text: 'I need your one-time password. I have put a request in Hermes Agent Manager.', ts: now - 50, tool_calls: [], media: [] }], has_more: false });
    if (u.startsWith('/api/hermes/subagents?')) return j({ subagents: [] });
    return new Response('{"error":"offline test"}', { status: 404 });
  };
  const host = document.createElement('div'); host.style.cssText = 'position:fixed;inset:0;display:flex;flex-direction:column;background:var(--bg);z-index:5';
  document.body.append(host);
  await oi.refresh();
  const v = openTranscript(host, 'juliet', SID, {});
  for (let i = 0; i < 50 && !v.meta; i++) await tick(40);
  await tick(100);

  const cards = () => [...v.footer.querySelectorAll('.oi-card')];
  ok(cards().length === 2, `two Juliet cards in Juliet's chat (got ${cards().length})`);
  ok(!v.footer.textContent.includes('Payment API key'), "Bravo's request is not in Juliet's chat");
  const banner = document.querySelector('.oi-banner');
  ok(!!banner && /Bravo needs you: Payment API key/.test(banner.textContent), 'banner announces the other agent\'s request');
  const sc = cards().find(c => c.classList.contains('oi-secret'));
  ok(!!sc && /Juliet/.test(sc.textContent) && sc.textContent.includes('SSH password for user@192.0.2.10') && sc.textContent.includes('Run ssh-copy-id'), 'secret card shows agent, label and purpose');
  ok(/expires in [0-9]+:[0-5][0-9]/.test(sc.querySelector('.oi-left').textContent), 'countdown shown: ' + sc.querySelector('.oi-left').textContent);
  const input = sc.querySelector('input.oi-secret');
  ok(input.type === 'password' && input.getAttribute('autocomplete') === 'off', 'field is masked, autocomplete off');
  const eye = sc.querySelector('.oi-eye');
  eye.click(); ok(input.type === 'text' && eye.getAttribute('aria-pressed') === 'true', 'show toggle reveals');
  eye.click(); ok(input.type === 'password', 'hide toggle masks again');
  // the card survives a re-render while typing (no rebuild of a pending card)
  input.value = SECRET.slice(0, 4);
  oi.apply({ ...snap, now: Date.now() / 1000 });
  ok(cards().find(c => c.classList.contains('oi-secret'))?.querySelector('input.oi-secret') === input && input.value === SECRET.slice(0, 4), 'typed text survives a live update');
  input.value = SECRET;
  if (PHASE === 'phone') { document.querySelector('.oi-banner')?.scrollIntoView(); }
  window.__shot = 'cards'; await tick(250);
  return JSON.stringify({ out, stage: 'shot1' });
})
"""

TEST2 = r"""
(async (SECRET, PHASE) => {
  const out = []; const ok = (c, m) => out.push((c ? 'ok   ' : 'FAIL ') + `[${PHASE}] ` + m);
  const tick = (ms = 60) => new Promise(r => setTimeout(r, ms));
  const oi = await import('/assets/js/owner_input.js');
  const app = await import('/assets/js/app.js');
  const host = [...document.body.children].find(n => n.querySelector && n.querySelector('.chat'));
  const footer = host.querySelector('.composer-wrap');
  const cards = () => [...footer.querySelectorAll('.oi-card')];
  const posts = []; const opened = []; const copied = [];
  const prevFetch = window.fetch;
  window.fetch = async (url, init) => { if (String(url) === '/api/owner-input/respond') { posts.push({ headers: init.headers, body: JSON.parse(init.body) }); return new Response('{"ok":true}', { status: 200, headers: { 'Content-Type': 'application/json' } }); } return prevFetch(url, init); };
  window.open = (...a) => { opened.push(a); return null; };
  Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (t) => { copied.push(t); } }, configurable: true });
  const S = oi._state;
  const sc = cards().find(c => c.classList.contains('oi-secret'));
  const input = sc.querySelector('input.oi-secret');
  ok(input.value === SECRET, 'secret typed');
  sc.querySelector('.oi-submit').click();
  await tick(150);
  const p = posts.at(-1);
  ok(!!p && p.body.action === 'secret' && p.body.secret === SECRET && p.body.profile === 'juliet' && p.body.id === 'sec_aaaaaaaaaaaaaaaaaaaaaaaa', 'Submit POSTs the value once, tied to the request id and profile');
  ok(p && p.headers['X-HAM-Request'] === '1', 'POST carries X-HAM-Request');
  ok(input.value === '' && input.type === 'password', 'field wiped right after submit');
  // the server removes it from the snapshot
  const now = Date.now() / 1000;
  const remaining = S.pending.filter(r => r.kind !== 'secret' || r.profile !== 'juliet');
  oi.apply({ pending: remaining, recent: [{ id: 'sec_aaaaaaaaaaaaaaaaaaaaaaaa', profile: 'juliet', label_profile: 'Juliet', kind: 'secret', label: 'SSH password for user@192.0.2.10', status: 'answered', finished: now }], terminal_url: S.terminalUrl, now });
  await tick(60);
  ok(!cards().some(c => c.classList.contains('oi-secret')), 'answered card disappears');
  const leak = [document.documentElement.outerHTML, document.title, JSON.stringify(localStorage), JSON.stringify(sessionStorage), JSON.stringify(S)].some(t => t.includes(SECRET));
  ok(!leak, 'value is nowhere in DOM, title, storage or module state');

  // terminal card
  const tc = cards().find(c => c.classList.contains('oi-terminal'));
  ok(!!tc && tc.querySelector('.oi-cmd').textContent === 'ssh-copy-id -i ~/.ssh/id_ed25519.pub user@192.0.2.10', 'terminal card shows the exact command');
  ok(/Number of key\(s\) added/.test(tc.textContent), 'watch-for hint shown');
  tc.querySelector('.oi-run').click();
  await tick(100);
  ok(opened.length === 1 && opened[0][0] === 'https://terminal.example.com/' && /noopener/.test(opened[0][2] || ''), 'Run in terminal opens the gated web terminal (noopener): ' + JSON.stringify(opened[0]));
  ok(copied.includes('ssh-copy-id -i ~/.ssh/id_ed25519.pub user@192.0.2.10'), 'and copies the command');
  tc.querySelector('.oi-share').open = true;
  tc.querySelector('.oi-output').value = 'Number of key(s) added: 1';
  tc.querySelector('.oi-done').click();
  await tick(150);
  ok(posts.at(-1)?.body.action === 'done' && posts.at(-1).body.ok === true && posts.at(-1).body.output === 'Number of key(s) added: 1', 'Done posts ok + shared output');

  // cancel on another secret, yes/no on a confirm
  oi.apply({ pending: [{ id: 'sec_dddddddddddddddddddddddd', profile: 'juliet', label_profile: 'Juliet', kind: 'secret', label: 'sudo password', purpose: '', command: '', watch_for: '', created: now, expires: now + 200, status: 'pending' },
                       { id: 'cf_eeeeeeeeeeeeeeeeeeeeeeee', profile: 'juliet', label_profile: 'Juliet', kind: 'confirm', label: 'Reboot the server now?', purpose: '', command: '', watch_for: '', created: now, expires: now + 200, status: 'pending' },
                       { id: 'ex_ffffffffffffffffffffffff', profile: 'juliet', label_profile: 'Juliet', kind: 'secret', label: 'about to expire', purpose: '', command: '', watch_for: '', created: now, expires: now + 1.2, status: 'pending' }],
            recent: [], terminal_url: S.terminalUrl, now });
  await tick(60);
  const c2 = cards().find(c => c.dataset.id === 'sec_dddddddddddddddddddddddd');
  c2.querySelector('input.oi-secret').value = 'never-sent';
  c2.querySelector('.oi-cancel').click();
  await tick(120);
  ok(posts.at(-1)?.body.action === 'cancel' && !('secret' in posts.at(-1).body) && c2.querySelector('input.oi-secret').value === '', 'Cancel posts cancel without the value and wipes the field');
  cards().find(c => c.dataset.id === 'cf_eeeeeeeeeeeeeeeeeeeeeeee').querySelector('.oi-no').click();
  await tick(120);
  ok(posts.at(-1)?.body.action === 'confirm' && posts.at(-1).body.answer === false, 'No posts answer=false');
  // an approval: the exact action in full, Approve and Deny, one tap, and in another agent's chat it is on the banner
  const longText = 'POST /messages\n' + 'To 555-0100: ready\n'.repeat(60) + 'LAST LINE';
  const appr = (profile, label_profile, id) => ({ id, profile, label_profile, kind: 'confirm', approval: true, label: 'Send a message to one person', purpose: longText, command: '', watch_for: '', created: now, expires: now + 200, status: 'pending' });
  const kept = S.pending;
  oi.apply({ pending: [...kept, appr('juliet', 'Juliet', 'ap_gggggggggggggggggggggggg'), appr('bravo', 'Bravo', 'ap_hhhhhhhhhhhhhhhhhhhhhhhh')], recent: [], terminal_url: S.terminalUrl, now });
  await tick(60);
  ok(/Bravo needs you: Send a message to one person/.test(document.querySelector('.oi-banner')?.textContent || ''), 'an approval of another agent is announced on any page');
  const ap = cards().find(c => c.dataset.id === 'ap_gggggggggggggggggggggggg');
  const box = ap.querySelector('.oi-action');
  ok(box.textContent === longText && getComputedStyle(box).overflowY === 'auto' && box.clientHeight < innerHeight * .4, 'the whole action is there and scrolls');
  ok(ap.querySelector('.oi-yes').textContent === 'Approve' && ap.querySelector('.oi-no').textContent === 'Deny', 'Approve and Deny');
  ap.querySelector('.oi-yes').click();
  await tick(120);
  ok(posts.at(-1).body.id === ap.dataset.id && posts.at(-1).body.action === 'confirm' && posts.at(-1).body.answer === true, 'one tap approves exactly this one');
  ok(ap.querySelector('.oi-yes').disabled, 'and cannot be tapped twice');
  oi.apply({ pending: kept, recent: [], terminal_url: S.terminalUrl, now });
  await tick(2300);
  const ex = cards().find(c => c.dataset.id === 'ex_ffffffffffffffffffffffff');
  ok(ex.classList.contains('oi-expired') && ex.querySelector('input.oi-secret').disabled && ex.querySelector('.oi-left').textContent === 'expired', 'countdown reaches expired and disables the card');

  // top-bar pill + dialog listing everything (no values in Recent)
  app.renderTop();
  const pill = document.querySelector('#topbar .oi-pill');
  ok(!!pill && pill.textContent.includes('3'), 'top-bar pill shows the count');
  pill.click(); await tick(80);
  const dlg = document.querySelector('.oi-dialog');
  ok(!!dlg && dlg.querySelectorAll('.oi-card').length === 3, 'pill opens the request dialog with all cards');
  dlg.querySelector('.dh .icon-btn').click(); await tick(40);
  ok(!document.querySelector('.oi-dialog'), 'dialog closes');
  ok(document.title.startsWith('(3)'), 'page title shows the waiting count');
  ok(!document.documentElement.outerHTML.includes(SECRET), 'still no value anywhere in the page');
  return JSON.stringify({ out });
})
"""

LAYOUT = r"""
(() => {
  const vw = innerWidth; const bad = [];
  for (const n of document.querySelectorAll('.oi-card, .oi-banner, .oi-card .btn, .oi-card input')) {
    const r = n.getBoundingClientRect();
    if (r.width && (r.left < -1 || r.right > vw + 1)) bad.push(n.className + ' ' + Math.round(r.left) + '..' + Math.round(r.right));
  }
  const inp = document.querySelector('.oi-card input.oi-secret');
  const fs = inp ? parseFloat(getComputedStyle(inp).fontSize) : 0;
  return JSON.stringify({ vw, bad, fs });
})()
"""


async def main():
    wport = random.randint(20000, 40000)
    web = subprocess.Popen([sys.executable, "-m", "http.server", str(wport), "--bind", "127.0.0.1", "--directory", str(WEB)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    failed = False
    try:
        for phase, (w, h, mobile) in {"desktop": (1280, 900, False), "phone": (412, 915, True)}.items():
            port = random.randint(40001, 60000)
            proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={port}",
                                     "--remote-debugging-address=127.0.0.1", f"--user-data-dir={tempfile.mkdtemp(prefix='ham-oi-')}", "about:blank"],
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

                    async def run(expr):
                        r = await cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
                        if "exceptionDetails" in r:
                            print(json.dumps(r["exceptionDetails"], indent=1)[:3000]); sys.exit(1)
                        return json.loads(r["result"]["value"])

                    async def shot(name):
                        if SHOTS:
                            SHOTS.mkdir(parents=True, exist_ok=True)
                            r = await cmd("Page.captureScreenshot", format="png")
                            (SHOTS / f"owner-input-{phase}-{name}.png").write_bytes(base64.b64decode(r["data"]))

                    await cmd("Page.enable")
                    await cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1 if not mobile else 2, mobile=mobile)
                    await cmd("Page.navigate", url=f"http://127.0.0.1:{wport}/#/settings"); await asyncio.sleep(2)
                    args = f"({json.dumps(SECRET)}, {json.dumps(phase)})"
                    r1 = await run(TEST.strip() + args)
                    lay = await run(LAYOUT)
                    await shot("cards")
                    r2 = await run(TEST2.strip() + args)
                    await shot("after")
                    lines = r1["out"] + r2["out"]
                    lines.append(("ok   " if not lay["bad"] else "FAIL ") + f"[{phase}] cards fit the {lay['vw']}px viewport {lay['bad'] or ''}")
                    if mobile:
                        lines.append(("ok   " if lay["fs"] >= 16 else "FAIL ") + f"[{phase}] secret field font {lay['fs']}px (no zoom on focus)")
                    print("\n".join(lines))
                    failed |= any(l.startswith("FAIL") for l in lines)
            finally:
                proc.terminate()
    finally:
        web.terminate()
    sys.exit(1 if failed else 0)

asyncio.run(main())
