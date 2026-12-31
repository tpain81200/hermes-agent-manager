"""A real server instance on invented data, for screenshots and for trying the clients. Nothing reaches an agent, a chat app
or the internet: the gateway is scripted and Fish Audio is a tone generator.

Usage: .venv/bin/python tests/demo_server.py PORT     (password: demo-password-123; Ctrl-C or a TERM signal ends it)

Whatever is sent to an agent gets a short scripted reply. A message with the word "slow" takes 12 seconds, so that there is
time to hang up a call or to press Stop. A message with the word "approve" asks for an approval first."""
import asyncio
import json
import math
import os
import signal
import sqlite3
import struct
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = int(sys.argv[1])
TMP = Path(tempfile.mkdtemp(prefix="ham-demo-"))
HOME = TMP / "hermes"
os.environ.update(HAM_HERMES_HOME=str(HOME), HAM_DATA_DIR=str(TMP / "data"), HAM_CLAUDE_DIR=str(TMP / "claude"), HAM_HOST="127.0.0.1",
                  HAM_PORT=str(PORT), HAM_BACKUP_DIR=str(TMP / "backups"), HAM_TAILSCALE="0", HAM_UPDATE_CHECK=os.environ.get("HAM_UPDATE_CHECK", "0"), HAM_TIMEZONE="UTC", HAM_GATEWAY_UNIT="none",
                  HAM_CRONTAB_FILE="/dev/null", HAM_OWNER_INPUT_DIR=str(TMP / "oi"))
sys.path.insert(0, str(ROOT))

from aiohttp import web  # noqa: E402

from server import app as appmod, auth, live, settings  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402

PASSWORD = "demo-password-123"
NOW = time.time()
SAY = "Basil and mint today. Both pots like damp soil. Thyme can wait until the weekend."


def u(t):
    return ("user", t, None, None, None)


def a(t):
    return ("assistant", t, None, None, None)


def call(cid, name, args):
    return ("assistant", "", json.dumps([{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]), None, None)


def res(cid, name, t):
    return ("tool", t, None, name, cid)


def home(profile):
    d = HOME if profile == "default" else HOME / "profiles" / profile
    d.mkdir(parents=True, exist_ok=True)
    return d


def add(profile, role, text, sid, at=None):
    con = sqlite3.connect(home(profile) / "state.db")
    con.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)", (sid, role, text, at or time.time()))
    con.execute("UPDATE sessions SET last_activity_at=?, message_count=message_count+1 WHERE id=?", (time.time(), sid))
    con.commit()
    con.close()


