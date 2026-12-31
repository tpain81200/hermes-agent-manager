"""Headless Chrome: the update notice and its button against a real server in a throwaway clone, and the small card for a new
message, on a phone and on a computer: it never covers Back, Send or the navigation.

Usage: .venv/bin/python tests/update_browser_test.py [--shots DIR]   (exit 1 on failure)"""
import asyncio
import base64
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SHOTS = Path(sys.argv[sys.argv.index("--shots") + 1]) if "--shots" in sys.argv else None
PORT, DPORT = random.randint(20000, 40000), random.randint(40001, 60000)
sys.argv = [sys.argv[0], str(PORT)]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import aiohttp  # noqa: E402
import demo_server as demo  # noqa: E402
import test_updates  # noqa: E402
from aiohttp import web  # noqa: E402
from read_state_browser_test import Page  # noqa: E402

BASE = f"http://127.0.0.1:{PORT}"
failed = 0
POP = "document.querySelector('.toast.popup')"
BUTTON = "[...document.querySelectorAll('button')].find(b => b.textContent === '%s')"
# Every control a person needs, hit in its middle: is it still itself?
FREE = """[...document.querySelectorAll('.back-btn, .pane-head button, .topbar button, #bottomnav button, .composer button, .composer textarea')]
  .filter(b => { const r = b.getBoundingClientRect(); return r.width && r.height && getComputedStyle(b).visibility !== 'hidden' && r.left >= 0 && r.right <= innerWidth && r.top >= 0; })
  .filter(b => { const r = b.getBoundingClientRect(), h = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return h && h.closest('.toast, .oi-banner'); })
  .map(b => b.getAttribute('aria-label') || b.textContent || b.tagName).join()"""


def ok(cond, msg):
    global failed
    failed += not cond
    print(("ok   " if cond else "FAIL ") + msg, flush=True)


async def shot(page, name):
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        (SHOTS / f"{name}.png").write_bytes(base64.b64decode((await page.cmd("Page.captureScreenshot", format="png"))["data"]))


