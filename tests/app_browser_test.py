"""Headless-Chrome walk through the whole app on a throwaway instance: first-run setup, Settings, Home, Live calls started
from Home, the Live page and the chat list, every page on a phone, sign-out and sign-in.

The real server runs in this process with a throwaway Hermes home (a real state.db with one chat app conversation), a
scripted gateway and a fake Fish Audio. Nothing reaches an agent, a chat app or the internet.

Usage: tests/run.sh --browser, or .venv/bin/python tests/app_browser_test.py [--shots DIR]   (exit 1 on failure)"""
import asyncio
import base64
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="ham-app-"))
SHOTS = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
HOME = TMP / "hermes"
os.environ.update(HAM_HERMES_HOME=str(HOME), HAM_DATA_DIR=str(TMP / "data"), HAM_CLAUDE_DIR=str(TMP / "claude"), HAM_HOST="127.0.0.1",
                  HAM_BACKUP_DIR=str(TMP / "backups"), HAM_TAILSCALE="0", HAM_TIMEZONE="UTC")
os.environ.pop("HAM_OWNER_INPUT_DIR", None)
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

from server import app as appmod, auth, live  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402

PW = "correct horse battery"
KEY = "canary-key-" + "7" * 20
SPEECH = (ROOT / "tests/fixtures/speech_short.wav").read_bytes()  # a synthetic voice (Piper)
FAKE_MIC = """
(() => {
  const b64 = '%s';
  window.__violations = []; document.addEventListener('securitypolicyviolation', e => window.__violations.push(e.violatedDirective + ' ' + e.blockedURI));
  if (!navigator.mediaDevices) return; // about:blank
  navigator.mediaDevices.getUserMedia = async (c) => {
    window.__micConstraints = c.audio;
    const ctx = new AudioContext(), dest = ctx.createMediaStreamDestination();
    const n = ctx.createBuffer(1, ctx.sampleRate * 2, ctx.sampleRate), d = n.getChannelData(0); for (let i = 0; i < d.length; i++) d[i] = (Math.random() - .5) * .002;
    const noise = ctx.createBufferSource(); noise.buffer = n; noise.loop = true; noise.connect(dest); noise.start();
    const wav = await ctx.decodeAudioData(Uint8Array.from(atob(b64), c => c.charCodeAt(0)).buffer);
    window.__say = (secs) => { const s = ctx.createBufferSource(); s.buffer = wav; s.connect(dest); s.start(0, 0, secs || wav.duration); return secs || wav.duration; };
    window.__micTrack = dest.stream.getAudioTracks()[0];
    return dest.stream;
  };
})();
""" % base64.b64encode(SPEECH).decode()

PROBE = r"""(() => {
  const nav = document.getElementById('bottomnav');
  if (!nav) return {ok: false, why: 'no #bottomnav'};
  const cs = getComputedStyle(nav), r = nav.getBoundingClientRect();
  const vh = (window.visualViewport ? visualViewport.height : innerHeight), vw = innerWidth;
  const out = {display: cs.display, visibility: cs.visibility, top: Math.round(r.top), bottom: Math.round(r.bottom), height: Math.round(r.height), vh: Math.round(vh),
    docScroll: Math.round(document.scrollingElement.scrollTop), bodyScroll: document.body.scrollTop, appScroll: document.getElementById('app').scrollTop,
    buttons: 0, covered: []};
  const btns = [...nav.querySelectorAll('button')];
  out.buttons = btns.length;
  for (const b of btns) {
    const br = b.getBoundingClientRect();
    const x = br.left + br.width / 2, y = br.top + br.height / 2;
    const hit = document.elementFromPoint(x, y);
    if (!hit || !nav.contains(hit)) out.covered.push((b.getAttribute('aria-label') || '?') + ' <- ' + (hit ? (hit.className || hit.tagName) : 'nothing'));
  }
  const why = [];
  if (cs.display === 'none' || cs.visibility === 'hidden') why.push('hidden');
  if (r.height < 40) why.push('too short');
  if (r.bottom > vh + 1 || r.top < 0) why.push('outside the viewport');
  if (btns.length !== 5) why.push('missing buttons');
  if (out.covered.length) why.push('covered');
  if (out.docScroll || out.bodyScroll || out.appScroll) why.push('page scrolled');
  // the visible pane must not be taller than its grid cell (its content scrolls inside a child scroller)
  for (const id of ['listcol', 'main']) {
    const p = document.getElementById(id);
    if (p && p.offsetParent && p.scrollHeight > p.clientHeight + 2) { why.push(id + ' content clipped'); out[id + 'Overflow'] = p.scrollHeight - p.clientHeight; }
  }
  out.ok = !why.length; out.why = why.join(', ');
  return out;
})()"""