def db(profile, sessions=(), routes=()):
    con = sqlite3.connect(home(profile) / "state.db")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, source TEXT, chat_type TEXT, session_key TEXT, parent_session_id TEXT, title TEXT,
            message_count INTEGER, started_at REAL, ended_at REAL, end_reason TEXT, last_activity_at REAL, hidden INTEGER DEFAULT 0, chat_id TEXT, user_id TEXT,
            archived INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL, tool_calls TEXT,
            tool_name TEXT, tool_call_id TEXT, display_kind TEXT, display_metadata TEXT, active INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS gateway_routing (scope TEXT, session_key TEXT, entry_json TEXT, updated_at REAL);""")
    for sid, source, title, age, msgs in sessions:
        t = NOW - age
        con.execute("INSERT INTO sessions (id, source, chat_type, title, message_count, started_at, last_activity_at) VALUES (?,?,?,?,?,?,?)",
                    (sid, source, "dm" if source == "telegram" else None, title, len(msgs), t - 300, t))
        for i, (role, text, calls, tool, cid) in enumerate(msgs):
            con.execute("INSERT INTO messages (session_id, role, content, timestamp, tool_calls, tool_name, tool_call_id) VALUES (?,?,?,?,?,?,?)",
                        (sid, role, text, t - 20 * (len(msgs) - i), calls, tool, cid))
    for key, sid in routes:
        con.execute("INSERT INTO gateway_routing VALUES ('', ?, ?, ?)", (key, json.dumps({"session_id": sid}), NOW))
    con.commit()
    con.close()


JOBS = {"atlas": [
    {"id": "a1b2c3d4", "name": "Morning weather", "prompt": "Look up today's weather and write **two sentences** about it.\n\n- Mention rain\n- Mention wind",
     "schedule": {"kind": "cron", "expr": "0 7 * * *"}, "deliver": "telegram", "enabled": True, "state": "scheduled", "next_run_at": NOW + 7200,
     "last_run_at": NOW - 79200, "last_status": "ok", "skills": ["weather"]},
    {"id": "b2c3d4e5", "name": "Weekly shopping list", "prompt": "Make the shopping list.", "schedule": {"kind": "cron", "expr": "0 9 * * 6"},
     "deliver": "telegram", "enabled": False, "state": "paused", "last_run_at": NOW - 86400 * 6, "last_status": "ok", "skills": []}],
    "nova": [{"id": "c3d4e5f6", "name": "Spanish word of the day", "prompt": "Send one Spanish word.", "schedule": {"kind": "cron", "expr": "30 8 * * 1-5"},
              "deliver": "telegram", "enabled": True, "state": "scheduled", "next_run_at": NOW + 40000, "last_status": "error",
              "last_error": "The model did not answer in time.", "failure_streak": 1, "skills": []}]}
SKILLS = [("weather", "Look up the weather for a place.", "daily"), ("shopping-list", "Keep a shopping list and sort it by shop.", "daily"),
          ("pdf-tools", "Read, merge and split PDF files.", "documents"), ("hermes-agent", "Use and configure Hermes Agent.", "hermes")]
PLUGINS = [("notes", "Notes", "Quick notes the agent can search.", True, ["note_add", "note_find"]), ("chess", "Chess", "Play chess in the chat.", False, ["chess_move"])]


class Bridge(GatewayBridge):
    def __init__(self):
        super().__init__()
        self.connected, self.connected_at, self.turns, self.asked = True, NOW - 7200, {}, {}

    def start(self):
        pass

    async def stop(self):
        pass

    async def call(self, method, params, timeout=30):
        p, sid = params.get("profile"), params.get("session_id")
        if method == "session.create":
            sid = f"new_{int(time.time() * 1000)}"
            db(p, [(sid, "gui", params.get("title") or "New conversation", 0, [])])
            return {"session_id": sid}
        if method == "session.resume":
            return {"session_id": sid, "subscription_id": "sub", "execution_generation": 1, "running": sid in self.turns}
        if method == "session.list":
            return {"sessions": [{"session_id": s, "running": True} for s in self.turns]}
        if method == "plugins.manage":
            return {"plugins": [{"key": k, "name": n, "version": "1.0", "source": "bundled", "description": d, "status": "enabled" if on else "disabled", "tools": t}
                                for k, n, d, on, t in PLUGINS]}
        if method == "prompt.submit":
            self.turns[sid] = asyncio.create_task(self.answer(p, sid, params["text"]))
            return {"admission_id": f"a{int(time.time() * 1000)}", "status": "accepted"}
        if method == "approval.respond":
            self.asked.pop(params["prompt_id"]).set_result(params["choice"])
            return {"ok": True}
        if method == "session.interrupt" and sid in self.turns:
            self.turns.pop(sid).cancel()
            await self.event(sid, "message.complete", {"text": "", "status": "interrupted"})
        return {}

    async def event(self, sid, kind, payload=None):
        await self._on_event({"session_id": sid, "type": kind, "payload": payload or {}, "execution_generation": 1})

    async def answer(self, p, sid, text):
        add(p, "user", text, sid)
        await asyncio.sleep(0.4)
        await self.event(sid, "message.start")
        if "slow" in text.lower():
            await self.event(sid, "tool.start", {"tool_id": "t1", "name": "web_search", "args": {"query": "herbs"}, "context": "herbs"})
            await asyncio.sleep(12)
            await self.event(sid, "tool.complete", {"tool_id": "t1", "name": "web_search", "result": "done"})
        if "approve" in text.lower():
            pid = f"p{int(time.time() * 1000)}"
            self.asked[pid] = asyncio.get_running_loop().create_future()
            await self.event(sid, "approval.request", {"prompt_id": pid, "command": "water-the-garden --all", "description": "Water all pots", "choices": ["once", "deny"]})
            await self.asked[pid]
            await self.event(sid, "approval.settled", {"prompt_id": pid})
        for w in SAY.split(" "):
            await self.event(sid, "message.delta", {"text": w + " "})
            await asyncio.sleep(0.03)
        add(p, "assistant", SAY, sid)
        self.turns.pop(sid, None)
        await self.event(sid, "message.complete", {"text": SAY, "status": "complete"})

    async def rest(self, method, path, *, profile=None, body=None, **kw):
        if path.endswith("transcribe"):
            return {"transcript": os.environ.get("DEMO_HEARD", "Which herbs should I water today?")}
        if path == "/api/cron/jobs":
            return {"jobs": JOBS.get(profile, [])}
        if path == "/api/skills":
            return {"skills": [{"name": n, "description": d, "category": c, "enabled": n != "pdf-tools", "locked": False, "provenance": "bundled"} for n, d, c in SKILLS]}
        if path == "/api/tools/toolsets":
            return {"toolsets": [{"name": n, "description": f"The {n} tools.", "available": n != "browser"} for n in ("web", "files", "terminal", "browser", "memory")]}
        if path == "/api/mcp/servers":
            return {"servers": [{"name": "calendar", "transport": "http", "enabled": True, "url": "https://calendar.example.com/mcp"}]}
        if path == "/api/messaging/platforms":
            return {"platforms": [{"id": "telegram", "name": "Telegram", "enabled": True, "configured": True, "state": "connected"},
                                  {"id": "discord", "name": "Discord", "enabled": False, "configured": False}]}
        if path.startswith("/api/skills/hub/official"):
            return {"skills": [{"name": "recipe-book", "description": "Save and search recipes.", "category": "home", "source": "official",
                                "trust_level": "official", "identifier": "official/recipe-book"}]}
        return {}


def claude(name, title, cwd, turns, age):
    d = TMP / "claude" / "projects" / cwd.replace("/", "-")
    d.mkdir(parents=True, exist_ok=True)
    rows = [{"type": "ai-title", "aiTitle": title}]
    for i, (role, content) in enumerate(turns):
        t = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(NOW - age - 30 * (len(turns) - i)))
        msg = {"role": role, "content": content} | ({"id": f"m{i}", "model": "claude-demo"} if role == "assistant" else {})
        rows.append({"type": role, "uuid": f"{name}-{i}", "timestamp": t, "cwd": cwd, "entrypoint": "cli", "sessionId": name, "gitBranch": "main", "message": msg})
    f = d / f"{name}.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    os.utime(f, (NOW - age, NOW - age))


def fill():
    garden = [
        u("Can you help me plan a small herb garden for the balcony?"),
        a("Happy to. A sunny balcony suits these well:\n\n- **Basil**: warm spot, water often\n- **Thyme**: full sun, let it dry out\n- **Mint**: its own pot, it spreads fast\n\nHow many pots do you have room for?"),
        u("Four. Can you check the weather for the weekend?"),
        call("c1", "web_search", {"query": "weekend weather forecast"}), res("c1", "web_search", "Sunny, 21 degrees, light wind"),
        a("Sunny and mild, about 21 °C. A good weekend for planting. With four pots I would take basil, thyme, mint and parsley."),
        u("Great. Write me a short shopping list."),
        a("**Shopping list**\n\n1. Four pots with drainage holes\n2. Potting soil, 20 litres\n3. Seedlings: basil, thyme, mint, parsley\n4. A small watering can\n\n"
          "| Herb | Water |\n| --- | --- |\n| Basil | daily |\n| Thyme | weekly |\n\n```python\npots = 4\nprint(pots * 5, \"litres of soil\")\n```")]
    db("default", [("old_1", "cli", "Book club questions", 172800, [u("Give me three questions for book club."), a("1. Which character changed most?\n2. What would you cut?")])],
       [("agent:atlas:telegram:dm:1", "atlas_1"), ("agent:nova:telegram:dm:1", "nova_1")])
    db("atlas", [("atlas_1", "telegram", "Balcony herb garden", 120, garden),
                 ("atlas_2", "cli", "Pancake recipe", 86400, [u("A simple pancake recipe, please."), a("Flour, egg, milk and a pinch of salt.")])])
    db("nova", [("nova_1", "telegram", "Study plan", 3600, [u("Help me practise Spanish this week."), a("Ten minutes a day. **Monday:** greetings. *Tuesday:* food words.")])])
    for p, model in (("default", "demo/small"), ("atlas", "demo/large"), ("nova", "demo/large")):
        (home(p) / "config.yaml").write_text(
            f"model:\n  default: {model}\n  provider: demo\ntimezone: UTC\napprovals:\n  mode: manual\nplatform_toolsets:\n  telegram: [web, files, memory]\n"
            "  cron: [web]\nknown_builtin_toolsets:\n  telegram: [web, files, terminal, browser, memory]\n  cron: [web, files]\n")
        m = home(p) / "memories"
        m.mkdir(exist_ok=True)
        (m / "MEMORY.md").write_text("The balcony faces south.\n§\nFour herb pots, planted in spring.")
        (m / "USER.md").write_text("Likes short answers.")
        for n, d, c in SKILLS[:3]:
            s = home(p) / "skills" / c / n
            s.mkdir(parents=True, exist_ok=True)
            (s / "SKILL.md").write_text(f"---\nname: {n}\ndescription: {d}\n---\n\n# {n}\n\n1. Read the question.\n2. Answer briefly.\n")
    out = home("atlas") / "cron" / "output" / "a1b2c3d4"
    out.mkdir(parents=True)
    (out / (time.strftime("%Y-%m-%d_07-00-05", time.gmtime(NOW - 79200)) + ".md")).write_text(
        "# Cron Job: Morning weather\n\n**Status:** ok\n\n## Prompt\n\nLook up the weather.\n\n## Response\n\nSunny and mild, 21 °C. Light wind from the south.\n")
    logs = HOME / "logs"
    logs.mkdir()
    (logs / "gateway.log").write_text("".join(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(NOW - 600 + i * 30))},000 {lvl} gateway: {t}\n" for i, (lvl, t) in enumerate(
        [("INFO", "Gateway started"), ("INFO", "telegram connected"), ("WARNING", "Slow answer from the model (8.2 s)"), ("INFO", "Turn finished"), ("ERROR", "Job failed: no answer in time")])))
    (HOME / "gateway_state.json").write_text(json.dumps({"pid": os.getpid(), "gateway_state": "running", "code_version": "1.0.0", "updated_at": NOW,
        "served_profiles": ["default", "atlas", "nova"], "platforms": {f"{p}:telegram": {"state": "connected", "updated_at": "2026-01-01T08:00:00"} for p in ("atlas", "nova")}}))

    def jsonl(p, rows):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    talk = [("user", "Hi Nova, can you suggest a Spanish name for the herb garden?"), ("agent", "**El jardín pequeño** means the little garden."),
            ("user", "Lovely. How is it pronounced?"), ("agent", "el har-DEEN peh-KEH-nyo.")]
    rows = [{"ts": NOW - 5000 + 40 * i, "role": r, "text": t, "task_id": f"t{i // 2}"} for i, (r, t) in enumerate(talk)]
    for p, way, peer in (("atlas", "outbound", "nova"), ("nova", "inbound", "atlas")):
        jsonl(home(p) / "a2a_conversations" / "line-atlas-nova.jsonl", rows)
        jsonl(home(p) / "a2a_audit.jsonl", [{"ts": NOW - 5000 + 80 * i, "direction": way, "peer": peer, "task_id": f"t{i}", "summary": "talk"} for i in range(2)])

    claude("11111111-1111-4111-8111-111111111111", "Add a dark mode to the recipe site", "/home/demo/recipe-site", [
        ("user", "Add a dark mode switch to the recipe site."),
        ("assistant", [{"type": "text", "text": "I'll look at the style sheet first."}, {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": "/home/demo/recipe-site/style.css"}}]),
        ("user", [{"type": "tool_result", "tool_use_id": "tu1", "content": "body { background: white; color: black }"}]),
        ("assistant", [{"type": "tool_use", "id": "tu2", "name": "Edit", "input": {"file_path": "/home/demo/recipe-site/style.css", "old_string": "background: white", "new_string": "background: var(--bg)"}}]),
        ("user", [{"type": "tool_result", "tool_use_id": "tu2", "content": "The file was updated."}]),
        ("assistant", [{"type": "text", "text": "Done. The switch is in the header and **remembers your choice**."}])], 1800)
    claude("22222222-2222-4222-8222-222222222222", "Rename the photo folders", "/home/demo/photos", [
        ("user", "Rename the photo folders to year-month."), ("assistant", [{"type": "text", "text": "Renamed 14 folders."}])], 90000)


async def main():
    fill()

    async def tts(request):
        await request.read()
        rate, out = 44100, bytearray()
        for i in range(rate * 3):  # a voice-like tone: swelling syllables
            t = i / rate
            out += struct.pack("<h", int(9000 * abs(math.sin(math.pi * 3 * t)) * (math.sin(2 * math.pi * 180 * t) + .4 * math.sin(2 * math.pi * 540 * t)) / 1.4))
        return web.Response(body=bytes(out))

    async def models(request):
        return web.json_response({"items": [{"_id": "0" * 32, "title": "Calm narrator", "languages": ["en"]}, {"_id": "1" * 32, "title": "Bright reader", "languages": ["en", "es"]}]})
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
    app = appmod.make_app(PORT)
    r2 = web.AppRunner(app)
    await r2.setup()
    await web.TCPSite(r2, "127.0.0.1", PORT).start()
    print(f"ready http://127.0.0.1:{PORT} pid {os.getpid()} setup {auth.setup_code()}", flush=True)
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)
    await stop.wait()
    await r2.cleanup()
    await r1.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
