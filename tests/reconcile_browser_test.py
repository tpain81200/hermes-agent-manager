"""Deterministic browser test of the keyed DOM helpers (no gateway needed): loads the app in headless Chrome,
imports the real web/assets/js/util.js in the page and checks node identity across updates.
Usage: .venv/bin/python tests/reconcile_browser_test.py   (exit 1 on failure)"""
import asyncio, json, os, random, subprocess, sys, tempfile
import aiohttp

WPORT = random.randint(20000, 40000)
BASE = f"http://127.0.0.1:{WPORT}"
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")
TEST = r"""
(async () => {
  const { reconcile, morphChildren, el } = await import('/assets/js/util.js');
  const out = []; const ok = (c, m) => out.push((c ? 'ok   ' : 'FAIL ') + m);
  const box = document.createElement('div'); document.body.append(box);
  let mut = 0; new MutationObserver(ms => mut += ms.length).observe(box, { childList: true, subtree: true });
  const mk = (k, t) => ({ key: k, sig: t, render: () => el('div', { class: 'msg', text: t }) });
  reconcile(box, [mk('a', 'A'), mk('b', 'B')]);
  const [a, b] = box.children;
  await Promise.resolve(); mut = 0;
  reconcile(box, [mk('a', 'A'), mk('b', 'B')]);
  await Promise.resolve();
  ok(box.children[0] === a && box.children[1] === b && mut === 0, 'unchanged items: same nodes, zero mutations');
  reconcile(box, [mk('a', 'A'), mk('b', 'B'), mk('c', 'C')], { animateNew: true });
  ok(box.children[0] === a && box.children[1] === b && box.children[2].classList.contains('enter') && !a.classList.contains('enter'), 'append: old nodes kept, only new one animates');
  reconcile(box, [mk('a', 'A'), mk('b', 'B2'), mk('c', 'C')]);
  ok(box.children[0] === a && box.children[1] !== b && box.children[1].textContent === 'B2', 'changed item: only that node replaced in place');
  let patched = 0; const st = { key: 's', sig: '1', render: () => el('div', { text: 'x' }), update: (n) => { patched++; n.textContent = 'y'; } };
  reconcile(box, [mk('a', 'A'), st]); const sNode = box.children[1];
  reconcile(box, [mk('a', 'A'), { ...st, sig: '2' }]);
  ok(box.children[1] === sNode && patched === 1 && sNode.textContent === 'y', 'update(): streaming node patched in place, never replaced');
  reconcile(box, [mk('z', 'Z'), mk('a', 'A'), { ...st, sig: '2' }]);
  ok(box.children[1] === a && box.children[0].textContent === 'Z', 'prepend (load earlier): existing nodes not moved');
  reconcile(box, [mk('a', 'A')]);
  ok(box.children.length === 1 && box.children[0] === a, 'removed keys are dropped');
  const list = document.createElement('div');
  const build = (sel) => [el('div', { class: 'group-label', text: 'Today' }), el('a', { class: 'item' + (sel ? ' selected' : ''), href: '#/x/1', text: 'one' }), el('a', { class: 'item', href: '#/x/2', text: 'two' })];
  morphChildren(list, build(false)); const [g, i1, i2] = list.children;
  morphChildren(list, build(false));
  ok(list.children[0] === g && list.children[1] === i1 && list.children[2] === i2, 'morphChildren: identical rebuild keeps every node');
  morphChildren(list, build(true));
  ok(list.children[0] === g && list.children[1] !== i1 && list.children[2] === i2, 'morphChildren: only the changed row is replaced');
  box.remove();
  return JSON.stringify(out);
})()
"""


async def main():
    web = subprocess.Popen([sys.executable, "-m", "http.server", str(WPORT), "--bind", "127.0.0.1", "--directory", WEB],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port = random.randint(40001, 60000)
    proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={port}",
                             "--remote-debugging-address=127.0.0.1", f"--user-data-dir={tempfile.mkdtemp(prefix='ham-rec-')}", "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(50):
                try:
                    page = next(t for t in await (await s.get(f"http://127.0.0.1:{port}/json")).json() if t.get("type") == "page"); break
                except Exception:
                    await asyncio.sleep(0.2)
            ws = await s.ws_connect(page["webSocketDebuggerUrl"])
            n = 0

            async def cmd(m, **p):
                nonlocal n; n += 1; i = n
                await ws.send_json({"id": i, "method": m, "params": p})
                while True:
                    msg = json.loads((await ws.receive()).data)
                    if msg.get("id") == i:
                        return msg.get("result")
            await cmd("Page.enable"); await cmd("Page.navigate", url=f"{BASE}/#/settings"); await asyncio.sleep(3)
            r = await cmd("Runtime.evaluate", expression=TEST, awaitPromise=True, returnByValue=True)
            lines = json.loads(r["result"]["value"])
    finally:
        proc.terminate(); web.terminate()
    print("\n".join(lines))
    sys.exit(1 if any(l.startswith("FAIL") for l in lines) else 0)

asyncio.run(main())
