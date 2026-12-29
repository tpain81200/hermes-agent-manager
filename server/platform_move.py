"""Take an agent's conversation over from another chat app into the app's own platform, with its whole history (docs/PLATFORM.md).

    ./ham platform move --from signal AGENT...            what would change; nothing is written
    ./ham platform move --from signal --apply AGENT...    do it
    ./ham platform move --undo AGENT...                   back to the chat app, with what was said since
The Hermes gateway must be stopped for the last two.

Moved: the conversation and its earlier parts, its place in Hermes' routing, results of background work that are still to come,
the targets of scheduled jobs, the tool list of the chat app. The other app's lines in .env are switched off (a mark in front),
so Hermes does not connect to it any more; its account and its service are not touched. Messages themselves are never changed.
Before anything is written, copies of all files go to backups/platform-move-<time>/. What it was is also kept in
data/platform_move.json; --undo works from that, so nothing said after the move is lost.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from . import app_platform as ap
from . import config, platforms, settings
from .fsutil import atomic_write
from .manage import load_config

MARK = "#moved-to-app# "
SESSION_COLS = ("source", "created_source", "session_key", "user_id", "chat_id", "origin_json", "display_name")


class MoveError(RuntimeError):
    pass


def record_path() -> Path:
    return config.DATA_DIR / "platform_move.json"


def records() -> dict:
    try:
        return json.loads(record_path().read_text("utf-8"))
    except FileNotFoundError:
        return {}


def gateway_running() -> bool:
    try:
        pid = int(json.loads((config.HERMES_HOME / "gateway.pid").read_text("utf-8"))["pid"])
        os.kill(pid, 0)
        return True
    except (OSError, ValueError, KeyError, TypeError):
        pass
    import socket
    s = socket.socket(socket.AF_UNIX)
    try:
        s.settimeout(2)
        s.connect(str(config.HERMES_HOME / "gateway.sock"))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _open(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    return con


def _root() -> Path:
    return config.HERMES_HOME / "state.db"


def _state(profile: str) -> Path:
    return config.profile_home(profile) / "state.db"


def _name(profile: str) -> str:
    return "main" if profile == "default" else profile


def origin(profile: str) -> dict:
    out = {"platform": ap.NAME, "chat_id": "owner", "chat_name": "App", "chat_type": "dm", "user_id": "owner", "user_name": "Owner",
           "thread_id": None, "chat_topic": None}
    return out if profile == "default" else {**out, "profile": profile}


def find_route(profile: str, source: str) -> sqlite3.Row:
    con = _open(_root())
    try:
        rows = con.execute("SELECT * FROM gateway_routing WHERE substr(session_key, 1, ?) = ? ORDER BY updated_at DESC",
                           (len(p := f"agent:{_name(profile)}:{source}:dm:"), p)).fetchall()
        if not rows:
            raise MoveError(f"{profile} has no conversation in {platforms.label(source)}")
        if len({r["session_key"] for r in rows}) > 1:
            raise MoveError(f"{profile} talks with several people in {platforms.label(source)}; only a conversation with one owner can be moved")
        if con.execute("SELECT 1 FROM gateway_routing WHERE session_key=?", (ap.route_key(profile),)).fetchone():
            raise MoveError(f"{profile} already has a conversation in the app platform")
        return rows[0]
    finally:
        con.close()


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def check_quiet(profile: str) -> None:
    con = _open(_state(profile))
    try:
        t = _tables(con)
        if "session_admissions" in t and (n := con.execute("SELECT count(*) FROM session_admissions WHERE status != 'terminal'").fetchone()[0]):
            raise MoveError(f"{profile} still has {n} unfinished messages. Start Hermes, let it finish, and try again")
    finally:
        con.close()


# ---------------------------------------------------------------------------------------------- scheduled jobs

def _target(value, old: str, new: str):
    """`signal`, `signal:<chat>`, a comma list of them, or a list; every other target stays."""
    if isinstance(value, list):
        return [_target(v, old, new) for v in value]
    if not isinstance(value, str):
        return value
    out = []
    for part in value.split(","):
        head, sep, _ = part.strip().partition(":")
        out.append(part if head.lower() != old else new + (":owner" if sep else ""))
    return ",".join(out)


def move_jobs(jobs: list, old: str, new_origin: dict) -> dict:
    """Changes the jobs in place. {job id: {field: old value}}"""
    was = {}
    for j in jobs:
        before = {}
        for k in ("deliver", "failure_deliver"):
            if (v := _target(j.get(k), old, new_origin["platform"])) != j.get(k):
                before[k], j[k] = j[k], v
        o = j.get("origin")
        if isinstance(o, dict) and o.get("platform") == old:
            before["origin"], j["origin"] = o, {**o, **{k: v for k, v in new_origin.items() if k in o}}
        if before:
            was[str(j.get("id"))] = before
    return was


def _jobs(profile: str) -> tuple[Path, object, list]:
    path = config.profile_home(profile) / "cron" / "jobs.json"
    if not path.exists():
        return path, None, []
    data = json.loads(path.read_text("utf-8"))
    return path, data, data["jobs"] if isinstance(data, dict) else data


# ---------------------------------------------------------------------------------------------- .env

def env_off(text: str, source: str) -> str:
    return re.sub(rf"^(?=(?:export )?{re.escape(source.upper())}_\w+=)", MARK, text, flags=re.M)


def env_back(text: str, source: str) -> str:
    return re.sub(rf"^{re.escape(MARK)}(?=(?:export )?{re.escape(source.upper())}_)", "", text, flags=re.M)


def _edit_env(profile: str, f) -> None:
    path = (config.profile_home(profile) / ".env").resolve()
    text = path.read_text("utf-8")
    if (new := f(text)) != text:
        atomic_write(path, new, mode=path.stat().st_mode & 0o777)


# ---------------------------------------------------------------------------------------------- databases

def _swap(con, table: str, cols: tuple[str, ...], old: str, new: str) -> None:
    if table in _tables(con):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for c in cols:
            if c in have:
                con.execute(f"UPDATE {table} SET {c}=replace({c}, ?, ?) WHERE instr({c}, ?) > 0", (old, new, old))


def _rekey(con, old_source: str, old: str, new_source: str, new: str) -> None:
    if "conversation_generations" in _tables(con):
        con.execute("DELETE FROM conversation_generations WHERE source=? AND session_key=?", (new_source, new))
        con.execute("UPDATE conversation_generations SET source=?, session_key=? WHERE source=? AND session_key=?", (new_source, new, old_source, old))
    _swap(con, "async_delegations", ("origin_session", "event_json", "task_json"), old, new)
    _swap(con, "resumable_subagents", ("record_json",), old, new)


def _fresh_prompt(con, key: str) -> None:
    """The stored system prompt names the chat app it was written for: Hermes writes a new one with the next message."""
    have = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    cols = [c for c in ("system_prompt", "system_prompt_hash") if c in have]
    if cols:
        con.execute(f"UPDATE sessions SET {', '.join(c + '=NULL' for c in cols)} WHERE session_key=? AND ended_at IS NULL", (key,))


def _both(profile: str, work) -> None:
    """One transaction in the agent's database and one in the main one; the second is only kept when the first was."""
    paths = [_state(profile)] + ([_root()] if _root() != _state(profile) else [])
    cons = [_open(p) for p in paths]
    try:
        for c in cons:
            c.execute("BEGIN IMMEDIATE")
        work(cons[0], cons[-1])
        for c in cons:
            if (bad := c.execute("PRAGMA foreign_key_check").fetchall()):
                raise MoveError(f"the database would not be consistent ({len(bad)} rows)")
        for c in cons:
            c.execute("COMMIT")
    except BaseException:
        for c in cons:
            if c.in_transaction:
                c.execute("ROLLBACK")
        raise
    finally:
        for c in cons:
            c.close()


