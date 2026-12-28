"""Agent Line: the agent-to-agent (A2A) conversations between the Hermes agents, read-only.

Hermes keeps A2A traffic in three places, all read here and never written:

1. Per Hermes home (``~/.hermes`` and each ``~/.hermes/profiles/<p>``):
   ``a2a_conversations/<context id>.jsonl``: one JSON object per message,
   ``{"ts": epoch, "role": "user"|"agent", "text": ..., "task_id": ..., ["input_id"]}``.
   ``role=user`` is the message the *calling* agent sent, ``role=agent`` the reply of the called one.
   Both ends of a conversation log it, each under its own task ids.
2. ``a2a_audit.jsonl`` in the same home: ``{"ts", "direction": inbound|outbound|push, "peer", "task_id",
   "summary"}``. It tells which peer a task was with and whether this home was the called side
   (an ``inbound`` record for the task) or the caller (only ``outbound``).
3. The called agent's ``state.db``: a session with ``source='a2a'``, ``chat_id=<context id>`` and
   ``user_id=<peer>`` holding the turns (inbound text wrapped in an ``[A2A inbound …]`` notice).

Conversations are grouped by the *pair of agents*, so the old random ``ctx-<hex>`` ids and the planned fixed
``line-<a>-<b>`` ids land in the same place. The same message seen at both ends (or in a log and a session)
is shown once.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import zlib
from pathlib import Path

from . import config
from .redact import redact_text

CONTEXT_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
PAIR_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}~[A-Za-z0-9_.-]{1,64}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
A2A_WRAPPER_RE = re.compile(r"^\s*\[A2A inbound[^\]]*\]\s*", re.S)
MAX_TEXT = 40_000
MAX_LINES = 20_000  # per file; logs are small, this only bounds a pathological file
DEDUP_WINDOW = 300.0  # seconds: the two ends log the same message within milliseconds
PENDING_WINDOW = 15 * 60  # a message without a reply younger than this counts as "waiting for a reply"


def a2a_profiles() -> list[str]:
    raw = os.environ.get("HAM_A2A_PROFILES")
    return [p for p in raw.split(",") if p and NAME_RE.match(p)] if raw else list(config.PROFILES)


def root_owner_default() -> str:
    """Owner of the launch home's (``~/.hermes``) A2A files when nothing else tells: the first agent."""
    env = os.environ.get("HAM_A2A_ROOT_OWNER", "").strip()
    if env and NAME_RE.match(env):
        return env
    return next(iter(config.AGENT_PROFILES), "default")


def pair_key(a: str, b: str) -> str:
    x, y = sorted((a, b))
    return f"{x}~{y}"


def label(name: str) -> str:
    return config.PROFILE_LABELS.get(name, name.title() if name else "Unknown")


def parse_line_id(ctx: str, known: set[str]) -> tuple[str, str] | None:
    """``line-<a>-<b>`` -> (a, b). Splits where both halves are known agent names, else at the first '-'."""
    if not ctx.startswith("line-"):
        return None
    rest = ctx[5:]
    for i, ch in enumerate(rest):
        if ch == "-" and rest[:i] in known and rest[i + 1:] in known:
            return rest[:i], rest[i + 1:]
    if "-" in rest:
        a, b = rest.split("-", 1)
        if a and b:
            return a, b
    return None


# ------------------------------------------------------------------------------------------------ reading

def _read_jsonl(path: Path) -> list[dict]:
    out = []
    try:
        if path.is_symlink() or not path.is_file():
            return out
        with path.open(encoding="utf-8-sig", errors="replace") as fh:
            for i, line in enumerate(fh):
                if i >= MAX_LINES:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict):
                    out.append(d)
    except OSError:
        pass
    return out


