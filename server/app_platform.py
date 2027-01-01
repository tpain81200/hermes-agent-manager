"""The app as a chat platform of its own in Hermes: no Signal, Telegram or other chat app is needed (docs/PLATFORM.md).

plugin/ham is a Hermes platform plugin. An agent that has it gets a conversation `ham:owner`, and everything Hermes sends to a
chat app then arrives here: replies, results of background work, scheduled reports, files, "back online". This module

  - turns it on and off for an agent (./ham platform on|off|status), and by itself for agents without any chat app
    after ./install.sh has said so (data/platform.json, "auto"),
  - asks the plugin to open the conversation when that is needed, and
  - picks up what the plugin kept (<agent>/plugin-data/ham/outbox). What is in the conversation is told by server/news.py;
    here only what is not there is told, and files are put next to the message they came with.

    python -m server.app_platform on|off|status|auto [agent...]
"""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import config, live, platforms, settings
from .fsutil import atomic_write
from .manage import config_summary, load_config

log = logging.getLogger("ham.platform")

NAME = "ham"
SOURCE = config.APP_DIR / "plugin" / NAME
OPENING = "[Hermes Agent Manager opened this conversation]"   # the same words as in plugin/ham/__init__.py
OPENED = "This conversation is now in the app."
ENV = {"HAM_HOME_CHANNEL": "owner", "HAM_ALLOWED_USERS": "owner"}
# (key, value): reports become part of the conversation; /new works at once, its question can only be answered in a chat app
WANTED = (("cron.mirror_delivery", True), ("approvals.destructive_slash_confirm", False))
LOOK_S, WAIT_S = 1.0, 6.0   # a reply is stored about when it is sent
OLD_S = 7 * 86400           # what was sent while the app was off is still told for a week
ASK_S = 290                 # Hermes waits five minutes for an answer
FILE_BASE = 100             # index of files that are not named in the message itself