# ---------------------------------------------------------------------------------------------- the move

def backup(profiles: list[str]) -> Path:
    name, n = f"platform-move-{time.strftime('%Y%m%d-%H%M%S')}", 1
    d = config.BACKUP_DIR / name
    while d.exists():  # a second run in the same second, an Undo right after a move
        n += 1
        d = config.BACKUP_DIR / f"{name}-{n}"
    d.mkdir(mode=0o700, parents=True)
    wanted = {"main": config.HERMES_HOME, **{p: config.profile_home(p) for p in profiles}}
    for name, home in wanted.items():
        to = d / name
        to.mkdir(mode=0o700)
        for rel in ("state.db", ".env", "config.yaml", "cron/jobs.json", "channel_directory.json", "sessions/sessions.json"):
            src = home / rel
            if not src.exists():
                continue
            dest = to / rel.replace("/", "_")
            if rel == "state.db":
                a, b = sqlite3.connect(f"file:{src}?mode=ro", uri=True), sqlite3.connect(dest)
                a.backup(b)
                if b.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise MoveError(f"the copy of {src} is not sound")
                a.close(), b.close()
            else:
                shutil.copy2(src, dest)
            dest.chmod(0o600)
    if record_path().exists():
        shutil.copy2(record_path(), d / "platform_move.json")
    return d


