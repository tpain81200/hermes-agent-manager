"""Headless-Chrome test of Live talk mode, offline, with a fake microphone.

The REAL app (server/app.py: guard, CSP, /ws, live routes, bridge event path) runs in this process on a random loopback
port with a scripted gateway, a scripted store and a fake Fish server. No gateway, agent, Signal or internet is
contacted. The microphone is a generated stream that plays a recorded sentence on demand; a last short run uses Chrome's
own fake capture device. Real speakers, echo cancellation, a real microphone and a real phone are NOT covered.

Usage: .venv/bin/python tests/live_call_browser_test.py [--shots DIR] [--piper]   (exit 1 on failure)
  --piper  speak with the real local Piper instead of the fake Fish server"""
import asyncio
import base64
import io
import json
import math
import os
import random
import struct
import subprocess
import sys
import tempfile
import time
import warnings
import wave
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="ham-live-"))
REAL_PIPER = "--piper" in sys.argv
SHOTS = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
AGENTS = ["juliet", "bravo", "tango", "delta"]
if not REAL_PIPER:
    os.environ["HAM_HERMES_HOME"] = str(TMP / "hermes")
    os.environ["HAM_DATA_DIR"] = str(TMP / "data")
    for p in AGENTS:
        (TMP / "hermes/profiles" / p).mkdir(parents=True)
os.environ.update(HAM_OWNER_INPUT_DIR=str(TMP / "oi"), HAM_CLAUDE_DIR=str(TMP / "claude"), HAM_HOST="127.0.0.1", HAM_TAILSCALE="0")
sys.path.insert(0, str(ROOT))

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

from server import app as appmod, auth, live, settings as app_settings  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402

SPEECH = (ROOT / "tests/fixtures/speech_short.wav").read_bytes()  # a synthetic voice (Piper)
SPEECH_S = (len(SPEECH) - 44) / 32000