class PlatformError(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------ on and off

def state_path() -> Path:
    return config.DATA_DIR / "platform.json"


def read_state() -> dict:
    try:
        d = json.loads(state_path().read_text("utf-8"))
        if isinstance(d, dict):
            return {"auto": d.get("auto") is True, "agents": d.get("agents") if isinstance(d.get("agents"), dict) else {},
                    "off": [x for x in d.get("off") or [] if isinstance(x, str)]}
    except (OSError, ValueError):
        pass
    return {"auto": False, "agents": {}, "off": []}


def write_state(state: dict) -> None:
    state_path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(state_path(), json.dumps(state, indent=1), mode=0o600)


def folder(profile: str) -> Path:
    return config.profile_home(profile) / "plugins" / NAME


def data_dir(profile: str) -> Path:
    return config.profile_home(profile) / "plugin-data" / NAME


def is_on(profile: str) -> bool:
    return _loaded(profile) and bool(settings._env_line(config.profile_home(profile) / ".env", "HAM_HOME_CHANNEL"))


def _loaded(profile: str) -> bool:
    plugins = load_config(profile).get("plugins")
    enabled = plugins.get("enabled") if isinstance(plugins, dict) else None
    return isinstance(enabled, list) and NAME in enabled and (folder(profile) / "plugin.yaml").is_file()


def other_apps(profile: str) -> list[str]:
    return [p for p in config_summary(profile)["platforms"] if p != NAME and platforms.is_chat(p)]


def _hermes(profile: str, *args: str) -> str:
    exe = os.environ.get("HAM_HERMES_BIN") or shutil.which("hermes") or str(config.HOME / ".local" / "bin" / "hermes")
    try:
        r = subprocess.run([exe, "-p", profile, *args], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                           env={**os.environ, "HERMES_HOME": str(config.HERMES_HOME)})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PlatformError(f"hermes could not be run: {exc}") from exc
    if r.returncode:
        raise PlatformError((r.stderr or r.stdout).strip()[-400:] or f"hermes {' '.join(args)} failed")
    return r.stdout


def _value(profile: str, key: str):
    d = load_config(profile)
    for k in key.split("."):
        d = d.get(k) if isinstance(d, dict) else None
    return d


def _env_text(path: Path, values: dict) -> str:
    """The file with these lines changed or added, or (None) removed. Every other line stays as it is."""
    try:
        lines = path.read_text("utf-8").splitlines(keepends=True)
    except FileNotFoundError:
        lines = []
    kept = [x for x in lines if x.strip().removeprefix("export ").partition("=")[0].strip() not in values]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    return "".join(kept) + "".join(f"{k}={v}\n" for k, v in values.items() if v is not None)


def _write_env(profile: str, values: dict) -> None:
    path = config.profile_home(profile) / ".env"
    atomic_write(path.resolve(), _env_text(path, values), mode=(path.stat().st_mode & 0o777) if path.exists() else 0o600)


def _copy_plugin(profile: str) -> None:
    dest = folder(profile)
    dest.parent.mkdir(parents=True, exist_ok=True)
    new = dest.with_name(f".{NAME}.new")
    shutil.rmtree(new, ignore_errors=True)
    shutil.copytree(SOURCE, new, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.rmtree(dest, ignore_errors=True)
    new.rename(dest)


def turn_on(profile: str) -> None:
    if profile not in config.discover_profiles():
        raise PlatformError(f"there is no agent {profile}")
    state = read_state()
    before = state["agents"].get(profile, {}).get("before") or {k: _value(profile, k) for k, _ in WANTED}
    state["agents"][profile] = {"before": before, "at": time.time()}
    state["off"] = [p for p in state["off"] if p != profile]
    write_state(state)
    if profile != "default" and not _loaded("default"):
        # Hermes reads who talks where before it loads the plugins of the other agents. An app it does not know by then is
        # skipped, and with it the settings of that chat. So the main profile gets the plugin too, but no chat.
        _copy_plugin("default")
        _hermes("default", "plugins", "enable", NAME)
    _copy_plugin(profile)
    _write_env(profile, ENV)
    for key, value in WANTED:
        if _value(profile, key) is not value:
            _hermes(profile, "config", "set", key, str(value).lower())
    _hermes(profile, "plugins", "enable", NAME)


def _remove(profile: str) -> None:
    if folder(profile).exists():
        _hermes(profile, "plugins", "disable", NAME)
        shutil.rmtree(folder(profile))


def turn_off(profile: str) -> None:
    """Hermes keeps the conversation; without the plugin it can be read, not continued."""
    state = read_state()
    before = state["agents"].pop(profile, {}).get("before") or {}
    needed = any(is_on(p) for p in config.discover_profiles() if p != profile)
    if not (profile == "default" and needed):
        _remove(profile)
    if profile != "default" and not needed:
        _remove("default")
    for key, value in before.items():
        if value is None:
            _hermes(profile, "config", "unset", key)
        elif _value(profile, key) != value:
            _hermes(profile, "config", "set", key, str(value).lower())
    _write_env(profile, dict.fromkeys(ENV))
    if profile not in state["off"]:
        state["off"].append(profile)
    write_state(state)


def due() -> list[str]:
    """Agents that get it by themselves: only after the installer said so, without any chat app, and not turned off by hand."""
    from . import move_run
    state = read_state()
    if not state["auto"] or move_run.running():
        return []
    return [p for p in config.discover_profiles() if p not in state["off"] and not is_on(p) and not other_apps(p)]


def update_copies() -> None:
    """After an update of the app: the same plugin for every agent that has it. The gateway is not restarted."""
    want = {f.name: f.read_bytes() for f in SOURCE.iterdir() if f.is_file()}
    for p in config.discover_profiles():
        if _loaded(p):
            have = {f.name: f.read_bytes() for f in folder(p).iterdir() if f.is_file()}
            if any(have.get(k) != v for k, v in want.items()):
                _hermes(p, "plugins", "disable", NAME)  # Hermes loads new code only when a plugin is turned on
                try:
                    _copy_plugin(p)
                finally:
                    _hermes(p, "plugins", "enable", NAME)
                log.info("updated the plugin of %s", p)


# ------------------------------------------------------------------------------------------------ the conversation

def route_key(profile: str) -> str:
    return f"agent:{'main' if profile == 'default' else profile}:{NAME}:dm:owner"


def needs_opening(profile: str) -> bool:
    """Hermes gives results of background work back only to a conversation that something came into through its platform.
    What the owner writes goes in through the app instead, so the plugin opens the conversation once. This looks for that
    record, back through /new and compression, the way Hermes does."""
    try:
        con = sqlite3.connect(f"file:{config.HERMES_HOME / 'state.db'}?mode=ro", uri=True, timeout=3)
        try:
            row = con.execute("SELECT entry_json FROM gateway_routing WHERE session_key=? ORDER BY updated_at DESC LIMIT 1",
                              (route_key(profile),)).fetchone()
        finally:
            con.close()
        if row is None:
            return True
        sid = json.loads(row[0]).get("session_id")
        con = sqlite3.connect(f"file:{config.profile_home(profile) / 'state.db'}?mode=ro", uri=True, timeout=3)
        try:
            for _ in range(60):
                if con.execute("SELECT 1 FROM session_admissions WHERE target_session_id=? AND principal_id LIKE 'messaging:%' "
                               "AND instr(principal_id, ?) > 0 LIMIT 1", (sid, f'"{NAME}"')).fetchone():
                    return False
                up = con.execute("SELECT parent_session_id FROM sessions WHERE id=?", (sid,)).fetchone()
                if not up or not up[0]:
                    return True
                sid = up[0]
        finally:
            con.close()
        return True
    except (sqlite3.Error, ValueError, AttributeError):
        return False  # Hermes is not ready: look again later


def ask_opening(profile: str) -> None:
    d = data_dir(profile)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    (d / "open").touch(mode=0o600)


# ------------------------------------------------------------------------------------------------ what was sent

_seen_dirs: dict[Path, tuple[float, list[dict]]] = {}


def items(profile: str) -> list[dict]:
    """What the plugin kept, oldest first; each with `name`, its file name."""
    d = data_dir(profile) / "outbox"
    try:
        stamp = d.stat().st_mtime_ns
    except OSError:
        return []
    hit = _seen_dirs.get(d)
    if hit and hit[0] == stamp:
        return hit[1]
    known = {i["name"]: i for i in hit[1]} if hit else {}
    out = []
    for f in sorted(d.glob("*.json")):
        item = known.get(f.name)
        if item is None:
            try:
                item = {**json.loads(f.read_text("utf-8")), "name": f.name}
                float(item["at"])
            except (OSError, ValueError, TypeError, KeyError):
                continue
        out.append(item)
    _seen_dirs[d] = (stamp, out)
    return out


def _files(profile: str) -> list[dict]:
    return [i for i in items(profile) if isinstance(i.get("file"), dict)]


def _named(row: dict, item: dict) -> dict | None:
    """The attachment of this row that is this file: the agent wrote MEDIA:<path> in its reply."""
    if not -5 <= item["at"] - (row.get("ts") or 0) <= 900:
        return None
    base = os.path.basename(str(item["file"].get("source") or ""))
    return next((m for m in row.get("media") or [] if base and m["i"] < FILE_BASE and m.get("name") == base[:80]), None)


def _goes_with(row: dict, item: dict) -> bool:
    """`send_message` and reports: the words are stored just after the file was sent, without its name."""
    return row.get("role") == "assistant" and not row.get("tool_calls") and 0 <= (row.get("ts") or 0) - item["at"] + 1 <= 6


def add_files(profile: str, rows: list[dict]) -> list[dict]:
    files = _files(profile)
    if not files or not rows:
        return rows
    named = set()  # the same file can be sent again later: each mention stands for one of them
    for item in files:
        hit = next(((r["id"], m["i"]) for r in rows if (m := _named(r, item)) and (r["id"], m["i"]) not in named), None)
        if hit:
            named.add(hit)
            continue
        row = next((r for r in rows if _goes_with(r, item)), None)
        if row is not None:
            kind = item["file"].get("kind")
            row.setdefault("media", []).append({
                "i": FILE_BASE + sum(m["i"] >= FILE_BASE for m in row["media"]), "name": str(item["file"].get("name") or "file"),
                "kind": {"image": "image", "voice": "audio"}.get(kind, "file"), "fetchable": bool(item["file"].get("file")), "id": item["id"]})
    return rows


def file_of(profile: str, row: dict, index: int) -> tuple[Path, str] | None:
    """(kept copy, its name) of an attachment that add_files showed or that the reply names."""
    media = next((m for m in row.get("media") or [] if m.get("i") == index), None)
    if media is None:
        return None
    item = next((i for i in _files(profile) if i["id"] == media.get("id")), None) if index >= FILE_BASE else \
        next((i for i in _files(profile) if _named(row, i) is media), None)
    if item is None or not item["file"].get("file"):
        return None
    root = (data_dir(profile) / "files").resolve()
    path = (root / item["file"]["file"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    return path, str(item["file"].get("name") or path.name)


def content_type(name: str) -> str:
    """Only pictures, sound and PDF are shown by a browser; everything else is a download."""
    guess = mimetypes.guess_type(name)[0] or ""
    return guess if guess.startswith(("audio/", "video/")) or guess in (
        "image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf") else "application/octet-stream"


def _letters(text) -> str:
    return re.sub(r"[\W_]+", "", live.plain(str(text or ""))).lower()


def read_ask(text: str) -> tuple[str, str]:
    """(what is asked, the reasons) from the words Hermes writes for a chat app: a heading, how to answer, notes, and the
    command or the jobs between ``` marks. Up to the LAST closing mark: a command can hold such marks itself, and a card must not
    leave out part of what is approved."""
    m = re.search(r"^```[^\n]*\n(.*)\n?```\s*$", text, re.S | re.M)
    head = re.sub(r"[*_⚠️]+", "", text.strip().splitlines()[0]).strip() if text.strip() else ""
    rest = text[:m.start()] + text[m.end():] if m else ""
    notes = [x.strip() for x in rest.strip().splitlines()[1:] if x.strip() and "/approve" not in x and "If you don't answer" not in x]
    return (m[1].strip() if m else text.strip()), "\n".join([head, *notes])


class Courier:
    def __init__(self, app):
        self.app = app
        self.first = False
        self.asked: dict[str, float] = {}
        self.told: dict[str, str] = {}
        self.auto_at, self.started = 0.0, time.time()
        self.bad: dict[str, float] = {}

    def _told_path(self) -> Path:
        return config.DATA_DIR / "platform_seen.json"

    def _load(self) -> None:
        try:
            d = json.loads(self._told_path().read_text("utf-8"))
            self.told = {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.told, self.first = {}, True

    def _known(self, profile: str, item: dict) -> tuple[bool, str]:
        """(is it in the conversation, that conversation)"""
        s = self.app["store"].chat_session(profile)
        if not s:
            return False, ""
        rows = self.app["store"].messages(profile, s["id"], limit=60)  # its files are already with them
        if isinstance(item.get("file"), dict):
            return any(m.get("id") == item["id"] for r in rows for m in r.get("media") or []) or any(_named(r, item) for r in rows), s["id"]
        piece = _letters(item.get("text"))[:80]
        return not piece or any(piece in _letters(r.get("text")) for r in rows) or self._report(rows, item), s["id"]

    @staticmethod
    def _report(rows: list[dict], item: dict) -> bool:
        """A scheduled report is stored without the heading that is sent with it."""
        body = str(item.get("text") or "").split("-------------", 1)[-1] if item.get("job_id") else ""
        piece = _letters(body)[:80]
        return bool(piece) and any(r.get("report") and piece in _letters(r.get("text")) for r in rows)

    async def ask(self, profile: str, item: dict) -> None:
        """Most questions come as a card over the live connection. One that did not is made into a card here."""
        s = await asyncio.to_thread(self.app["store"].chat_session, profile)
        until = item["at"] + ASK_S
        if not s or time.time() > until - 5:
            return
        bridge = self.app["bridge"]
        command, why = read_ask(str(item.get("text") or ""))
        watch = bridge._find_watch(profile, s["id"])
        cards = watch.prompts if watch and watch.subscription_id else await self._cards(profile, s["id"])
        plain = _letters(command)[:200]
        if any(p == profile and at > item["at"] - 30 and _letters(c)[:200] == plain for at, p, c in bridge.cards):
            return  # it was there live, and may be answered by now
        if any(p.get("kind") == "approval" and not str(p.get("prompt_id")).startswith("words:") for p in cards):
            return
        await bridge.add_ask(profile, s["id"], item["id"], command, why, until)
        if not watch or not watch.browsers:
            label = config.PROFILE_LABELS.get(profile, profile)
            await self.app["news"].add("waiting", profile, f"{label} needs your answer", command, sid=s["id"])

    async def _cards(self, profile: str, sid: str) -> list:
        async def nobody(_msg):
            pass
        bridge = self.app["bridge"]
        try:
            return list((await bridge.watch(nobody, profile, sid)).prompts)
        finally:
            await bridge.unwatch(nobody, profile, sid)

    async def tell(self, profile: str, item: dict) -> None:
        known, sid = await asyncio.to_thread(self._known, profile, item)
        missed = item["at"] < self.started and not self.first  # sent while the app was off: nobody told about it
        if known and not missed or not sid or time.time() - item["at"] > OLD_S:
            return
        if item.get("reply_to") and any((profile, sid) in c.watching for c in self.app["browsers"]):
            return  # the answer to a command, seen on the screen
        text = f"Sent a file: {item['file'].get('name')}" if isinstance(item.get("file"), dict) else str(item.get("text") or "")
        await self.app["news"].add("reply", profile, config.PROFILE_LABELS.get(profile, profile), text, sid=sid)

    async def look(self) -> None:
        for p in await asyncio.to_thread(lambda: [p for p in config.discover_profiles() if is_on(p)]):
            kept = await asyncio.to_thread(items, p)
            for item in kept:
                if item["name"] <= self.told.get(p, ""):
                    continue
                if time.time() - item["at"] < (1.5 if item.get("ask") else WAIT_S):
                    break
                await (self.ask if item.get("ask") else self.tell)(p, item)
                self.told[p] = item["name"]
                await asyncio.to_thread(atomic_write, self._told_path(), json.dumps(self.told), mode=0o600)
            await self._open(p)

    async def _open(self, profile: str) -> None:
        bridge = self.app["bridge"]
        if time.monotonic() - self.asked.get(profile, -60.0) < 60 or not bridge.reachable(profile) \
                or not await asyncio.to_thread(needs_opening, profile):
            return
        res = await bridge.call("session.list", {"profile": profile, "limit": 50}, timeout=10)
        if any(isinstance(s, dict) and s.get("running") for s in (res.get("sessions") or []) if isinstance(res, dict)):
            return  # never in the middle of its work
        self.asked[profile] = time.monotonic()
        await asyncio.to_thread(ask_opening, profile)

    async def auto(self) -> None:
        if time.monotonic() - self.auto_at < 30:
            return
        self.auto_at = time.monotonic()
        for p in await asyncio.to_thread(due):
            if time.monotonic() < self.bad.get(p, 0):
                continue
            try:
                await asyncio.to_thread(turn_on, p)
                log.info("%s has no chat app: the app is its chat platform now", p)
            except (PlatformError, OSError) as exc:
                self.bad[p] = time.monotonic() + 600
                log.warning("the app could not become the chat platform of %s: %s", p, exc)

    async def run(self) -> None:
        await asyncio.to_thread(self._load)
        try:
            await asyncio.to_thread(update_copies)
        except (PlatformError, OSError) as exc:
            log.warning("the plugin was not updated: %s", exc)
        while True:
            try:
                await self.auto()
                await self.look()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("looking at what agents sent failed: %s", exc)
            await asyncio.sleep(LOOK_S)


def register(app) -> None:
    courier = app["courier"] = Courier(app)

    async def run(app):
        task = asyncio.create_task(courier.run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    app.cleanup_ctx.append(run)


# ------------------------------------------------------------------------------------------------ command line

def main(argv: list[str]) -> int:
    what, agents = (argv or ["status"])[0], argv[1:]
    if what not in ("on", "off", "status", "auto"):
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    if what == "auto":  # the installer: from now on, and for agents that come later (the running app does it)
        state = read_state()
        write_state({**state, "auto": agents != ["off"]})
        agents = due()
        what = "on" if agents else "status"
    if what == "off" and agents == ["all"]:
        write_state({**read_state(), "auto": False})
        agents = [p for p in config.discover_profiles() if is_on(p)]
        if not agents:
            return 0
    if what in ("on", "off") and not agents:
        print("Which agent? One of: " + ", ".join(config.discover_profiles()), file=sys.stderr)
        return 2
    for p in agents if what != "status" else []:
        try:
            (turn_on if what == "on" else turn_off)(p)
            print(f"{p}: the app {'is its chat platform now' if what == 'on' else 'is no longer its chat platform'}")
        except (PlatformError, OSError) as exc:
            print(f"{p}: {exc}", file=sys.stderr)
            return 1
    if what == "status":
        for p in config.discover_profiles():
            print(f"{p}: {'on' if is_on(p) else 'off'}" + (f"   (also has: {', '.join(other_apps(p))})" if other_apps(p) else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