def plan(profile: str, source: str) -> dict:
    route = find_route(profile, source)
    con = _open(_state(profile))
    try:
        rows = con.execute("SELECT id, (SELECT count(*) FROM messages m WHERE m.session_id = s.id) n FROM sessions s WHERE session_key=?",
                           (route["session_key"],)).fetchall()
    finally:
        con.close()
    jobs = json.loads(json.dumps(_jobs(profile)[2]))
    env = (config.profile_home(profile) / ".env").read_text("utf-8")
    return {"route": route["session_key"], "sessions": [r["id"] for r in rows], "messages": sum(r["n"] for r in rows),
            "jobs": move_jobs(jobs, source, origin(profile)), "names": {str(j.get("id")): j.get("name") for j in jobs},
            "mentions": [j.get("name") for j in jobs if source in str(j.get("prompt") or "").lower()],
            "env": env_off(env, source).count(MARK) - env.count(MARK)}


def _mirror(old_key: str, new_key: str, change) -> None:
    """sessions.json is a copy of the routing that Hermes writes and still reads when it starts."""
    path = config.HERMES_HOME / "sessions" / "sessions.json"
    if not path.exists():
        return
    data = json.loads(path.read_text("utf-8"))
    entry = data.pop(old_key, None)
    data.pop(new_key, None)
    if isinstance(entry, dict):
        data[new_key] = change(entry)
    atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False), mode=path.stat().st_mode & 0o777)


def move(profile: str, source: str) -> dict:
    """`source` -> app. Gives back what --undo needs; the record is on disk before the first change."""
    old, new, org = find_route(profile, source), ap.route_key(profile), origin(profile)
    if (load_config(profile).get("platforms") or {}).get(source):
        raise MoveError(f"{profile} sets up {source} under `platforms` in config.yaml. Only the setup in .env can be moved")
    old_key, was = old["session_key"], {"source": source, "key": old["session_key"], "at": time.time(), "sessions": {}, "routes": [], "jobs": {}}
    con = _open(_state(profile))
    have = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    cols = [c for c in SESSION_COLS if c in have]
    was["sessions"] = {r["id"]: {c: r[c] for c in cols} for r in con.execute(f"SELECT id, {', '.join(cols)} FROM sessions WHERE session_key=?", (old_key,))}
    con.close()
    con = _open(_root())
    was["routes"] = [{"scope": r["scope"], "entry": r["entry_json"]} for r in con.execute("SELECT * FROM gateway_routing WHERE session_key=?", (old_key,))]
    con.close()
    path, data, jobs = _jobs(profile)
    was["jobs"] = move_jobs(jobs, source, org)
    was["toolset"] = (load_config(profile).get("platform_toolsets") or {}).get(source)
    allrec = {**records(), profile: was}
    atomic_write(record_path(), json.dumps(allrec), mode=0o600)

    values = {"source": ap.NAME, "created_source": ap.NAME, "session_key": new, "user_id": "owner", "chat_id": "owner",
              "origin_json": json.dumps(org), "display_name": "App"}

    here = {"session_key": new, "platform": ap.NAME, "display_name": "App", "origin": org, "prompt_pin": None}

    def work(mine, root):
        mine.execute(f"UPDATE sessions SET {', '.join(c + '=?' for c in cols)} WHERE session_key=?", (*(values[c] for c in cols), old_key))
        _rekey(mine, source, old_key, ap.NAME, new)
        _fresh_prompt(mine, new)
        for r in was["routes"]:
            entry = {**json.loads(r["entry"]), **here}
            root.execute("UPDATE gateway_routing SET session_key=?, entry_json=? WHERE scope=? AND session_key=?", (new, json.dumps(entry), r["scope"], old_key))
    _both(profile, work)
    _mirror(old_key, new, lambda e: {**e, **here})
    if was["jobs"]:
        atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False), mode=path.stat().st_mode & 0o777)
    _edit_env(profile, lambda t: env_off(t, source))
    ap.turn_on(profile)
    if isinstance(was["toolset"], list):
        ap._hermes(profile, "config", "set", f"platform_toolsets.{ap.NAME}", json.dumps(was["toolset"]))
    _point_app(profile, (source, old_key), (ap.NAME, new))
    return was


def _point_app(profile: str, old: tuple[str, str], new: tuple[str, str]) -> None:
    """The app's own settings: which chat app is the main one, and a conversation pinned as an agent's main one."""
    cur, patch = settings.load(), {}
    if cur.get("platform") == old[0]:
        patch["platform"] = new[0]
    if (cur.get("agents", {}).get(profile) or {}).get("chat") == old[1]:
        patch["agents"] = {profile: {"chat": new[1]}}
    if patch:
        settings.save(patch)


