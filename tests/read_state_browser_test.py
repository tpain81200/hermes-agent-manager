"""Headless Chrome: a chat that was read stays read, on every device; and "sub-agent working" goes away when the helper is done,
also when the server could not be asked at that moment. Two browsers (a phone and a computer) on the real server with invented
data (tests/demo_server.py).

Usage: .venv/bin/python tests/read_state_browser_test.py   (exit 1 on failure)"""
import asyncio
import json
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PORT, DPORT = random.randint(20000, 40000), random.randint(40001, 60000)
sys.argv = [sys.argv[0], str(PORT)]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import aiohttp  # noqa: E402
import demo_server as demo  # noqa: E402
from aiohttp import web  # noqa: E402

BASE = f"http://127.0.0.1:{PORT}"
failed = 0


def ok(cond, msg):
    global failed
    failed += not cond
    print(("ok   " if cond else "FAIL ") + msg, flush=True)


class Page:
    def __init__(self, ws):
        self.ws, self.n = ws, 0

    async def cmd(self, method, **params):
        self.n += 1
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        while True:
            m = json.loads((await asyncio.wait_for(self.ws.receive(), 20)).data)
            if m.get("id") == self.n:
                return m.get("result") or m

    async def js(self, expr):
        r = await self.cmd("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True)
        return None if "exceptionDetails" in r else r["result"].get("value")

    async def until(self, expr, secs=8.0):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if await self.js(expr):
                return True
            await asyncio.sleep(0.05)
        return False

    async def open(self, w, h, cookie):
        await self.cmd("Page.enable")
        await self.cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=w < 600)
        await self.cmd("Network.setCookie", name=cookie.key, value=cookie.value, url=BASE)
        await self.cmd("Page.navigate", url=f"{BASE}/#/chats")


def helper(sql, *args):
    con = sqlite3.connect(demo.home("atlas") / "state.db")
    con.execute(sql, args)
    con.commit()
    con.close()


CARD = "document.querySelector('#live-agent-atlas')"
BOLD = f"{CARD}.classList.contains('unread')"
STRIP = "/sub-agent working/.test(document.querySelector('.agent-strip')?.textContent || '')"


async def main():
    demo.fill()
    demo.appmod.GatewayBridge = demo.Bridge
    app = demo.appmod.make_app(PORT)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    chrome = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={DPORT}",
                               f"--user-data-dir={tempfile.mkdtemp(prefix='ham-read-')}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            async with s.post(f"{BASE}/api/setup", json={"code": demo.auth.setup_code(), "password": demo.PASSWORD},
                              headers={"Origin": BASE, "X-HAM-Request": "1"}) as r:
                cookie = next(iter(r.cookies.values()))
            for _ in range(60):
                try:
                    version = await (await s.get(f"http://127.0.0.1:{DPORT}/json/version")).json()
                    break
                except aiohttp.ClientError:
                    await asyncio.sleep(0.2)
            browser = Page(await s.ws_connect(version["webSocketDebuggerUrl"], max_msg_size=0))
            pages = []
            for w, h in ((390, 844), (1280, 900)):  # each with its own storage, like two devices
                ctx = (await browser.cmd("Target.createBrowserContext"))["browserContextId"]
                tid = (await browser.cmd("Target.createTarget", url="about:blank", browserContextId=ctx))["targetId"]
                p = Page(await s.ws_connect(f"ws://127.0.0.1:{DPORT}/devtools/page/{tid}", max_msg_size=0))
                await p.open(w, h, cookie)
                pages.append(p)
            phone, desk = pages
            for p in pages:
                ok(await p.until(f"!!{CARD}"), "the list is there")
            ok(await phone.js(BOLD) is False and await desk.js(BOLD) is False, "nothing is new at first")

            await asyncio.sleep(9)  # the server has looked at the conversations once

            demo.add("atlas", "assistant", "The pots have arrived.", "atlas_1")
            ok(await phone.until(BOLD) and await desk.until(BOLD), "a new message makes the chat bold on both")
            await phone.js("location.hash = '#/chats/atlas'")
            await phone.until("/The pots have arrived/.test(document.querySelector('.thread')?.textContent)")
            ok(await desk.until(f"!({BOLD})"), "reading it on the phone counts on the computer")
            # The answer arrives while the chat is open, and the reader leaves at once.
            demo.add("atlas", "assistant", "They are blue.", "atlas_1")
            await phone.until("/They are blue/.test(document.querySelector('.thread')?.textContent)")
            helper("UPDATE sessions SET last_activity_at=? WHERE id='atlas_1'", time.time() + 5)  # Hermes tidies up afterwards
            await phone.js("location.hash = '#/chats'")
            await asyncio.sleep(3)
            ok(await phone.js(BOLD) is False, "what was read in the open chat does not turn bold in the list")
            ok(await desk.js(BOLD) is False, "nor on the computer")
            demo.add("atlas", "user", "Said in the chat app", "atlas_1")
            await phone.until(f"/Said in the chat app/.test({CARD}.textContent)")
            ok(await phone.js(BOLD) is False, "own words from another app are not news")

            # ---- sub-agents
            helper("INSERT INTO sessions (id, source, parent_session_id, title, message_count, started_at, last_activity_at) VALUES "
                   "('helper_01','subagent','atlas_1','Subagent: NAME: Seed prices',1,?,?)", time.time(), time.time())
            await phone.js("location.hash = '#/chats/atlas'")
            ok(await phone.until(STRIP), "a working sub-agent shows above the composer")
            await phone.js("(() => { const real = window.fetch; window.realFetch = real; window.refused = 0;"
                           " window.fetch = (u, o) => /hermes.subagents/.test(String(u)) ? (window.refused++, Promise.reject(new TypeError('no network'))) : real(u, o); })()")
            ok(await phone.until("window.refused > 0", 9), "the server cannot be asked for a moment")
            helper("UPDATE sessions SET ended_at=? WHERE id='helper_01'", time.time())
            await phone.js("window.fetch = window.realFetch")
            ok(await phone.until(f"!{STRIP}", 9), "and still the finished sub-agent goes away")
            await phone.js("location.hash = '#/chats/atlas/helper_01'")
            helper("UPDATE sessions SET ended_at=NULL WHERE id='helper_01'")
            await phone.js("location.reload()")
            running = "/running/.test(document.querySelector('.subagent-card .tag')?.textContent || '')"
            ok(await phone.until(running), "an open sub-agent says that it is running")
            helper("UPDATE sessions SET ended_at=? WHERE id='helper_01'", time.time())
            ok(await phone.until(f"!!document.querySelector('.subagent-card') && !({running})", 9), "and says when it is done")
    finally:
        chrome.terminate()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
    sys.exit(1 if failed else 0)