FAKE_MIC = """
(() => {
  const b64 = '%s';
  window.__violations = []; document.addEventListener('securitypolicyviolation', e => window.__violations.push(e.violatedDirective + ' ' + e.blockedURI));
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

CORE = r"""
(async () => {
  const c = await import('/assets/js/live_core.js'); const out = []; const ok = (v, m) => out.push([!!v, 'core: ' + m]);
  const eq = (a, b, m) => ok(JSON.stringify(a) === JSON.stringify(b), `${m}: ${JSON.stringify(a)}`);
  const run = (t, n = 3) => { const s = new c.SentenceCutter(); const o = []; for (let i = 0; i < t.length; i += n) o.push(...s.feed(t.slice(i, i + n))); o.push(...s.flush()); return o; };
  eq(run('The backup is done. It used 12.5 gigabytes! Anything else?'), ['The backup is done.', 'It used 12.5 gigabytes!', 'Anything else?'], 'cuts at sentence ends, not in numbers');
  eq(run('Ask Dr. Smith, e.g. on Monday. Then call.'), ['Ask Dr. Smith, e.g. on Monday.', 'Then call.'], 'abbreviations do not end a sentence');
  eq(run('Run this:\n```bash\nrm -rf x. y\n```\nThat is **all** of `it`, see [the page](https://a.b/c).'), ['Run this:', 'That is all of it, see the page.'], 'code is skipped, markdown and links are cleaned');
  eq(run('## Status\n- One 🎉\n- Two\n\n| a | b |\n|---|---|\n| 1 | 2 |'), ['Status', 'One', 'Two', 'a, b', '1, 2'], 'headings, lists, tables and emoji');
  eq(run('snake_case_name and 3 * 4 * 5 stay'), ['snake_case_name and 3 * 4 * 5 stay'], 'plain symbols survive');
  ok(run('word '.repeat(300)).every(x => x.length <= 401), 'long text is split');
  ok(run('Well, this is a very long opening clause that goes on and on, with several commas in it, so that the first sound does not have to wait for the end of it all, which never comes').length > 1, 'a long clause starts at a comma');
  ok(c.isEcho('running normally apart from one', 'everything is running normally, apart from one container'), 'echo of the reply is recognised');
  ok(!c.isEcho('what about the other container', 'everything is running normally, apart from one container'), 'a new question is not echo');
  ok(!c.isEcho('yes', 'say yes or no'), 'a single word is not echo');
  ok(c.isStopPhrase('Stop.') && c.isStopPhrase("That's enough.") && !c.isStopPhrase('Stop the container'), 'stop phrases');
  ok(c.soundsFinished('What time is it?') && !c.soundsFinished('I want to') && !c.soundsFinished('First, ') && !c.soundsFinished(''), 'finished or still thinking');
  const w = c.toWav([new Float32Array(48000).fill(.5)], 48000); ok(w.byteLength === 44 + 32000 && new DataView(w).getInt16(2000, true) > 16000, 'one second becomes 16 kHz WAV');
  const src = new Uint8Array(new Int16Array(2400).map((_, i) => Math.sin(i / 20) * 20000).buffer); const a = new c.PcmStream(24000, 48000), b = new c.PcmStream(24000, 48000);
  const whole = a.push(src), parts = []; for (let i = 0; i < src.length; i += 333) parts.push(...b.push(src.slice(i, i + 333)));
  ok(parts.length === whole.length && parts.every((x, i) => Math.abs(x - whole[i]) < 1e-6) && Math.abs(whole.length - 4800) < 3, 'streamed audio joins without clicks, odd chunk sizes included');
  const sine = (amp) => Float32Array.from({ length: 960 }, (_, i) => Math.sin(i / 48000 * 2 * Math.PI * 500) * amp);
  const feed = (v, amp, n, playing) => { const e = []; for (let i = 0; i < n; i++) { const r = v.push(sine(amp), playing); if (r) e.push(r); } return e; };
  let v = new c.Vad(48000); feed(v, .003, 50); ok(!feed(v, .003, 100).length, 'room noise is not speech');
  ok(!feed(v, .2, 4).length && !feed(v, .003, 20).length, 'an 80 ms click is not speech');
  eq(feed(v, .1, 10), ['start'], 'speech starts'); feed(v, .003, 30); ok(v.silenceMs === 600, 'silence is measured');
  v = new c.Vad(48000); feed(v, .003, 50, true); ok(!feed(v, .03, 60, true).length, 'quiet leftover of the reply does not interrupt it');
  eq([...feed(v, .15, 6, true), ...feed(v, .003, 20, true)], ['maybe', 'cancel'], 'a cough over the reply only dips it');
  eq(feed(v, .15, 14, true), ['maybe', 'start'], 'talking over the reply interrupts');
  v = new c.Vad(48000); feed(v, .02, 600); v.reset(); ok(!feed(v, .02, 100).includes('start'), 'steady loud noise (a fan) is learned');
  return JSON.stringify(out);
})()
"""


class Store:
    def __init__(self):
        self.rows = {p: [{"id": 1, "role": "user", "kind": "user", "text": "hi", "ts": time.time() - 60, "media": [], "meta": {}}] for p in AGENTS}

    def session(self, p, sid):
        return {"id": f"sess_{p}", "source": "signal", "title": p, "chat_type": "dm", "message_count": 1, "lineage": [], "routed": True,
                "session_id": f"sess_{p}"} if p in AGENTS else None

    def chat_session(self, p):
        return self.session(p, None)
    routed_chat = chat_session

    def chat_routes(self, p):
        return []

    def routed_ids(self, p):
        return {f"sess_{p}"}

    def messages(self, p, sid, after_id=0, before_id=None, limit=150):
        return [] if before_id else [dict(r) for r in self.rows.get(p, []) if r["id"] > after_id][-limit:]

    def list_sessions(self, p, **kw):
        s = self.session(p, None)
        return [{**s, "profile": p, "last_at": time.time()}] if s else []


class Bridge(GatewayBridge):
    """Scripted gateway: records what would be sent, never connects anywhere."""

    def __init__(self):
        super().__init__()
        self.connected, self.calls, self.transcripts, self.stt = True, [], [], []

    def start(self):
        pass

    async def stop(self):
        pass

    async def call(self, method, params, timeout=30):
        self.calls.append((time.monotonic(), method, params))
        if method == "session.resume":
            return {"session_id": params["session_id"], "subscription_id": "sub", "execution_generation": 1, "running": False}
        if method == "prompt.submit":
            return {"admission_id": f"adm{len(self.calls)}", "status": "accepted"}
        return {"status": "queued"} if method == "session.steer" else {}

    async def rest(self, method, path, *, body=None, **kw):
        if path == "/api/audio/transcribe":
            audio = base64.b64decode(body["data_url"].split(",", 1)[1])
            if len(audio) < 12000:
                return {"transcript": "", "provider": "local"}  # the warm-up
            self.stt.append(len(audio))
            await asyncio.sleep(0.3)
            return {"transcript": self.transcripts[0] if self.transcripts else "", "provider": "local"}
        return {}

    def sent(self):
        return [(m, p) for _, m, p in self.calls if m in ("prompt.submit", "session.steer")]


class T:
    def __init__(self):
        self.failed = 0

    def ok(self, cond, msg):
        print(("ok   " if cond else "FAIL ") + msg, flush=True)
        self.failed += not cond


async def main():
    t = T()
    spoken = []

    async def fish(request):
        text = (await request.json())["text"]
        spoken.append((time.monotonic(), text))
        resp = web.StreamResponse()
        await resp.prepare(request)
        secs = max(1.0, len(text) / 15)
        for i in range(int(secs * 10)):  # a quiet tone, delivered faster than real time, in pieces
            if request.transport is None or request.transport.is_closing():
                break
            await resp.write(b"".join(struct.pack("<h", int(6000 * math.sin((i * 2400 + j) / 24000 * 2 * math.pi * 300))) for j in range(2400)))
            await asyncio.sleep(0.01)
        return resp

    fapp = web.Application()
    fapp.router.add_post("/v1/tts", fish)
    runner1 = web.AppRunner(fapp)
    await runner1.setup()
    site1 = web.TCPSite(runner1, "127.0.0.1", 0)
    await site1.start()
    app_settings.set_fish_key("test-key-1")
    live.FISH_URL = f"http://127.0.0.1:{site1._server.sockets[0].getsockname()[1]}/v1/tts"
    if REAL_PIPER:
        app_settings.set_fish_key("")
        real_speak = live.Piper.speak

        async def note(self, voice, text):
            if text:
                spoken.append((time.monotonic(), text))
            return await real_speak(self, voice, text)
        live.Piper.speak = note
    else:
        live.voice_for = lambda p: {"engine": "auto", "fish": "a" * 32, "piper": None}

    appmod.HermesStore, appmod.GatewayBridge = Store, Bridge
    appmod.PREFS_PATH = TMP / "prefs.json"
    auth.signed_in = lambda request: True  # signing in has its own tests (test_auth_and_routing.py, app_browser_test.py)
    auth.valid = lambda token: True
    port = random.randint(20000, 40000)
    app = appmod.make_app(port)
    bridge: Bridge = app["bridge"]
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()

    async def event(etype, payload=None, profile="juliet", gen=1):
        await bridge._on_event({"session_id": f"sess_{profile}", "type": etype, "payload": payload or {}, "execution_generation": gen})

    async def reply(text, step=6, pause=0.02):
        for i in range(0, len(text), step):
            await event("message.delta", {"text": text[i:i + step]})
            await asyncio.sleep(pause)

    async def browser(size, script, *flags):
        dport = random.randint(40001, 60000)
        proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={dport}",
                                 "--remote-debugging-address=127.0.0.1", f"--user-data-dir={tempfile.mkdtemp(dir=TMP)}",
                                 "--autoplay-policy=document-user-activation-required", "--deny-permission-prompts", *flags, "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            async with aiohttp.ClientSession() as s:
                for _ in range(50):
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
                            problems.append(json.dumps(d["params"]["exceptionDetails"])[:600])
                        elif d.get("method") == "Runtime.consoleAPICalled" and d["params"]["type"] == "error":
                            problems.append(json.dumps(d["params"]["args"])[:400])
                task = asyncio.create_task(reader())

                async def cmd(method, **params):
                    n[0] += 1
                    fut = waiting[n[0]] = asyncio.get_running_loop().create_future()
                    await ws.send_json({"id": n[0], "method": method, "params": params})
                    return await fut

                async def js(expr):
                    r = await cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
                    if "exceptionDetails" in r:
                        raise RuntimeError(json.dumps(r["exceptionDetails"])[:800])
                    return r["result"].get("value")

                async def click(sel):
                    x, y = json.loads(await js(f"(() => {{ const r = document.querySelector({json.dumps(sel)}).getBoundingClientRect(); return JSON.stringify([r.x + r.width / 2, r.y + r.height / 2]); }})()"))
                    for typ in ("mousePressed", "mouseReleased"):
                        await cmd("Input.dispatchMouseEvent", type=typ, x=x, y=y, button="left", clickCount=1)

                async def until(expr, secs=8.0):
                    end = time.monotonic() + secs
                    while time.monotonic() < end:
                        if (await js(expr) if isinstance(expr, str) else expr()):
                            return True
                        await asyncio.sleep(0.03)
                    return False

                async def shot(name):
                    if SHOTS:
                        SHOTS.mkdir(parents=True, exist_ok=True)
                        (SHOTS / f"{name}.png").write_bytes(base64.b64decode((await cmd("Page.captureScreenshot", format="png"))["data"]))

                async def chat(profile):
                    await cmd("Page.navigate", url=f"http://127.0.0.1:{port}/#/chats/{profile}")
                    await asyncio.sleep(0.2)
                    return await until("document.querySelector('.live-btn') && !document.querySelector('.live-btn').disabled && !!document.querySelector('.composer .hint') && /your Signal chat/.test(document.querySelector('.composer .hint').textContent)", 10)

                await cmd("Page.enable")
                await cmd("Runtime.enable")
                await cmd("Emulation.setDeviceMetricsOverride", width=size[0], height=size[1], deviceScaleFactor=2 if size[0] < 600 else 1, mobile=size[0] < 600)
                if script:
                    await cmd("Page.addScriptToEvaluateOnNewDocument", source=script)
                ns = type("B", (), dict(js=staticmethod(js), click=staticmethod(click), until=staticmethod(until), shot=staticmethod(shot), chat=staticmethod(chat)))
                await run_with(ns, size, bool(script))
                bad = [p for p in problems if "favicon" not in p]
                t.ok(not bad, f"[{size[0]}] no script errors {bad[:2]}")
                if script:
                    v = await js("JSON.stringify(window.__violations)")
                    t.ok(v == "[]", f"[{size[0]}] nothing blocked by the content security policy {v}")
                task.cancel()
        finally:
            proc.terminate()

    def st(name):
        return f"window.__hamLive.state()?.state === '{name}'"

    async def run_with(b, size, scripted):
        tag = f"[{size[0]}] "
        t.ok(await b.chat("juliet"), tag + "the Live button is in the agent's chat")
        if not scripted:  # Chrome's own fake capture device: real getUserMedia path
            bridge.transcripts, before = ["Testing the capture device."], len(bridge.sent())
            await b.click(".live-btn")
            t.ok(await b.until(st("listening") + "||" + st("hearing"), 6), tag + "real getUserMedia path starts a call")
            t.ok(await b.until(lambda: len(bridge.sent()) > before, 15), tag + "speech from the capture device is heard, cut at the pause and sent")
            await b.click(".lc-end")
            return
        bridge.transcripts = ["What is the weather like?"]
        if size[0] > 600:
            for good, msg in json.loads(await b.js(CORE)):
                t.ok(good, msg)
        await b.shot(f"chat-{size[0]}")
        bridge.calls.clear(); bridge.stt.clear(); spoken.clear()
        await b.click(".live-btn")
        t.ok(await b.until(st("listening")), tag + "the call opens and listens")
        t.ok((await b.js("JSON.stringify(window.__micConstraints)")).count("true") >= 3, tag + "echo cancellation is requested")
        await asyncio.sleep(0.8)
        await b.shot(f"listening-{size[0]}")

        # --- the turn ends by itself
        await b.js("window.__say()")
        said_until = time.monotonic() + SPEECH_S
        t.ok(await b.until(st("hearing"), 2), tag + "hearing you")
        t.ok(await b.until(lambda: bridge.sent(), 6), tag + "the end of the turn is found without a button")
        lag = bridge.calls[-1][0] - said_until
        m, p = bridge.sent()[0]
        t.ok(m == "prompt.submit" and p["session_id"] == "sess_juliet" and p["text"] == "What is the weather like?" and p.get("voice_turn") is True, tag + "goes into the real chat session as a spoken turn")
        t.ok(0.4 < lag < 2.2, tag + f"sent {lag:.2f} s after the last sound (0.3 s of it is the fake transcription)")
        t.ok(await b.until(st("thinking"), 2), tag + "thinking")
        t.ok(await b.js("[...document.querySelectorAll('.msg.user .bubble')].some(x => x.textContent === 'What is the weather like?')"), tag + "the words show in the chat")

        # --- spoken sentence by sentence while it is still being written
        await event("message.start")
        spoken.clear()
        long = "It is eight degrees outside right now. Rain starts around four this afternoon and it stays wet until late in the evening. Take a coat with you. "
        task = asyncio.create_task(reply(long + "Tomorrow looks better.", pause=0.12))
        t0 = time.monotonic()
        t.ok(await b.until(lambda: spoken, 4) and not task.done(), tag + "the first sentence is spoken while the rest is still being written")
        t.ok(await b.until(st("speaking"), 3), tag + f"speaking ({time.monotonic() - t0:.2f} s after the first word was streamed)")
        await asyncio.sleep(0.5)
        await b.shot(f"speaking-{size[0]}")
        t.ok(spoken[0][1] == "It is eight degrees outside right now.", tag + "one sentence at a time")

        # --- a noise that is only the reply itself does not count
        await task
        await b.until("/Rain/.test(window.__hamLive.state().saying)", 6)
        bridge.transcripts = ["Rain starts around four this afternoon"]
        n = len(bridge.sent())
        await b.js("window.__say(1.6)")
        t.ok(await b.until("!window.__hamLive.state().busy || " + st("hearing"), 3), tag + "playback stops as soon as someone talks")
        t.ok(await b.until("/Rain/.test(window.__hamLive.state().saying)", 6) and len(bridge.sent()) == n, tag + "its own words coming back are ignored and the sentence is said again")

        # --- talking over it
        bridge.transcripts = ["Never mind that, what about Tuesday?"]
        await event("message.complete", {"text": long + "Tomorrow looks better.", "status": "complete"})
        await b.until("/Rain/.test(window.__hamLive.state().saying)", 6)
        t0 = time.monotonic()
        await b.js("window.__say()")
        t.ok(await b.until("window.__hamLive.state().saying === ''", 2), tag + f"talking over it stops the voice ({time.monotonic() - t0:.2f} s)")
        t.ok(await b.until(lambda: len(bridge.sent()) > n, 8), tag + "and the new words are sent")
        m, p = bridge.sent()[-1]
        t.ok(p["text"].startswith("Never mind") and p.get("interrupted") is True, tag + "the agent is told it was interrupted")
        await asyncio.sleep(0.5)
        t.ok(not await b.js("window.__hamLive.state().busy"), tag + "the old reply does not come back")

        # --- long work with tools
        await event("message.start")
        await event("tool.start", {"tool_id": "t1", "name": "terminal", "args": "sleep"})
        t.ok(await b.until(st("working"), 2) and await b.js("/Using terminal/.test(document.querySelector('.lc-detail').textContent)"), tag + "shows which tool is working")
        await b.shot(f"working-{size[0]}")
        spoken.clear()
        if size[0] > 600:
            t.ok(await b.until(lambda: any("Still working" in x for _, x in spoken), 25), tag + "says it is still working after 20 silent seconds")
            await b.until("!window.__hamLive.state().busy", 6)
            t.ok(await b.until(st("working"), 2), tag + "and does not time out")
        bridge.transcripts, n = ["Also check Wednesday."], len(bridge.sent())
        await b.js("window.__say()")
        t.ok(await b.until(lambda: len(bridge.sent()) > n, 8) and bridge.sent()[-1][0] == "session.steer" and bridge.sent()[-1][1].get("voice_aside"), tag + "words said during the work go into the work")
        spoken.clear()
        await event("tool.complete", {"tool_id": "t1", "summary": "ok"})
        await reply("Tuesday is dry and Wednesday too.")
        t.ok(await b.until(lambda: any("Tuesday is dry" in x for _, x in spoken), 4), tag + "the answer after the tool is spoken")
        await b.until("!window.__hamLive.state().busy", 8)

        # --- approval: only a tap counts
        bridge.transcripts, n, heard = ["Yes, approve it."], len(bridge.sent()), len(bridge.stt)
        await event("approval.request", {"prompt_id": "ap1", "command": "docker restart website", "description": "Restart a container", "choices": ["once", "deny"]})
        t.ok(await b.until(st("waiting"), 2) and await b.js("/docker restart website/.test(document.querySelector('.live-call .prompt-card')?.textContent || '')"), tag + "an approval is shown in the call")
        t.ok(await b.until(lambda: any("on the screen" in x for _, x in spoken), 3), tag + "and the person is told to look at the screen")
        await b.js("window.__say()")
        await asyncio.sleep(SPEECH_S + 2.5)
        await b.shot(f"approval-{size[0]}")
        t.ok(len(bridge.sent()) == n and len(bridge.stt) == heard and not any(m == "approval.respond" for _, m, _ in bridge.calls), tag + "saying yes does nothing: not heard, not sent, not approved")
        await b.click(".live-call .prompt-card .btn.danger")
        t.ok(await b.until(lambda: any(m == "approval.respond" and p["choice"] == "deny" for _, m, p in bridge.calls), 3), tag + "a tap answers it")
        await event("approval.settled", {"prompt_id": "ap1"})
        await event("message.complete", {"text": "Tuesday is dry and Wednesday too.", "status": "complete"})
        t.ok(await b.until(st("listening"), 8), tag + "back to listening, the finished reply is not said twice")

        # --- connection drop: the reply came while offline
        bridge.transcripts = ["Are you there?"]
        n = len(bridge.sent())
        await b.js("window.__say()")
        await b.until(lambda: len(bridge.sent()) > n, 8)
        spoken.clear()
        rows = app["store"].rows["juliet"]
        rows.append({"id": rows[-1]["id"] + 1, "role": "assistant", "kind": "assistant", "text": "I am back again now.", "ts": time.time(), "tool_calls": [], "media": []})
        t.ok(await b.until(lambda: any("back again" in x for _, x in spoken), 14), tag + "a reply whose live events were lost is still spoken")
        await b.until(st("listening"), 8)

        # --- mute and end
        n, heard = len(bridge.sent()), len(bridge.stt)
        await b.click(".lc-btn")
        t.ok(await b.until(st("muted"), 2) and await b.js("window.__micTrack.enabled === false"), tag + "mute turns the microphone off")
        await b.shot(f"muted-{size[0]}")
        await b.js("window.__say()")
        await asyncio.sleep(SPEECH_S + 1.8)
        t.ok(len(bridge.stt) == heard and len(bridge.sent()) == n, tag + "nothing is heard while muted")
        await b.click(".lc-btn")
        t.ok(await b.until(st("listening"), 2), tag + "unmute")

        # --- muting ends the turn: what was already said is sent (in the middle of it, and while it is being transcribed)
        for when, wait in (("before the end of the turn was found", 1.0), ("while the pause is still running", SPEECH_S + 0.35)):
            bridge.transcripts, n = [f"Muted {when}."], len(bridge.sent())
            await b.js("window.__say()")
            await b.until(st("hearing"), 2)
            await asyncio.sleep(wait if wait < 1.2 else wait - 0.3)
            await b.click(".lc-btn")
            t.ok(await b.until(lambda: len(bridge.sent()) > n, 4) and bridge.sent()[-1][1]["text"] == bridge.transcripts[0], tag + f"muted {when}: the words are sent")
            await event("message.start")
            await event("message.complete", {"text": "", "status": "complete"})
            await asyncio.sleep(0.3)
            t.ok(len(bridge.sent()) == n + 1, tag + "once")
            await asyncio.sleep(max(0, SPEECH_S - 1.5))
            await b.click(".lc-btn")
            await b.until(st("listening"), 4)

        # --- push to talk
        n = len(bridge.sent())
        await b.click(".lc-mode")
        t.ok(await b.js("window.__hamLive.state().ptt && document.querySelector('.lc-state').textContent === 'Ready'"), tag + "switches to push to talk during the call")
        await b.shot(f"ptt-{size[0]}")
        await b.js("window.__say()")
        await asyncio.sleep(SPEECH_S + 1.8)
        t.ok(len(bridge.sent()) == n and await b.js(st("listening")), tag + "nothing is heard while the button is up")
        bridge.transcripts, noise = ["Over the noise."], len(bridge.stt)
        hold = "document.querySelector('.lc-hold').dispatchEvent(new PointerEvent('%s', {pointerId: 1, button: 0, bubbles: true}))"
        await b.js("document.querySelector('.lc-hold').setPointerCapture = () => {}")
        await b.js(hold % "pointerdown")
        await b.js("window.__say()")
        t.ok(await b.until(st("hearing"), 1), tag + "holding the button listens")
        await asyncio.sleep(SPEECH_S + 2.2)
        t.ok(len(bridge.sent()) == n and len(bridge.stt) == noise, tag + "a long pause does not end the turn while it is held")
        await b.js(hold % "pointerup")
        t.ok(await b.until(lambda: len(bridge.sent()) == n + 1, 4) and bridge.sent()[-1][1]["text"] == "Over the noise.", tag + "letting go sends it")
        await event("message.start")
        await event("message.complete", {"text": "", "status": "complete"})
        await b.until(st("listening"), 4)
        bridge.transcripts = ["Tapped twice."]
        await b.click(".lc-hold")
        await b.js("window.__say()")
        await asyncio.sleep(1.0)
        t.ok(await b.js(st("hearing")), tag + "a short tap keeps listening")
        await b.click(".lc-hold")
        t.ok(await b.until(lambda: len(bridge.sent()) == n + 2, 4) and bridge.sent()[-1][1]["text"] == "Tapped twice.", tag + "and the next tap sends")
        await event("message.start")
        await event("message.complete", {"text": "", "status": "complete"})
        await b.until(st("listening"), 4)
        await asyncio.sleep(max(0, SPEECH_S - 1.5))  # the rest of the recording must not count as new speech
        await b.click(".lc-mode")
        t.ok(await b.js("!window.__hamLive.state().ptt && document.querySelector('.lc-hold').hidden"), tag + "back to hands-free")

        # --- the face moves with the voice
        await event("message.start")
        await event("message.complete", {"text": "A sentence to look at while the mouth is moving along with it.", "status": "complete"})
        t.ok(await b.until(st("speaking") + " && window.__hamLive.state().mouth > 0.15", 4), tag + "the mouth opens with the voice")
        t.ok(await b.until(st("listening") + " && window.__hamLive.state().mouth < 0.05", 9), tag + "and closes afterwards")
        fits = await b.js("(() => { const r = document.querySelector('.lc-end').getBoundingClientRect(); return r.bottom <= innerHeight && r.right <= innerWidth && document.documentElement.scrollWidth <= innerWidth; })()")
        t.ok(fits, tag + "everything fits the screen")
        bridge.transcripts, n = ["And water the plants."], len(bridge.sent())
        await b.js("window.__say()")
        await b.until(st("hearing"), 2)
        await asyncio.sleep(1.0)
        await b.click(".lc-end")
        t.ok(await b.until("!document.querySelector('.live-call') && window.__hamLive.state() === null && window.__micTrack.readyState === 'ended'", 2), tag + "end closes the call and releases the microphone")
        t.ok(await b.until(lambda: len(bridge.sent()) > n, 5) and bridge.sent()[-1][1]["text"] == "And water the plants.", tag + "words said just before hanging up are still sent")
        here = await b.js("location.hash")
        await b.js("location.hash = '#/home'")  # in the chat itself no card is needed
        await asyncio.sleep(0.3)
        await event("message.start")
        await event("message.complete", {"text": "The plants are **watered**.", "status": "complete"})
        t.ok(await b.until("[...document.querySelectorAll('.toast')].some(x => /is done ?The plants are watered/.test(x.textContent))", 8), tag + "and the page tells when the agent has finished")
        await b.js(f"location.hash = '{here}'")
        await asyncio.sleep(0.5)
        t.ok(not any(m == "approval.respond" and p["choice"] != "deny" for _, m, p in bridge.calls), tag + "nothing was ever approved")

        # --- the other agents, and leaving the chat ends the call
        for who in AGENTS[1:]:
            await b.chat(who)
            bridge.transcripts, n = [f"Hello {who}."], len(bridge.sent())
            await b.click(".live-btn")
            await b.until(st("listening"))
            await asyncio.sleep(0.7)
            await b.js("window.__say()")
            t.ok(await b.until(lambda: len(bridge.sent()) > n, 8) and bridge.sent()[-1][1]["session_id"] == f"sess_{who}", tag + f"a call with {who} goes into {who}'s own session" )
            await b.js("location.hash = '#/settings'")
            t.ok(await b.until("!document.querySelector('.live-call')", 2), tag + "leaving the chat ends the call")

    try:
        await browser((1280, 900), FAKE_MIC)
        await browser((412, 915), FAKE_MIC)
        loop = TMP / "loop.wav"  # the sentence, then silence, as the capture device
        with wave.open(io.BytesIO(SPEECH)) as r, wave.open(str(loop), "wb") as w:
            w.setparams(r.getparams())
            w.writeframes(r.readframes(r.getnframes()) + b"\0\0" * 16000 * 4)
        await browser((1000, 800), None, "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", f"--use-file-for-fake-audio-capture={loop}")
    finally:
        await runner.cleanup()
        await runner1.cleanup()
    print("FAILED" if t.failed else "all passed", t.failed or "")
    return 1 if t.failed else 0


sys.exit(asyncio.run(main()))