def undo(profile: str) -> None:
    rec = records()
    was = rec.get(profile)
    if not was:
        raise MoveError(f"{profile} was not moved by this tool")
    source, old_key, new = was["source"], was["key"], ap.route_key(profile)
    first = next(iter(was["sessions"].values()), {})

    def work(mine, root):
        for r in mine.execute("SELECT id FROM sessions WHERE session_key=?", (new,)).fetchall():
            v = was["sessions"].get(r["id"], first)  # one that began after the move becomes a conversation of the chat app
            if v:
                mine.execute(f"UPDATE sessions SET {', '.join(c + '=?' for c in v)} WHERE id=?", (*v.values(), r["id"]))
        _rekey(mine, ap.NAME, new, source, old_key)
        _fresh_prompt(mine, old_key)
        for r in was["routes"]:
            before = json.loads(r["entry"])
            now = root.execute("SELECT entry_json FROM gateway_routing WHERE scope=? AND session_key=?", (r["scope"], new)).fetchone()
            entry = {**(json.loads(now[0]) if now else before), "prompt_pin": None,
                     **{k: before.get(k) for k in ("session_key", "platform", "display_name", "origin")}}
            root.execute("DELETE FROM gateway_routing WHERE scope=? AND session_key IN (?, ?)", (r["scope"], new, old_key))
            root.execute("INSERT INTO gateway_routing (scope, session_key, entry_json, updated_at) VALUES (?,?,?,?)",
                         (r["scope"], old_key, json.dumps(entry), time.time()))
    _both(profile, work)
    there = {k: json.loads(was["routes"][0]["entry"]).get(k) for k in ("session_key", "platform", "display_name", "origin")}
    _mirror(new, old_key, lambda e: {**e, **there, "prompt_pin": None})
    path, data, jobs = _jobs(profile)
    changed = False
    for j in jobs:
        before = was["jobs"].get(str(j.get("id")))
        if before is None:  # made after the move: it reports to the same person
            before = move_jobs([json.loads(json.dumps(j))], ap.NAME, {**json.loads(first.get("origin_json") or "{}"), "platform": source}) and {
                k: _target(j.get(k), ap.NAME, source).replace(":owner", "") for k in ("deliver", "failure_deliver") if isinstance(j.get(k), str)}
        if before:
            j.update(before)
            changed = True
    if changed:
        atomic_write(path, json.dumps(data, indent=2, ensure_ascii=False), mode=path.stat().st_mode & 0o777)
    if isinstance(was.get("toolset"), list):
        ap._hermes(profile, "config", "unset", f"platform_toolsets.{ap.NAME}")
    ap.turn_off(profile)
    _edit_env(profile, lambda t: env_back(t, source))
    _point_app(profile, (ap.NAME, new), (source, old_key))
    rec.pop(profile)
    atomic_write(record_path(), json.dumps(rec), mode=0o600)


def main(argv: list[str]) -> int:
    a = argparse.ArgumentParser(prog="./ham platform move", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--from", dest="source")
    a.add_argument("--apply", action="store_true")
    a.add_argument("--undo", action="store_true")
    a.add_argument("agents", nargs="+")
    o = a.parse_args(argv)
    if bool(o.source) == o.undo:
        a.error("give either --from APP or --undo")
    try:
        for p in o.agents:
            if p not in config.discover_profiles():
                raise MoveError(f"there is no agent {p}")
        if (o.apply or o.undo) and gateway_running():
            raise MoveError("the Hermes gateway is running. Stop it first: hermes gateway stop")
        if o.undo:
            for p in o.agents:
                if p not in records():
                    raise MoveError(f"{p} was not moved by this tool")
                check_quiet(p)
            print(f"Copies: {backup(o.agents)}")
            for p in o.agents:
                undo(p)
                print(f"{p}: back")
            return 0
        source = o.source.lower()
        if not platforms.is_chat(source) or source == ap.NAME:
            raise MoveError(f"{source} is not another chat app")
        for p in o.agents:
            d = plan(p, source)
            print(f"{p}: {len(d['sessions'])} conversation(s) with {d['messages']} messages; {len(d['jobs'])} scheduled job(s): "
                  f"{', '.join(str(d['names'].get(i)) for i in d['jobs']) or 'none'}; {d['env']} lines in .env switched off")
            if d["mentions"]:
                print(f"   The instructions of these jobs mention {source}; have a look at them: {', '.join(map(str, d['mentions']))}")
            if o.apply:
                check_quiet(p)
        if not o.apply:
            print("Nothing was changed. Add --apply to do it.")
            return 0
        print(f"Copies: {backup(o.agents)}")
        for p in o.agents:
            move(p, source)
            print(f"{p}: moved")
        return 0
    except (MoveError, ap.PlatformError, OSError, sqlite3.Error, ValueError) as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