async def size(page, w, h):
    await page.cmd("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=w < 600)


async def drag(page, dx, dy):
    x, y = json.loads(await page.js(f"(() => {{ const r = {POP}.getBoundingClientRect(); return JSON.stringify([r.left + r.width / 2, r.top + r.height / 2]); }})()"))
    await page.cmd("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", clickCount=1)
    for i in range(1, 6):
        await page.cmd("Input.dispatchMouseEvent", type="mouseMoved", x=x + dx * i / 5, y=y + dy * i / 5, button="left", buttons=1)
    await page.cmd("Input.dispatchMouseEvent", type="mouseReleased", x=x + dx, y=y + dy, button="left", clickCount=1)


async def cards(page, app):
    clock = [time.time() + 5]

    async def tell(text, title="Nova is done"):
        clock[0] += 1
        await appmod._broadcast(app, {"type": "notice", "notice": {"id": f"n{clock[0]}", "at": clock[0], "kind": "done", "profile": "nova", "session_id": "nova_1", "title": title, "text": text}})
    appmod = demo.appmod
    long = "The weekly plan is ready. Monday starts with greetings, then ten minutes of food words, and on Friday a short talk about the balcony garden and everything in it."
    for tag, w, h in (("phone", 390, 844), ("desktop", 1280, 800)):
        await size(page, w, h)
        for where, hash_ in (("chat", "#/chats/atlas"), ("home", "#/home")):
            await page.js(f"location.hash = '{hash_}'")
            await page.until("!!document.querySelector('.composer textarea')" if where == "chat" else "!!document.querySelector('.talk-hero')")
            await asyncio.sleep(0.5)
            await tell("first")
            await page.until(f"!!{POP}")
            await tell(long)
            ok(await page.until(f"/weekly plan/.test({POP}?.textContent || '')") and await page.js("document.querySelectorAll('.toast').length") == 1, f"{tag}, {where}: one card, the newest")
            await asyncio.sleep(0.4)
            ok(await page.js(FREE) == "", f"{tag}, {where}: nothing is covered ({await page.js(FREE)})")
            ok(await page.js(f"(() => {{ const r = {POP}.getBoundingClientRect(); return r.top > innerHeight / 2 && r.bottom <= innerHeight && r.height < 90; }})()"), f"{tag}, {where}: small, and at the bottom")
            await shot(page, f"web-{tag}-popup-{where}")
            await page.js(f"{POP}.querySelector('[aria-label=Close]').click()")
            ok(not await page.js(f"!!{POP}"), f"{tag}, {where}: the close button")
        for what, dx, dy in (("down", 0, 70), ("left", -120, 0), ("right", 120, 0)):
            await tell("swipe me")
            await page.until(f"!!{POP}")
            await asyncio.sleep(0.3)
            await drag(page, dx, dy)
            ok(await page.until(f"!{POP}", 1) and await page.js("location.hash") == "#/home", f"{tag}: a swipe {what} puts it away and opens nothing")
        await tell("wait")
        await page.until(f"!!{POP}")
        t0 = time.monotonic()
        await page.until(f"!{POP}", 9)
        ok(4 < time.monotonic() - t0 < 7, f"{tag}: it goes away by itself after about five seconds")
        await tell("open me")
        await page.until(f"!!{POP}")
        await page.js(f"{POP}.querySelector('.pop-open').click()")
        ok(await page.until("location.hash === '#/chats/nova/nova_1'"), f"{tag}: a tap opens the chat")
        await tell("already here")
        await asyncio.sleep(0.4)
        ok(not await page.js(f"!!{POP}"), f"{tag}: nothing pops up for the chat on the screen")

    # a request that waits for an answer stays, and leaves the way back free
    ask = {"type": "owner_input", "now": time.time(), "terminal_url": "", "recent": [], "pending": [
        {"id": "ap-1", "profile": "nova", "label_profile": "Nova", "kind": "confirm", "approval": True, "label": "Send a message to one person", "purpose": "x", "created": time.time(), "expires": time.time() + 200}]}
    for tag, w, h in (("phone", 390, 844), ("desktop", 1280, 800)):
        await size(page, w, h)
        await page.js("location.hash = '#/chats/atlas'")
        await page.until("!!document.querySelector('.composer textarea')")
        await appmod._broadcast(app, ask)
        await page.until("!!document.querySelector('.oi-banner')")
        await tell("and a message")
        await page.until(f"!!{POP}")
        await asyncio.sleep(0.5)
        if tag == "phone":
            ok(await page.js(FREE) == "", f"{tag}: a waiting request covers no control ({await page.js(FREE)})")
        ok(await page.js(f"(() => {{ const a = {POP}.getBoundingClientRect(), b = document.querySelector('.oi-banner').getBoundingClientRect(); return a.bottom <= b.top || b.bottom <= a.top; }})()"), f"{tag}: the message and the request are both readable")
        await shot(page, f"web-{tag}-request")
        await page.js("document.querySelector('.oi-banner').click()")
        ok(await page.until("!!document.querySelector('.oi-dialog')"), f"{tag}: the request opens as before")
        await page.js("document.querySelector('.oi-dialog [aria-label=Close]').click()")
        await appmod._broadcast(app, {**ask, "pending": []})
        await page.until("!document.querySelector('.oi-banner')")


async def update(page, http):
    lab = test_updates.Lab("browser")
    try:
        await asyncio.to_thread(lab.start)
        base = f"http://127.0.0.1:{lab.port}"
        await asyncio.to_thread(lab.ask, "/api/setup", {"code": (lab.data / "setup_code").read_text().strip(), "password": test_updates.PW})
        async with http.post(f"{base}/api/login", json={"password": test_updates.PW}, headers={"Origin": base, "X-HAM-Request": "1"}) as r:
            cookie = next(iter(r.cookies.values()))
        await page.cmd("Network.setCookie", name=cookie.key, value=cookie.value, url=base)
        await size(page, 390, 844)
        await page.cmd("Page.navigate", url=f"{base}/#/settings")
        ok(await page.until("/This is the newest version/.test(document.getElementById('updates')?.textContent || '')", 15), "an up-to-date server says so and offers no update")
        ok(not await page.js("!!document.querySelector('.update-pill') || !!" + BUTTON % "Update server"), "and shows no button")
        lab.release("0.99.0", "raise RuntimeError('broken')")
        checked = json.loads((lab.data / "update_check.json").read_text())["checked_at"]
        await asyncio.sleep(max(0, test_updates.updates.BY_HAND + 1 - (time.time() - checked)))
        await page.js((BUTTON % "Check now") + ".click()")
        ok(await page.until("/Version 0.99.0 is out. Only the server needs the update/.test(document.getElementById('updates').textContent)", 15), "Check now finds a new version and says that only the server needs it")
        await page.js("document.getElementById('updates').scrollIntoView()")
        await asyncio.sleep(0.3)
        await shot(page, "web-phone-update-settings")
        await page.js("location.hash = '#/home'")
        ok(await page.until("!!document.querySelector('.update-card') && !!document.querySelector('.update-pill')"), "Home and the top show it")
        await asyncio.sleep(3.5)
        await shot(page, "web-phone-update")
        await size(page, 1280, 800)
        await asyncio.sleep(0.3)
        await shot(page, "web-desktop-update")
        press = f"(() => {{ document.querySelector('.update-card .btn.primary').click(); }})()"
        yes = "[...document.querySelectorAll('.dialog .btn')].find(b => b.textContent === 'Update server')"
        await page.js(press)
        await page.until(f"!!{yes}")
        await asyncio.sleep(0.3)
        await shot(page, "web-desktop-update-question")
        await page.js(f"{yes}.click()")
        ok(await page.until("/went back to version/.test(document.querySelector('.update-card')?.textContent || '')", 60), "a version that does not start: it went back, and says so")
        await shot(page, "web-desktop-update-failed")
        lab.edit("server/app.py", "    raise RuntimeError('broken')\n", "")
        lab.release("0.99.1")
        await page.js(press)
        await page.until(f"!!{yes}")
        await page.js(f"window.__old = 1; {yes}.click()")
        ok(await page.until("/Updating|Starting|Putting/.test(document.querySelector('.update-card')?.textContent || '')"), "it says what it is doing")
        ok(await page.until("!window.__old && /now runs 0.99.1/.test(document.getElementById('toasts')?.textContent || '')", 60), "then the page is loaded again and says that it worked")
        ok(await asyncio.to_thread(lab.version) == "0.99.1", "and the server really runs it")
        ok(await page.until("!document.querySelector('.update-card') && !document.querySelector('.update-pill')"), "the notice is gone")
    finally:
        await asyncio.to_thread(lab.close)


async def main():
    demo.fill()
    demo.appmod.GatewayBridge = demo.Bridge
    app = demo.appmod.make_app(PORT)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    chrome = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--remote-debugging-port={DPORT}",
                               f"--user-data-dir={tempfile.mkdtemp(prefix='ham-upd-chrome-')}", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            async with s.post(f"{BASE}/api/setup", json={"code": demo.auth.setup_code(), "password": demo.PASSWORD}, headers={"Origin": BASE, "X-HAM-Request": "1"}) as r:
                cookie = next(iter(r.cookies.values()))
            for _ in range(60):
                try:
                    async with s.get(f"http://127.0.0.1:{DPORT}/json") as r:
                        url = next(x for x in await r.json() if x.get("type") == "page")["webSocketDebuggerUrl"]
                    break
                except (aiohttp.ClientError, StopIteration):
                    await asyncio.sleep(0.2)
            page = Page(await s.ws_connect(url, max_msg_size=0))
            await page.cmd("Page.enable")
            await page.cmd("Network.setCookie", name=cookie.key, value=cookie.value, url=BASE)
            await page.cmd("Page.navigate", url=f"{BASE}/#/home")
            await page.until("!!document.querySelector('.talk-hero')")
            await asyncio.sleep(1)
            await cards(page, app)
            await update(page, s)
    finally:
        chrome.terminate()
        await runner.cleanup()
    sys.exit(1 if failed else 0)


asyncio.run(main())
