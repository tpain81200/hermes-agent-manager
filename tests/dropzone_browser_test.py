"""Headless-Chrome test of the full-window drop-to-attach overlay (web/assets/js/dropzone.js), synthetic drag events.
Usage: .venv/bin/python tests/dropzone_browser_test.py   (exit 1 on failure)"""
import asyncio, json, os, random, subprocess, sys, tempfile
import aiohttp

WPORT = random.randint(20000, 40000)
BASE = f"http://127.0.0.1:{WPORT}"
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")
TEST = r"""
(async () => {
  const { registerDropTarget, installDropzone } = await import('/assets/js/dropzone.js');
  if (!document.querySelector('.drop-overlay')) installDropzone();
  const out = []; const ok = (c, m) => out.push((c ? 'ok   ' : 'FAIL ') + m);
  const ov = () => document.querySelector('.drop-overlay');
  const on = () => !!ov() && getComputedStyle(ov()).display !== 'none';
  const dt = (kind) => { const d = new DataTransfer(); if (kind === 'files') { d.items.add(new File([new Uint8Array([137,80,78,71])], 'a.png', { type: 'image/png' })); d.items.add(new File([new Uint8Array([1])], 'b.png', { type: 'image/png' })); }
    else if (kind === 'txt') d.items.add(new File(['x'], 'n.txt', { type: 'text/plain' })); else if (kind === 'text') d.setData('text/plain', 'hello'); return d; };
  const fire = (type, d, tgt = document.body, extra = {}) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: d, ...extra }); tgt.dispatchEvent(e); return e; };
  const toasts = () => [...document.querySelectorAll('#toasts .toast')].map(t => t.textContent);
  const child = document.createElement('div'); document.body.append(child);

  fire('dragenter', dt('text'));
  ok(!on(), 'text drag: no overlay');
  fire('dragenter', dt('files'));
  ok(on(), 'file drag: overlay shows');
  const cs = getComputedStyle(ov()), box = getComputedStyle(ov().querySelector('.drop-box'));
  ok(cs.position === 'fixed' && +cs.zIndex >= 9000 && /Drop to attach/.test(ov().textContent), 'overlay is fixed, on top, says Drop to attach');
  ok(box.borderTopStyle === 'dashed' && cs.backgroundColor.includes('rgba') || cs.backgroundColor.includes('/') || cs.backgroundColor.includes('color('), 'dashed border, translucent background (' + cs.backgroundColor + ')');
  // enter child then leave parent: counter keeps overlay up (no flicker)
  fire('dragenter', dt('files'), child); fire('dragleave', dt('files'), document.body, { clientX: 300, clientY: 200 });
  ok(on(), 'no flicker when moving over child elements');
  fire('dragleave', dt('files'), child);
  ok(!on(), 'leaving the window hides it');
  // drop with no composer
  fire('dragenter', dt('files'));
  let e = fire('drop', dt('files'));
  ok(e.defaultPrevented && !on(), 'drop: default prevented, overlay hidden');
  ok(toasts().some(t => /Open a chat to attach files/.test(t)), 'drop outside a chat: toast shown');
  // text drop is left alone
  e = fire('drop', dt('text'));
  ok(!e.defaultPrevented, 'text drop not intercepted');
  // with a composer
  const comp = document.createElement('div'); document.body.append(comp);
  const got = []; const un = registerDropTarget({ comp, attach: f => got.push(f.name) });
  fire('dragenter', dt('files')); e = fire('drop', dt('files'));
  ok(got.join() === 'a.png,b.png', 'multiple files handed to the composer attach(): ' + got.join());
  fire('drop', dt('txt'));
  ok(got.length === 2 && toasts().some(t => /Only images/.test(t)), 'non-image rejected with toast');
  // the default (Claude Code) target still says images only
  fire('dragenter', dt('files'));
  ok(/Images: PNG/.test(ov().textContent), 'image-only target: overlay says images');
  fire('dragleave', dt('files'));
  un(); comp.remove();
  // a Hermes chat target that also takes documents (spreadsheets etc.), as views/chats.js registers it
  const comp2 = document.createElement('div'); document.body.append(comp2);
  const docs = ['.xlsx', '.xlsm', '.xls', '.csv', '.tsv', '.ods', '.pdf', '.docx', '.pptx', '.txt', '.md', '.json'];
  const got2 = []; const un2 = registerDropTarget({ comp: comp2, attach: f => got2.push(f.name),
    accepts: f => f.type.startsWith('image/') || docs.some(x => f.name.toLowerCase().endsWith(x)), label: 'Images, spreadsheets and documents', rejectMsg: 'Only images and documents can be attached' });
  fire('dragenter', dt('files'));
  ok(/spreadsheets/.test(ov().textContent), 'document target: overlay mentions spreadsheets');
  fire('dragleave', dt('files'));
  const mixed = new DataTransfer();
  mixed.items.add(new File(['a,b\n1,2\n'], 'sheet.csv', { type: 'text/csv' }));
  mixed.items.add(new File([new Uint8Array([80, 75, 3, 4])], 'Q3.xlsx', { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }));
  mixed.items.add(new File([new Uint8Array([77, 90])], 'setup.exe', { type: 'application/x-msdownload' }));
  mixed.items.add(new File([new Uint8Array([137, 80])], 'p.png', { type: 'image/png' }));
  fire('drop', mixed);
  ok(got2.join() === 'sheet.csv,Q3.xlsx,p.png', 'documents + images handed over, .exe skipped: ' + got2.join());
  ok(toasts().some(t => /Skipped 1 unsupported file/.test(t)), 'skipped .exe reported');
  const exe = new DataTransfer(); exe.items.add(new File(['MZ'], 'only.exe', { type: 'application/x-msdownload' }));
  fire('drop', exe);
  ok(got2.length === 3 && toasts().some(t => /Only images and documents/.test(t)), 'only-unsupported drop rejected with toast');
  un2(); comp2.remove(); child.remove();
  fire('drop', dt('files'));
  ok(got.length === 2 && got2.length === 3, 'unregistered target gets nothing');
  return JSON.stringify(out);
})()
"""


async def main():
    web = subprocess.Popen([sys.executable, "-m", "http.server", str(WPORT), "--bind", "127.0.0.1", "--directory", WEB],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port = random.randint(40001, 60000)
    proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", f"--remote-debugging-port={port}",
                             "--remote-debugging-address=127.0.0.1", f"--user-data-dir={tempfile.mkdtemp(prefix='ham-drop-')}", "about:blank"],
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
            await cmd("Page.enable"); await cmd("Emulation.setDeviceMetricsOverride", width=1280, height=800, deviceScaleFactor=1, mobile=False); await cmd("Page.navigate", url=f"{BASE}/#/settings"); await asyncio.sleep(3)
            for theme in ("dark", "light"):
                await cmd("Runtime.evaluate", expression=f"document.documentElement.dataset.theme='{theme}'")
                r = await cmd("Runtime.evaluate", expression=TEST, awaitPromise=True, returnByValue=True)
                if "exceptionDetails" in r: print(r["exceptionDetails"]); sys.exit(1)
                lines = json.loads(r["result"]["value"]); print(f"-- {theme}"); print("\n".join(lines))
                if any(l.startswith("FAIL") for l in lines): sys.exit(1)
    finally:
        proc.terminate(); web.terminate()

asyncio.run(main())