def db(profile, sessions=(), routes=()):
    d = HOME if profile == "default" else HOME / "profiles" / profile
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "state.db")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, source TEXT, chat_type TEXT, session_key TEXT, parent_session_id TEXT, title TEXT,
            message_count INTEGER, started_at REAL, ended_at REAL, last_activity_at REAL, hidden INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL, tool_calls TEXT,
            tool_name TEXT, tool_call_id TEXT, display_kind TEXT, display_metadata TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS gateway_routing (scope TEXT, session_key TEXT, entry_json TEXT, updated_at REAL);""")
    now = time.time()
    for sid, source, title in sessions:
        con.execute("INSERT INTO sessions VALUES (?,?,?,?,NULL,?,1,?,NULL,?,0)", (sid, source, "dm" if source == "telegram" else None, None, title, now - 90, now - 60))
        con.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES (?, 'user', 'hello', ?)", (sid, now - 60))
    for key, sid in routes:
        con.execute("INSERT INTO gateway_routing VALUES ('', ?, ?, ?)", (key, json.dumps({"session_id": sid}), now))
    con.commit()
    con.close()


class Bridge(GatewayBridge):
    def __init__(self):
        super().__init__()
        self.connected, self.calls = True, []

    def start(self):
        pass

    async def stop(self):
        pass

    async def call(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method == "session.create":
            db(params["profile"], [("new_1", "gui", "New talk")])
            return {"session_id": "new_1"}
        if method == "session.resume":
            return {"session_id": params["session_id"], "subscription_id": "sub", "execution_generation": 1, "running": False}
        return {"admission_id": "a1", "status": "accepted"} if method == "prompt.submit" else {}

    async def rest(self, method, path, *, body=None, **kw):
        self.calls.append((path, body))
        return {"transcript": "How are you?"} if path.endswith("transcribe") and len(body["data_url"]) > 16000 else {}


failed = 0


def ok(cond, msg):
    global failed
    failed += not cond
    print(("ok   " if cond else "FAIL ") + msg, flush=True)


async def main():
    db("default", [("old_1", "cli", "An older talk")], [("agent:helper:telegram:dm:1", "tele_1")])
    db("helper", [("tele_1", "telegram", "Helper chat")])
    (TMP / "claude").mkdir()

    async def tts(request):
        await request.read()
        good = request.headers.get("Authorization") == f"Bearer {KEY}"
        return web.Response(body=b"\1\0" * 24000, status=200 if good else 401)

    async def models(request):
        return web.json_response({"items": [{"_id": "c" * 32, "title": "Calm voice", "languages": ["en"]}]})
    fish = web.Application()
    fish.router.add_post("/v1/tts", tts)
    fish.router.add_get("/model", models)
    r1 = web.AppRunner(fish)
    await r1.setup()
    site = web.TCPSite(r1, "127.0.0.1", 0)
    await site.start()
    live.FISH_API = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    live.FISH_URL = live.FISH_API + "/v1/tts"

    appmod.GatewayBridge = Bridge
    port, dport = random.randint(20000, 40000), random.randint(40001, 60000)
    base = f"http://127.0.0.1:{port}"
    app = appmod.make_app(port)
    bridge = app["bridge"]
    r2 = web.AppRunner(app)
    await r2.setup()
    await web.TCPSite(r2, "127.0.0.1", port).start()
    chrome = next((c for c in ("google-chrome", "chromium", "chromium-browser", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
                   if subprocess.run(["which", c], capture_output=True).returncode == 0), "google-chrome")
    proc = subprocess.Popen([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--remote-debugging-port={dport}",
                             f"--user-data-dir={TMP / 'chrome'}", "--autoplay-policy=document-user-activation-required", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    demo = subprocess.Popen([sys.executable, str(ROOT / "tests" / "demo_server.py"), str(port + 1)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(60):
                try:
                    page = next(x for x in await (await s.get(f"http://127.0.0.1:{dport}/json")).json() if x.get("type") == "page")
                    break
                except Exception:  # noqa: BLE001
                    await asyncio.sleep(0.2)
            ws = await s.ws_connect(page["webSocketDebuggerUrl"], max_msg_size=0)
            waiting, problems, n = {}, [], [0]

            async def reader():
                async for m in ws:
                    d = json.loads(m.data)
                    if d.get("id") in waiting:
                        waiting.pop(d["id"]).set_result(d.get("result") or d)
                    elif d.get("method") == "Runtime.exceptionThrown":
                        problems.append(json.dumps(d["params"]["exceptionDetails"])[:500])
            task = asyncio.create_task(reader())

            async def cmd(method, **params):
                n[0] += 1
                fut = waiting[n[0]] = asyncio.get_running_loop().create_future()
                await ws.send_json({"id": n[0], "method": method, "params": params})
                return await asyncio.wait_for(fut, 20)

            async def js(expr):
                r = await cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
                if "exceptionDetails" in r:
                    raise RuntimeError(json.dumps(r["exceptionDetails"])[:600])
                return r["result"].get("value")

            async def until(expr, secs=8.0):
                end = time.monotonic() + secs
                while time.monotonic() < end:
                    try:
                        if (await js(expr) if isinstance(expr, str) else expr()):
                            return True
                    except RuntimeError:
                        pass  # the page is changing
                    await asyncio.sleep(0.05)
                return False

            async def click(sel):
                x, y = json.loads(await js(f"(() => {{ const e = document.querySelector({json.dumps(sel)}); e.scrollIntoView({{block: 'center'}}); const r = e.getBoundingClientRect(); return JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]); }})()"))
                for typ in ("mousePressed", "mouseReleased"):
                    await cmd("Input.dispatchMouseEvent", type=typ, x=x, y=y, button="left", clickCount=1)

            async def type_in(sel, text):
                await js(f"document.querySelector({json.dumps(sel)}).focus()")
                await cmd("Input.insertText", text=text)

            async def size(w, h):
                await cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=2 if w < 600 else 1, mobile=w < 600)

            async def shot(name):
                if SHOTS:
                    SHOTS.mkdir(parents=True, exist_ok=True)
                    (SHOTS / f"{name}.png").write_bytes(base64.b64decode((await cmd("Page.captureScreenshot", format="png"))["data"]))

            async def talk(sel, sid, what):
                """Tap a Talk button, say something, check that it lands in *sid*, hang up."""
                bridge.calls.clear()
                await click(sel)
                listening = await until("window.__hamLive?.state()?.state === 'listening'", 10)
                ok(listening, f"{what}: one tap opens the call")
                if not listening:
                    await shot("failed-call")
                    return
                await asyncio.sleep(0.8)
                await js("window.__say()")
                ok(await until(lambda: any(m == "prompt.submit" and p["session_id"] == sid for m, p in bridge.calls), 10), f"{what}: the words go into the right conversation")
                await click(".lc-end")
                await until("!document.querySelector('.live-call')", 3)

            await cmd("Page.enable")
            await cmd("Runtime.enable")
            await cmd("Page.addScriptToEvaluateOnNewDocument", source=FAKE_MIC)
            await size(1280, 900)

            # ---- first run
            await cmd("Page.navigate", url=base + "/")
            ok(await until("location.pathname === '/login' && !document.getElementById('code-field').hidden"), "a new install asks for the setup code")
            await cmd("Page.navigate", url="about:blank")
            await cmd("Page.navigate", url=f"{base}/login#setup={auth.setup_code()}")
            ok(await until("location.hash === '' && !document.getElementById('again-field').hidden && document.getElementById('code-field').hidden"), "the setup link fills it in and leaves the address bar")
            await shot("setup")
            await type_in("#password", PW)
            await type_in("#again", PW)
            await click("#go")
            ok(await until("location.hash === '#/settings' && !!document.querySelector('[aria-label=\"Fish Audio API key\"]')", 10), "after that Settings opens")

            # ---- settings
            await js("(() => { const i = document.querySelector('[aria-label=\"Assistant name\"]'); i.value = ''; })()")
            await type_in("[aria-label='Assistant name']", "Robin")
            await js("document.querySelector('[aria-label=\"Assistant name\"]').nextElementSibling.click()")
            ok(await until("document.title === 'Robin'"), "the assistant name changes everywhere")
            await asyncio.sleep(0.5)
            await type_in("[aria-label='Fish Audio API key']", KEY)
            await js("[...document.querySelectorAll('#voice button')].find(b => b.textContent === 'Save and test').click()")
            ok(await until("/^Works/.test(document.getElementById('fish-msg').textContent)"), "a pasted Fish Audio key is stored and tested")

            # ---- moving conversations, with the server's answers played (the run itself: tests/test_move_run.py)
            await js("""(() => { const real = window.fetch; window.realFetch = real; window.moveSent = [];
              const moves = { supported: true, reason: null, job: null, agents: [{ id: 'default', label: 'Robin', apps: [{ id: 'signal', label: 'Signal' }], moved: null }] };
              window.fetch = (u, o) => { const url = String(u); if (!url.includes('/api/platform-move')) return real(u, o);
                let out = moves;
                if (url.endsWith('/plan')) out = { working: null, agents: [{ id: 'default', label: 'Robin', blocker: null, conversations: 1, messages: 3, jobs: ['Morning note'], mentions: ['Morning note'], env_lines: 4 }] };
                if (url.endsWith('/start')) { window.moveSent.push(JSON.parse(o.body)); out = { ...moves, job: { action: 'move', state: 'done', step: 'Done' } }; moves.job = out.job; }
                return Promise.resolve(new Response(JSON.stringify(out), { headers: { 'Content-Type': 'application/json' } })); };
              location.hash = '#/'; setTimeout(() => { location.hash = '#/settings'; }, 100); })()""")
            box = "document.querySelector('#move input[type=checkbox]')"
            ok(await until(f"!!{box}", 10), "Settings offers to move conversations")
            press = "[...document.querySelectorAll('{0} button')].find(b => b.textContent === '{1}').click()"
            await js(f"{box}.click()")
            await js(press.format("#move", "Show what would change"))
            ok(await until("/still mention Signal/.test(document.getElementById('move').textContent)") and await js("window.moveSent.length === 0"),
               "the plan is shown and nothing is started yet")
            await js("document.getElementById('move').scrollIntoView()")
            await shot("settings-move")
            await js(press.format("#move", "Move now"))
            ok(await until("[...document.querySelectorAll('button')].some(b => b.textContent === 'Move')"), "it asks first")
            await js("[...document.querySelectorAll('button')].find(b => b.textContent === 'Move').click()")
            ok(await until("/Move done/.test(document.getElementById('move').textContent)")
               and await js("JSON.stringify(window.moveSent) === JSON.stringify([{ action: 'move', source: 'signal', agents: ['default'], confirm: true }])"),
               "a yes starts it")
            await js("window.fetch = window.realFetch")
            ok(not await js(f"document.documentElement.outerHTML.includes('{KEY}') || [...document.querySelectorAll('input')].some(i => i.value.includes('canary'))"), "and never shown again")
            ok((TMP / "data/secrets/fish_api_key").stat().st_mode & 0o777 == 0o600, "the key file is private")
            await js("document.querySelector('#voice [aria-label=\"Search Fish Audio voices\"]').focus()")
            ok(await until("[...document.querySelectorAll('#voice .set-voices button')].some(b => /Calm voice/.test(b.textContent))"), "voices can be searched")
            await js("[...document.querySelectorAll('#voice .set-voices button')].find(b => /Calm voice/.test(b.textContent)).click()")
            ok(await until("/c{32}/.test(document.getElementById('voice').textContent)"), "and chosen")
            ok(await until(lambda: sum(m == "/api/config" and p["config"].get("tts", {}).get("provider") == "ham" for m, p in bridge.calls) == 2), "Hermes gets the voice too, for both agents")
            ok(await until("/Where it is used/.test(document.getElementById('voice').textContent) && /chat app/.test(document.getElementById('voice').textContent)"), "and the page says that it counts everywhere")
            await js("(() => { const s = document.querySelector('[aria-label=\"Speech to text model\"]'); s.value = 'small'; s.dispatchEvent(new Event('change')); })()")
            ok(await until(lambda: sum(m == "/api/config" and p["config"].get("stt", {}).get("local", {}).get("model") == "small" for m, p in bridge.calls) == 2), "the speech-to-text model is saved in Hermes for both agents")
            await asyncio.sleep(0.4)
            await shot("settings")

            # ---- the key for iPhone notifications, one made for this test
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric import ec
            pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
            push_row = "document.querySelector('[aria-label=\"Key file for iPhone notifications\"]').closest('.set-row')"

            async def give(name, text):
                await js(f"(() => {{ const t = new DataTransfer(); t.items.add(new File([{json.dumps(text)}], '{name}')); const i = {push_row}.querySelector('input[type=file]');"
                         " i.files = t.files; i.dispatchEvent(new Event('change')); })()")
            save_key = f"[...{push_row}.querySelectorAll('button')].find(b => b.textContent === 'Save')"
            await give("AuthKey_ABCDE12345.p8", pem)
            ok(await until(f"/straight from Apple/.test({push_row}.textContent) && !!{save_key}.offsetParent"), "a key file from Apple asks for three values")
            await type_in("[aria-label='Team ID']", "TEAM123456")
            await type_in("[aria-label='Bundle ID']", "com.example.app")
            await js(f"{push_row}.scrollIntoView({{ block: 'center' }})")
            await shot("settings-iphone-fields")
            await js(f"{save_key}.click()")
            ok(await until(f"/installed for the app com.example.app/.test({push_row}.textContent)"), "and is installed")
            await js(f"[...{push_row}.querySelectorAll('button')].find(b => b.textContent === 'Remove').click()")
            await until("!!document.querySelector('dialog, .modal, [role=dialog]')")
            await js("[...document.querySelectorAll('button')].filter(b => b.textContent === 'Remove').pop().click()")
            ok(await until(f"/Choose the key file/.test({push_row}.textContent)") and not (TMP / "data/secrets/apns.json").exists(), "Remove takes it away")
            await give("photo.jpg", "nothing")
            ok(await until(f"/not a key file/.test({push_row}.textContent) && !{save_key}.offsetParent"), "another file is refused")
            await give("family.json", json.dumps({"key_id": "ABCDE12345", "team_id": "TEAM123456", "app": "com.example.app", "key": pem}))
            await until(f"!!{save_key}.offsetParent")
            await js(f"{save_key}.click()")
            ok(await until(f"/installed for the app com.example.app/.test({push_row}.textContent) && !{save_key}.offsetParent"), "a ready key file is installed with one Save")
            ok((TMP / "data/secrets/apns.json").stat().st_mode & 0o777 == 0o600, "with mode 600")
            ok(not await js(f"document.documentElement.outerHTML.includes('{pem.splitlines()[1]}')"), "and the page does not show the key")
            await js(f"{push_row}.scrollIntoView({{ block: 'center' }})")
            await asyncio.sleep(0.4)
            await shot("settings-iphone")

            # ---- home and calls
            await js("location.hash = '#/home'")
            ok(await until("document.querySelectorAll('.talk-hero .talk-btn').length === 2"), "Home has a Talk button for every agent")
            ok(await js("document.querySelector('.talk-hero').getBoundingClientRect().bottom < innerHeight / 2 + 150"), "at the top of the page")
            ok(await js("!!document.querySelector('#rail .live-nav')"), "Live call is in the main navigation")
            await asyncio.sleep(0.5)
            await shot("home")
            await talk(".talk-hero [data-talk=helper]", "tele_1", "Home, agent with a chat app")
            await js("location.hash = '#/home'")
            await until("!!document.querySelector('.talk-hero')")
            await talk(".talk-hero [data-talk=default]", "new_1", "Home, agent without any conversation")
            await js("location.hash = '#/chats'")
            await until("!!document.querySelector('.agent-card .talk-btn')")
            await shot("chats")
            await talk(".agent-card [data-talk=default]", "new_1", "Chat list (the same conversation again)")

            # ---- a picture for an agent, and a second server
            await js("location.hash = '#/settings'")
            await until("!!document.querySelector('[aria-label=\"Picture of helper\"]')")
            await js("""(async () => {
                const c = document.createElement('canvas'); c.width = 900; c.height = 600; const g = c.getContext('2d'); g.fillStyle = '#2a7'; g.fillRect(0, 0, 900, 600); g.fillStyle = '#fd5'; g.fillRect(300, 150, 300, 300);
                const t = new DataTransfer(); t.items.add(new File([await new Promise(r => c.toBlob(r, 'image/jpeg'))], 'me.jpg', { type: 'image/jpeg' }));
                const i = document.querySelector('[aria-label="Picture of helper"]'); i.files = t.files; i.dispatchEvent(new Event('change')); })()""")
            ok(await until("[...document.querySelectorAll('.set-agent .avatar img')].some(i => i.naturalWidth === 512 && i.naturalHeight === 512)"), "a picture is cut square, stored and shown")
            code = (await asyncio.to_thread(demo.stdout.readline)).split()[-1]
            far = f"http://127.0.0.1:{port + 1}"
            async with s.post(far + "/api/setup", json={"code": code, "password": PW}, headers={"Origin": far, "X-HAM-Request": "1"}) as r:
                ok(r.status == 200, "a second server is set up")
            press = "[...document.querySelectorAll('#servers button')].find(b => b.textContent === '%s').click()"
            await type_in("#servers [aria-label='Address of the other server']", far)
            await js(press % "Connect")
            ok(await until("!!document.querySelector('#servers [aria-label=Password]')"), "it can be added in Settings: first the address, then its password")
            await js("document.querySelector('#servers [aria-label=Name]').value = ''")
            await type_in("#servers [aria-label=Name]", "Cabin")
            await type_in("#servers [aria-label=Password]", PW)
            await js(press % "Add")
            ok(await until("/Cabin/.test(document.querySelector('#servers [data-server]')?.textContent) && /connected · 3 agents/.test(document.querySelector('#servers [data-server]').textContent)", 15), "and is listed as connected")
            await js("document.getElementById('servers').scrollIntoView()")
            await shot("servers")
            await js("location.hash = '#/home'")
            ok(await until("document.querySelectorAll('.talk-hero .talk-btn').length === 5"), "Home shows the agents of both servers")
            ok(await until("!!document.querySelector('.talk-hero .avatar img')"), "with the picture")
            await shot("home-two-servers")
            await click(".talk-hero a.who[href*='~nova']")
            ok(await until("/~nova/.test(location.hash) && /practise Spanish/.test(document.querySelector('.thread')?.textContent)"), "a conversation of the other server opens")
            ok(await until("!!document.querySelector('.composer textarea') && !document.querySelector('.composer textarea').disabled"), "and can be written to")
            await type_in(".composer textarea", "Hello over there")
            await cmd("Input.dispatchKeyEvent", type="keyDown", key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r")
            await cmd("Input.dispatchKeyEvent", type="keyUp", key="Enter", code="Enter", windowsVirtualKeyCode=13)
            ok(await until("/Hello over there/.test(document.querySelector('.thread').textContent) && /Basil and mint/.test(document.querySelector('.thread').textContent)", 15), "and answers")
            await shot("chat-other-server")
            for route in ("cron", "caps", "manage"):
                await js(f"location.hash = '#/{route}'")
                ok(await until("/Nova/.test(document.getElementById('listcol').textContent + document.getElementById('main').textContent)"), f"#/{route} includes the other server")
            demo.kill()
            demo.wait()
            await js("location.hash = '#/home'")
            ok(await until("/Cabin is not connected/.test(document.querySelector('.talk-hero')?.textContent)", 15), "when it is switched off, Home says so")
            await js("location.hash = '#/chats/helper'")
            ok(await until("!!document.querySelector('.composer textarea') && !document.querySelector('.composer textarea').disabled"), "and our own agents go on")

            # ---- phone
            await size(390, 844)
            await js("location.hash = '#/home'")
            await until("!!document.querySelector('.talk-hero')")
            await asyncio.sleep(0.4)
            await shot("home-phone")
            await click("#bottomnav .live-nav")
            ok(await until("location.hash === '#/live' && !!document.querySelector('.talk-hero')"), "phone: Live call is in the bottom bar")
            await shot("live-phone")
            await talk(".talk-hero [data-talk=helper]", "tele_1", "phone, Live page")
            for w, h in ((390, 844), (360, 640), (390, 420)):
                await size(w, h)
                for route in ("home", "live", "chats", "chats/helper", "cron", "cron/system", "caps", "manage", "claude", "agentline", "settings"):
                    await js(f"location.hash = '#/{route}'")
                    await asyncio.sleep(0.5)
                    await js("(() => { for (const e of document.querySelectorAll('.list-body, .thread, .pane-body, .main')) e.scrollTop = e.scrollHeight; })()")
                    res = await js(PROBE)
                    wide = await js("document.documentElement.scrollWidth > innerWidth || [...document.querySelectorAll('.pane-body, .list-body')].some(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1)")
                    ok(res["ok"] and not wide, f"{w}x{h} #/{route}: bottom bar visible, nothing too wide {'' if res['ok'] else res} {'WIDE' if wide else ''}")
                    if h == 844:
                        await shot("phone-" + route.replace("/", "-"))

            # ---- sign out and in
            await size(1280, 900)
            await js("location.hash = '#/settings'")
            await until("[...document.querySelectorAll('button')].some(b => b.textContent === 'Sign out here')")
            await js("[...document.querySelectorAll('button')].find(b => b.textContent === 'Sign out here').click()")
            ok(await until("location.pathname === '/login' && !document.getElementById('field').hidden"), "signing out")
            await type_in("#password", "wrong password")
            await click("#go")
            ok(await until("/Wrong/.test(document.getElementById('error').textContent)"), "a wrong password is refused")
            await type_in("#password", PW)
            await click("#go")
            ok(await until("location.pathname === '/' && !!document.querySelector('.talk-hero')", 10), "signing in lands on Home")
            ok(not problems, f"no script errors {problems[:2]}")
            ok(await js("window.__violations.length") == 0, "nothing blocked by the content security policy")
            task.cancel()
    finally:
        demo.kill()
        proc.terminate()
        await r2.cleanup()
        await r1.cleanup()
    print("FAILED" if failed else "all passed", failed or "")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
