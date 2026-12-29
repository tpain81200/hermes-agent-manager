"""Settings, "Move conversations from one app to another": server/platform_move.py without a terminal.

Only what that tool can do safely is offered: a chat app's conversation into this app, and Undo back to where it came from.
The run is a process of its own (`python -m server.move_run`), so that stopping Hermes does not take it along. It stops the
gateway, copies every file it may touch, moves, starts the gateway and looks that it is well. Anything that fails puts the
copies back and starts Hermes again. It never begins while an agent is working, and it never interrupts one."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

from aiohttp import web

from . import app_platform as ap
from . import config, platform_move as pm, platforms
from .fsutil import atomic_write
from .hermes_store import HermesStore
from .manage import load_config

log = logging.getLogger("ham.move")

STOP_S, START_S = 90.0, 120.0
FILES = ("state.db", ".env", "config.yaml", "cron/jobs.json", "channel_directory.json", "sessions/sessions.json")
OWN_FILES = ("platform.json", "platform_move.json", "settings.json")  # of this app, in data/
ACTIONS = ("move", "undo", "recover")
BUSY = "An agent is working right now. Try again when it has finished."


# ------------------------------------------------------------------------------------------------ what stands in the way

def job_path() -> Path:
    return config.DATA_DIR / "move_job.json"


def read_job() -> dict | None:
    try:
        job = json.loads(job_path().read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if job.get("state") == "running" and not _alive(job.get("pid")):
        job["state"] = "interrupted"
    return job


def _write_job(job: dict) -> None:
    job_path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(job_path(), json.dumps(job), mode=0o600)


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def running() -> bool:
    return (read_job() or {}).get("state") == "running"


def _gateway_state() -> dict:
    try:
        d = json.loads((config.HERMES_HOME / "gateway_state.json").read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def unsupported() -> str | None:
    """Why this computer cannot do it from the app, in words for the owner."""
    if not config.ALLOW_WRITES:
        return "Changes are disabled on this deployment."
    if os.name == "nt":
        return "Moving from the app works on Linux and macOS only."
    try:
        out = ap._hermes("default", "gateway", "service-status")
        status = json.loads(out.strip().splitlines()[-1])
    except (ap.PlatformError, ValueError, IndexError):
        return "This version of Hermes does not say how its gateway runs. Update Hermes and try again."
    if not status.get("installed"):
        return ("The app cannot stop and start Hermes here: its gateway is not installed as a background service of your user "
                "(a system-wide service needs an administrator).")
    for p in config.discover_profiles():
        if p != "default" and _own_gateway(p):
            return f"The agent {p} runs a gateway of its own. Moving works with one gateway for all agents."
    return None


def _own_gateway(profile: str) -> bool:
    try:
        return _alive(json.loads((config.profile_home(profile) / "gateway.pid").read_text("utf-8"))["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def busy() -> str | None:
    """Stopping the gateway stops everybody, so every agent counts, not only the chosen ones."""
    try:
        if int(_gateway_state().get("active_agents") or 0) > 0:
            return BUSY
    except (TypeError, ValueError):
        return BUSY
    for p in config.discover_profiles():
        if not (config.profile_home(p) / "state.db").exists():
            continue
        try:
            pm.check_quiet(p)
        except pm.MoveError:
            return BUSY
        except sqlite3.Error:
            return f"The conversations of {p} could not be read just now. Try again."
    return None


def plan(source: str, agents: list[str]) -> list[dict]:
    out = []
    for p in agents:
        row = {"id": p, "label": config.PROFILE_LABELS.get(p, p), "blocker": None, "conversations": 0, "messages": 0,
               "jobs": [], "mentions": [], "env_lines": 0}
        try:
            d = pm.plan(p, source)
            row.update(conversations=len(d["sessions"]), messages=d["messages"], env_lines=d["env"],
                       jobs=[str(d["names"].get(i) or i) for i in d["jobs"]], mentions=[str(x) for x in d["mentions"]])
            if (load_config(p).get("platforms") or {}).get(source):
                row["blocker"] = f"{platforms.label(source)} is set up under `platforms` in config.yaml; only a setup in .env can be moved."
            elif not d["env"]:
                row["blocker"] = f"The setup of {platforms.label(source)} is not in this agent's .env, so it cannot be switched off."
        except (pm.MoveError, OSError, ValueError, sqlite3.Error) as exc:
            row["blocker"] = str(exc)
        out.append(row)
    return out


def overview() -> dict:
    store, records, agents = HermesStore(), pm.records(), []
    for p in config.discover_profiles():
        apps = sorted({r["platform"] for r in store.chat_routes(p)} - {ap.NAME})
        was = records.get(p)
        agents.append({"id": p, "label": config.PROFILE_LABELS.get(p, p),
                       "apps": [{"id": a, "label": platforms.label(a)} for a in apps],
                       "moved": {"source": was["source"], "label": platforms.label(was["source"]), "at": was.get("at")} if was else None})
    why = unsupported()
    job = read_job()
    if job:
        job = {k: job.get(k) for k in ("id", "action", "source", "agents", "state", "step", "error", "at")}
        job["can_recover"] = job["state"] == "interrupted" and not pm.gateway_running()
    return {"supported": why is None, "reason": why, "agents": agents, "job": job}


# ------------------------------------------------------------------------------------------------ copies, and back

def _homes(agents: list[str]) -> dict[str, Path]:
    return {"main": config.HERMES_HOME, **{p: config.profile_home(p) for p in agents}}


def snapshot(agents: list[str]) -> Path:
    d = pm.backup(agents)
    there = {}
    for name, home in _homes(agents).items():
        for rel in FILES:
            src = home / rel
            there[f"{name}/{rel}"] = src.stat().st_mode & 0o777 if src.exists() else None
        plugin = home / "plugins" / ap.NAME
        if plugin.is_dir():
            shutil.copytree(plugin, d / name / "plugin")
    for name in OWN_FILES:
        if (config.DATA_DIR / name).exists():
            shutil.copy2(config.DATA_DIR / name, d / f"own-{name}")
    atomic_write(d / "manifest.json", json.dumps({"agents": agents, "files": there}), mode=0o600)
    return d


def restore(d: Path) -> None:
    manifest = json.loads((d / "manifest.json").read_text("utf-8"))
    homes = _homes(manifest["agents"])
    for key, mode in manifest["files"].items():
        name, rel = key.split("/", 1)
        dest, src = homes[name] / rel, d / name / rel.replace("/", "_")
        if mode is None:
            if rel != "state.db":
                dest.unlink(missing_ok=True)
        elif rel == "state.db":
            a, b = sqlite3.connect(src), sqlite3.connect(dest, timeout=30)
            try:
                a.backup(b)
            finally:
                a.close(), b.close()
        else:
            atomic_write(dest.resolve(), src.read_bytes().decode("utf-8"), mode=mode)
    for name, home in homes.items():
        plugin = home / "plugins" / ap.NAME
        shutil.rmtree(plugin, ignore_errors=True)
        if (d / name / "plugin").is_dir():
            shutil.copytree(d / name / "plugin", plugin)
    for name in OWN_FILES:
        if (d / f"own-{name}").exists():
            atomic_write(config.DATA_DIR / name, (d / f"own-{name}").read_text("utf-8"), mode=0o600)
        else:
            (config.DATA_DIR / name).unlink(missing_ok=True)


# ------------------------------------------------------------------------------------------------ the run

def _wait(ok, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not ok():
        if time.monotonic() > end:
            return False
        time.sleep(0.5)
    return True


def stop_gateway() -> None:
    ap._hermes("default", "gateway", "stop")  # without --yes: Hermes itself refuses while anything is live
    if not _wait(lambda: not pm.gateway_running(), STOP_S):
        raise pm.MoveError("Hermes did not stop.")


def healthy(expect: list[str]) -> bool:
    if not pm.gateway_running():
        return False
    state = _gateway_state()
    if state.get("gateway_state") != "running":
        return False
    on = state.get("platforms") or {}
    return all((on.get(f"{p}:{ap.NAME}") or (on.get(ap.NAME) if p == "default" else None) or {}).get("state") == "connected" for p in expect)


def start_gateway(expect: list[str]) -> None:
    ap._hermes("default", "gateway", "start")
    if not _wait(lambda: healthy(expect), START_S):
        raise pm.MoveError("Hermes did not come back with the app connected." if expect else "Hermes did not come back.")


def _start_again() -> bool:
    for _ in range(3):
        try:
            start_gateway([])
            return True
        except (ap.PlatformError, pm.MoveError) as exc:
            log.error("starting Hermes again: %s", exc)
            time.sleep(2)
    return False


def _preflight(job: dict) -> None:
    if why := unsupported():
        raise pm.MoveError(why)
    if job["action"] == "recover":
        if pm.gateway_running():
            raise pm.MoveError("Hermes is running again, so the old copies are not put back over it. Use Undo instead.")
        return
    if not pm.gateway_running():
        raise pm.MoveError("Hermes is not running. Start it first, so that the move can be checked afterwards.")
    if why := busy():
        raise pm.MoveError(why)
    if job["action"] == "move":
        if blocked := [f"{r['label']}: {r['blocker']}" for r in plan(job["source"], job["agents"]) if r["blocker"]]:
            raise pm.MoveError(" ".join(blocked))
    elif missing := [p for p in job["agents"] if p not in pm.records()]:
        raise pm.MoveError(f"{', '.join(missing)} was not moved by this tool.")


def run(job: dict) -> dict:
    def step(text: str) -> None:
        job["step"] = text
        _write_job(job)
        log.info("%s", text)

    agents, action = job["agents"], job["action"]
    stopped, copies, changed = False, None, False
    try:
        step("Checking")
        _preflight(job)
        if action == "recover":
            step("Putting everything back")
            restore(Path(job["snapshot"]))
            step("Starting Hermes")
            if not _start_again():
                raise pm.MoveError("Hermes did not start. Start it with: hermes gateway start")
            job.update(state="rolled_back", step="Everything is as it was before")
            _write_job(job)
            return job
        step("Stopping Hermes")
        stopped = True  # from here on it is started again, whatever happens
        stop_gateway()
        for p in pm.config.discover_profiles():
            if (config.profile_home(p) / "state.db").exists():
                pm.check_quiet(p)  # something may have come in just before it stopped
        step("Making copies")
        copies = snapshot(agents)
        job["snapshot"] = str(copies)
        changed = True
        for p in agents:
            step(f"{'Moving' if action == 'move' else 'Moving back'} {config.PROFILE_LABELS.get(p, p)}")
            if action == "move":
                pm.move(p, job["source"])
            else:
                pm.undo(p)
        step("Starting Hermes")
        start_gateway(agents if action == "move" else [])
        job.update(state="done", step="Done")
    except BaseException as exc:  # also being told to end: never leave Hermes stopped or half moved
        log.exception("the move failed")
        job["error"] = str(exc) or "The run was ended."
        state, after = "failed", "Nothing was changed."
        try:
            if changed:
                step("Something went wrong: putting everything back")
                if pm.gateway_running():
                    stop_gateway()
                restore(copies)
                state, after = "rolled_back", "Everything is as it was before."
        except Exception as again:  # noqa: BLE001
            log.exception("putting back failed")
            after = f"Putting back failed too ({again}). The copies are in {copies}."
        if stopped and not pm.gateway_running() and not _start_again():
            after += " Hermes is stopped: start it with `hermes gateway start`."
        job.update(state=state, step=after)
    _write_job(job)
    return job


def launch(action: str, source: str, agents: list[str]) -> dict:
    """Starts the run in a session of its own and returns at once."""
    old = read_job()
    if old and old["state"] == "running":
        raise pm.MoveError("A move is running already.")
    job = {"id": uuid.uuid4().hex, "action": action, "source": source, "agents": agents, "state": "running", "step": "Starting",
           "error": None, "at": time.time(), "pid": os.getpid()}
    if action == "recover":
        if not old or old["state"] != "interrupted" or not old.get("snapshot"):
            raise pm.MoveError("There is no interrupted move to put back.")
        job.update(source=old.get("source"), agents=old["agents"], snapshot=old["snapshot"])
    _write_job(job)
    fd = os.open(config.DATA_DIR / "move.log", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        child = subprocess.Popen([sys.executable, "-m", "server.move_run", job["id"]], cwd=Path(__file__).resolve().parent.parent,
                                 stdin=subprocess.PIPE, stdout=fd, stderr=fd, start_new_session=True)
    finally:
        os.close(fd)
    job["pid"] = child.pid
    _write_job(job)
    child.stdin.close()  # it waits for this, so that it never writes before we have
    return job


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    def end(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)  # once is enough: the putting back must finish
        raise SystemExit("The run was ended.")

    signal.signal(signal.SIGTERM, end)
    for sig in (signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, signal.SIG_IGN)
    sys.stdin.read()
    job = json.loads(job_path().read_text("utf-8"))
    if [job["id"]] != argv or job["state"] != "running":
        return 2
    job["pid"] = os.getpid()
    return 0 if run(job)["state"] == "done" else 1


# ------------------------------------------------------------------------------------------------ for the page

def _jerr(message: str, status: int = 409):
    return web.json_response({"error": message}, status=status)


async def get_overview(request):
    return web.json_response(await asyncio.to_thread(overview))


async def _wanted(request) -> tuple[dict, str, list[str]]:
    """(body, source app, agents), checked."""
    try:
        body = await request.json()
        action = body.get("action", "move")
        source = str(body.get("source") or "").lower()
        agents = body.get("agents") or []
        known = config.discover_profiles()
        if action != "recover" and not (isinstance(agents, list) and agents and all(a in known for a in agents)):
            raise ValueError("Choose the agents.")
        if action == "move" and (not platforms.is_chat(source) or source == ap.NAME):
            raise ValueError("Choose the chat app to move from. Moving is only possible into this app.")
        if action not in ACTIONS:
            raise ValueError("unknown action")
    except (AttributeError, TypeError, UnicodeDecodeError) as exc:
        raise ValueError("JSON object expected") from exc
    return body, source, list(dict.fromkeys(agents))


async def post_plan(request):
    try:
        _, source, agents = await _wanted(request)
    except ValueError as exc:
        return _jerr(str(exc), 400)
    rows = await asyncio.to_thread(plan, source, agents)
    return web.json_response({"agents": rows, "working": await asyncio.to_thread(busy),
                              "reason": await asyncio.to_thread(unsupported)})


async def post_start(request):
    try:
        body, source, agents = await _wanted(request)
    except ValueError as exc:
        return _jerr(str(exc), 400)
    if body.get("confirm") is not True:
        return _jerr("Confirm the move first.", 400)
    action = body.get("action", "move")
    async with request.app["move_lock"]:
        why = await asyncio.to_thread(unsupported)
        if why is None and action != "recover":
            why = await asyncio.to_thread(busy)
        if why:
            return _jerr(why)
        try:
            await asyncio.to_thread(launch, action, source, agents)
        except (pm.MoveError, OSError) as exc:
            return _jerr(str(exc))
    log.info("%s of conversations started: %s %s", action, source, " ".join(agents))
    return web.json_response(await asyncio.to_thread(overview), status=202)


def register(app: web.Application) -> None:
    app["move_lock"] = asyncio.Lock()
    app.router.add_get("/api/platform-move", get_overview)
    app.router.add_post("/api/platform-move/plan", post_plan)
    app.router.add_post("/api/platform-move/start", post_start)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