def _num(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def homes() -> list[tuple[str | None, Path]]:
    """(owner, home) for every Hermes home that may hold A2A files. owner None = the launch home (inferred)."""
    out: list[tuple[str | None, Path]] = [(None, config.HERMES_HOME)]
    seen = {config.HERMES_HOME.resolve() if config.HERMES_HOME.exists() else config.HERMES_HOME}
    for p in a2a_profiles():
        if p == "default":
            continue
        h = config.profile_home(p)
        key = h.resolve() if h.exists() else h
        if key in seen:
            continue
        seen.add(key)
        out.append((p, h))
    return out


def a2a_sessions() -> list[dict]:
    """Every ``source='a2a'`` session of the A2A profiles, with its display rows (read-only)."""
    out = []
    for p in a2a_profiles():
        path = config.profile_home(p) / "state.db"
        if not path.exists():
            continue
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
        except sqlite3.Error:
            continue
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only=1")
            cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
            if "source" not in cols:
                continue
            want = [c for c in ("id", "chat_id", "user_id", "title", "started_at", "ended_at", "last_activity_at",
                                "message_count") if c in cols]
            rows = [dict(r) for r in con.execute(
                f"SELECT {', '.join(want)} FROM sessions WHERE source='a2a' ORDER BY started_at")]
            mcols = {r[1] for r in con.execute("PRAGMA table_info(messages)")}
            for s in rows:
                s["profile"] = p
                cond = "session_id=? AND role IN ('user','assistant')"
                if "active" in mcols:
                    cond += " AND COALESCE(active,1)=1"
                tc = ", tool_calls" if "tool_calls" in mcols else ""
                s["rows"] = [dict(r) for r in con.execute(
                    f"SELECT id, role, content, timestamp{tc} FROM messages WHERE {cond} ORDER BY id", (s["id"],))]
                out.append(s)
        except sqlite3.Error:
            pass
        finally:
            con.close()
    return out


def _has_calls(raw) -> bool:
    """An assistant row that calls tools is a working step, not the reply."""
    if not raw:
        return False
    try:
        v = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return True
    return bool(v)


def session_turns(s: dict) -> list[dict]:
    """Inbound messages and final replies of one A2A session: each inbound user row, then the last
    assistant text before the next inbound row (intermediate tool-step narration is skipped)."""
    out = []
    reply = None

    def flush():
        nonlocal reply
        if reply:
            out.append(reply)
        reply = None

    for r in s.get("rows", []):
        content = r.get("content")
        if not isinstance(content, str):
            continue
        if r["role"] == "user":
            flush()
            text = A2A_WRAPPER_RE.sub("", content, count=1).strip()
            if text:
                out.append({"role": "user", "text": text, "ts": r.get("timestamp"), "row": r.get("id")})
        elif r["role"] == "assistant" and content.strip() and not _has_calls(r.get("tool_calls")):
            reply = {"role": "agent", "text": content.strip(), "ts": r.get("timestamp"), "row": r.get("id")}
    flush()
    return out


# ------------------------------------------------------------------------------------------------ model

def collect() -> list[dict]:
    """Every A2A message from every source, attributed to a pair: dicts with
    pair, a, b, ctx, from, to, text, ts, task_id, origin."""
    sessions = a2a_sessions()
    ctx_owner = {}  # context id -> called profile (from the a2a session that hosts it)
    for s in sessions:
        if s.get("chat_id"):
            ctx_owner.setdefault(s["chat_id"], s["profile"])
    known = set(a2a_profiles()) | set(config.PROFILES)
    msgs: list[dict] = []
    for owner, home in homes():
        audit = _read_jsonl(home / "a2a_audit.jsonl")
        task_peer: dict[str, str] = {}
        task_dir: dict[str, set] = {}
        for a in audit:
            tid = a.get("task_id")
            if isinstance(tid, str) and tid:
                if isinstance(a.get("peer"), str) and NAME_RE.match(a["peer"]):
                    task_peer.setdefault(tid, a["peer"])
                task_dir.setdefault(tid, set()).add(a.get("direction"))
        conv_dir = home / "a2a_conversations"
        try:
            files = sorted(p for p in conv_dir.glob("*.jsonl") if not p.is_symlink())
        except OSError:
            files = []
        for f in files:
            ctx = f.stem
            if not CONTEXT_RE.match(ctx):
                continue
            entries = _read_jsonl(f)
            me = owner or ctx_owner.get(ctx) or root_owner_default()
            line = parse_line_id(ctx, known | {me})
            # The other agent: the line id says it; else the audit records of the file's tasks.
            peer = None
            if line and me in line:
                peer = line[1] if line[0] == me else line[0]
            if not peer:
                peers = [task_peer[e["task_id"]] for e in entries if isinstance(e.get("task_id"), str)
                         and e["task_id"] in task_peer]
                peer = max(set(peers), key=peers.count) if peers else None
            if not peer and line:
                peer = line[1] if line[0] != me else line[0]
            peer = peer or "unknown"
            for e in entries:
                text = e.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                tid = e.get("task_id") if isinstance(e.get("task_id"), str) else ""
                dirs = task_dir.get(tid, set())
                # Who called: an inbound record means this home was called; only outbound means it called.
                me_called = "inbound" in dirs or not dirs or "outbound" not in dirs
                caller, callee = (peer, me) if me_called else (me, peer)
                role = e.get("role")
                if role == "user":
                    frm, to = caller, callee
                elif role in ("agent", "assistant"):
                    frm, to = callee, caller
                else:
                    continue
                msgs.append({"ctx": ctx, "from": frm, "to": to, "text": text, "ts": _num(e.get("ts")),
                             "task_id": tid, "origin": f"log:{me}", "role": role})
    for s in sessions:
        me, peer = s["profile"], s.get("user_id") or None
        ctx = s.get("chat_id") or ""
        if not peer or not NAME_RE.match(str(peer)):
            line = parse_line_id(ctx, known | {me})
            peer = (line[1] if line[0] == me else line[0]) if line else "unknown"
        for t in session_turns(s):
            frm, to = (peer, me) if t["role"] == "user" else (me, peer)
            msgs.append({"ctx": ctx, "from": frm, "to": to, "text": t["text"], "ts": _num(t["ts"]), "task_id": "",
                         "origin": f"session:{me}", "role": t["role"], "session": {"profile": me, "id": s["id"]}})
    for m in msgs:
        m["pair"] = pair_key(m["from"], m["to"])
    return merge(msgs), sessions


def _norm(text: str) -> str:
    return " ".join(text.split())[:400]


def merge(msgs: list[dict]) -> list[dict]:
    """Order by time and drop the second copy of a message seen twice (both ends' logs, log + session):
    same pair, same sender, same normalised text, within DEDUP_WINDOW seconds."""
    msgs = sorted(msgs, key=lambda m: (m.get("ts") or 0, 0 if m["origin"].startswith("log") else 1))
    out: list[dict] = []
    index: dict[tuple, list[dict]] = {}
    for m in msgs:
        k = (m["pair"], m["from"], _norm(m["text"]))
        dupe = None
        for prev in index.get(k, []):
            if abs((prev.get("ts") or 0) - (m.get("ts") or 0)) <= DEDUP_WINDOW:
                dupe = prev
                break
        if dupe:
            dupe.setdefault("origins", [dupe["origin"]])
            if m["origin"] not in dupe["origins"]:
                dupe["origins"].append(m["origin"])
            if m.get("session") and not dupe.get("session"):
                dupe["session"] = m["session"]
            continue
        index.setdefault(k, []).append(m)
        out.append(m)
    return out


def _public(m: dict) -> dict:
    text = m["text"]
    cut = len(text) > MAX_TEXT
    return {"from": m["from"], "to": m["to"], "from_label": label(m["from"]), "to_label": label(m["to"]),
            "text": redact_text(text[:MAX_TEXT]), "truncated": cut, "ts": m.get("ts"), "context": m["ctx"],
            "kind": "request" if m.get("role") == "user" else "reply",
            "sources": sorted(set(m.get("origins") or [m["origin"]])),
            "key": f"{m['from']}|{round(m.get('ts') or 0, 3)}|{zlib.crc32(_norm(m['text']).encode()):x}"}


def _waiting(msgs: list[dict], now: float) -> dict | None:
    """A request at the end of the line with no reply after it, still young: the called agent is working."""
    if not msgs:
        return None
    last = msgs[-1]
    if last.get("role") == "user" and last.get("ts") and now - last["ts"] < PENDING_WINDOW:
        return {"agent": last["to"], "label": label(last["to"]), "since": last["ts"]}
    return None


def pairs(now: float | None = None) -> list[dict]:
    now = now or time.time()
    msgs, sessions = collect()
    groups: dict[str, list[dict]] = {}
    for m in msgs:
        groups.setdefault(m["pair"], []).append(m)
    out = []
    for key, items in groups.items():
        a, b = key.split("~", 1)
        last = items[-1]
        snippet = redact_text(" ".join(last["text"].split())[:180])
        ctxs = sorted({m["ctx"] for m in items if m["ctx"]})
        out.append({"pair": key, "agents": [{"id": a, "label": label(a)}, {"id": b, "label": label(b)}],
                    "count": len(items), "last_at": last.get("ts"), "first_at": items[0].get("ts"),
                    "last": {"from": last["from"], "from_label": label(last["from"]), "text": snippet},
                    "contexts": len(ctxs), "fixed_line": any(c.startswith("line-") for c in ctxs),
                    "waiting": _waiting(items, now)})
    out.sort(key=lambda p: p.get("last_at") or 0, reverse=True)
    return out


def transcript(key: str, now: float | None = None) -> dict | None:
    if not PAIR_RE.match(key or ""):
        return None
    now = now or time.time()
    msgs, sessions = collect()
    items = [m for m in msgs if m["pair"] == key]
    if not items:
        return None
    a, b = key.split("~", 1)
    sess = [{"profile": s["profile"], "id": s["id"], "title": redact_text(str(s.get("title") or "")),
             "context": s.get("chat_id"), "last_at": s.get("last_activity_at") or s.get("started_at")}
            for s in sessions if any(m.get("session", {}).get("id") == s["id"] for m in items)]
    return {"pair": key, "agents": [{"id": a, "label": label(a)}, {"id": b, "label": label(b)}],
            "messages": [_public(m) for m in items], "count": len(items),
            "contexts": sorted({m["ctx"] for m in items if m["ctx"]}), "sessions": sess,
            "waiting": _waiting(items, now)}
