"""Read-only access to Hermes session stores (state.db per profile).

Opened with SQLite URI mode=ro: this module can never write to Hermes' database. It is used for the
session list/sidebar, transcripts of any session, and as the live mirror (polling new rows by id) for
sessions whose live events the gateway does not push to us.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager

import psutil

from . import config, platforms, settings
from .fsutil import atomic_write
from .media_notes import public_media, split_media, unwrap_user
from .redact import redact_text

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
A2A_SOURCE = "a2a"  # agent-to-agent sessions: not listed in Chats

LIST_COLS = ("id", "source", "chat_id", "chat_type", "session_key", "parent_session_id", "title", "message_count",
             "tool_call_count", "started_at", "ended_at", "end_reason", "last_activity_at", "model", "archived",
             "pinned", "hidden", "input_tokens", "output_tokens", "estimated_cost_usd", "display_name", "cwd",
             "handoff_state", "last_activity_description")


def _subagent_task_title(prompt: str) -> str:
    """Hermes builds a delegated prompt as 'CONTEXT: ... TASK: <goal>', so the first line is useless as a name.
    Use the first line of the TASK section instead."""
    m = re.search(r"(?:^|\n)\s*NAME:\s*(.+)", prompt or "")   # explicit short name wins
    if m:
        return m.group(1).strip()[:40]
    m = re.search(r"(?:^|\n)\s*(?:TASK|GOAL):\s*\n?(.+)", prompt or "")
    line = re.sub(r"^NAME:\s*", "", (m.group(1) if m else "").strip())
    return line[:70]


class StoreError(Exception):
    pass


def _threads_are_sessions(profile: str) -> bool:
    """Hermes' platforms.slack.extra.dm_top_level_threads_as_sessions (its default is on)."""
    from .manage import load_config
    node = load_config(profile)
    for key in ("platforms", "slack", "extra"):
        node = node.get(key) if isinstance(node, dict) else None
    return not isinstance(node, dict) or node.get("dm_top_level_threads_as_sessions", True) is not False


def _activity(cols) -> str:
    return "COALESCE(last_activity_at, started_at)" if "last_activity_at" in cols else "started_at"


def app_chats() -> dict:
    """{profile: session id} of the newest conversation started from this app (data/app_chats.json)."""
    data = _json(_read(config.DATA_DIR / "app_chats.json"))
    return {k: v for k, v in data.items() if isinstance(v, str)} if isinstance(data, dict) else {}


def remember_app_chat(profile: str, sid: str) -> None:
    config.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(config.DATA_DIR / "app_chats.json", json.dumps({**app_chats(), profile: sid}), mode=0o600)


def _read(path) -> str:
    try:
        return path.read_text("utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


@contextmanager
def _db(profile: str):
    path = config.profile_home(profile) / "state.db"
    if not path.exists():
        raise StoreError(f"no state.db for profile {profile}")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only=1")
        yield con
    finally:
        con.close()


def _cols(con, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


class HermesStore:
    def __init__(self):
        self._colcache: dict[str, set[str]] = {}

    def _session_cols(self, profile: str, con) -> list[str]:
        if profile not in self._colcache:
            self._colcache[profile] = _cols(con, "sessions")
        have = self._colcache[profile]
        return [c for c in LIST_COLS if c in have]

# ------------------------------------------------------------------ lists

    def list_sessions(self, profile: str, limit: int = 300, include_hidden: bool = False,
                      include_a2a: bool = False) -> list[dict]:
        """Sessions of one profile, newest first. Agent-to-agent (source='a2a') sessions are left out unless
        include_a2a; they stay reachable by id through session()/messages()."""
        try:
            with _db(profile) as con:
                cols = self._session_cols(profile, con)
                conds = [] if include_hidden else ["COALESCE(hidden,0)=0"]
                if not include_a2a:
                    conds.append(f"COALESCE(source,'') != '{A2A_SOURCE}'")
                where = f"WHERE {' AND '.join(conds)}" if conds else ""
                order = "ORDER BY COALESCE(last_activity_at, started_at) DESC LIMIT ?"
                if "archived" in cols:  # their own limit: a pile of archived ones must not push current ones off the list
                    rows = [r for flag in (0, 1) for r in con.execute(
                        f"SELECT {', '.join(cols)} FROM sessions {where} {'AND' if where else 'WHERE'} "
                        f"COALESCE(archived,0)={flag} {order}", (limit,))]
                    rows.sort(key=lambda r: r["last_activity_at"] or r["started_at"] or 0, reverse=True)
                else:
                    rows = con.execute(f"SELECT {', '.join(cols)} FROM sessions {where} {order}", (limit,)).fetchall()
                previews = {}
                ids = [r["id"] for r in rows]
                if ids:
                    # first user message as fallback title
                    q = ("SELECT session_id, content FROM messages WHERE id IN (SELECT MIN(id) FROM messages "
                         "WHERE role='user' AND (display_kind IS NULL) AND session_id IN (%s) GROUP BY session_id)"
                         % ",".join("?" * len(ids)))
                    for r in con.execute(q, ids):
                        previews[r["session_id"]] = r["content"]
        except (sqlite3.Error, StoreError):
            return []
        # Hide the parent of a continuation that shares the same session_key (compression / reset chain):
        # the tip represents the conversation; earlier segments stay reachable from the transcript.
        out = []
        for r in rows:
            d = dict(r)
            d["profile"] = profile
            d["last_at"] = d.get("last_activity_at") or d.get("started_at")
            prev = previews.get(d["id"])
            if d.get("source") == "subagent" and isinstance(prev, str):
                t = _subagent_task_title(prev)
                if t and re.match(r"^(Subagent:\s*)?(CONTEXT\s*:?)?\s*(#\d+)?\s*$", str(d.get("title") or ""), re.I):
                    d["title"] = "Subagent: " + t
            d["preview"] = redact_text(" ".join(str(prev).split())[:200]) if isinstance(prev, str) else None
            d["chat_platform"] = platforms.is_chat(d.get("source"))
            d["live"] = d.get("ended_at") is None and d.get("source") not in ("oneshot", "subagent")
            d.pop("cwd", None) if d["chat_platform"] else None
            out.append(d)
        return out

    def last_chat_activity(self, profile: str) -> float | None:
        try:
            with _db(profile) as con:
                rows = con.execute("SELECT source, MAX(COALESCE(last_activity_at, started_at)) FROM sessions GROUP BY source")
                return max((r[1] for r in rows if platforms.is_chat(r[0]) and r[1]), default=None)
        except (sqlite3.Error, StoreError):
            return None

    def chat_routes(self, profile: str) -> list[dict]:
        """Every direct-message conversation the gateway has open for this agent, newest first, from its routing table
        (gateway_routing in the main state.db). Keys: agent:<main|profile>:<platform>:dm:<chat>[:<thread>]."""
        path = config.HERMES_HOME / "state.db"
        if not path.exists():
            return []
        prefix = f"agent:{'main' if profile == 'default' else profile}:"
        try:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3)
            try:
                con.execute("PRAGMA query_only=1")
                rows = con.execute("SELECT session_key, entry_json, updated_at FROM gateway_routing "
                                   "WHERE substr(session_key, 1, ?) = ? ORDER BY updated_at DESC",
                                   (len(prefix), prefix)).fetchall()
            finally:
                con.close()
        except sqlite3.Error:
            return []
        out = []
        for key, entry, updated in rows:
            platform, _, rest = key[len(prefix):].partition(":")
            kind, _, chat = rest.partition(":")
            if kind != "dm" or not platforms.is_chat(platform):
                continue
            data = _json(entry)
            if isinstance(data, dict) and isinstance(data.get("session_id"), str) and not data.get("suspended"):
                out.append({"session_key": key, "session_id": data["session_id"], "updated_at": updated, "platform": platform,
                            "thread": len(chat.split(":")) > (2 if platform == "slack" else 1)})
        return out

    def routed_chat(self, profile: str) -> dict | None:
        """The agent's main conversation: the one a new message in its chat app lands in (it changes on /new).
        The owner can pick the app or the exact conversation in Settings; otherwise it is the newest one. A Slack thread
        only counts when Hermes keeps one session per thread."""
        chosen = settings.load()
        routes = self.chat_routes(profile)
        want = chosen["agents"].get(profile, {}).get("chat") or "auto"
        if want != "auto":
            hit = next((r for r in routes if r["session_key"] == want), None)
            if hit:
                return hit
        if chosen["platform"] != "auto":
            routes = [r for r in routes if r["platform"] == chosen["platform"]]
        first = next(iter(routes), None)
        if first and first["platform"] == "slack" and first["thread"] and not _threads_are_sessions(profile):
            first = next((r for r in routes if r["platform"] == "slack" and not r["thread"]), first)
        return first

    def routed_ids(self, profile: str) -> set[str]:
        return {r["session_id"] for r in self.chat_routes(profile)}

    def chat_session(self, profile: str) -> dict | None:
        """The agent's main conversation: the routed one, else the one started from this app (an agent without a chat
        app), else the newest direct message in any chat app."""
        routed = self.routed_chat(profile)
        if routed:
            s = self.session(profile, routed["session_id"])
            if s:
                s["routed"] = True
                return s
        own = self.session(profile, app_chats().get(profile, ""))
        if own and own.get("ended_at") is None:
            return own
        only = settings.load()["platform"]
        try:
            with _db(profile) as con:
                cols = self._session_cols(profile, con)
                if "chat_type" not in cols:
                    return None
                rows = con.execute(
                    f"SELECT {', '.join(cols)} FROM sessions WHERE chat_type='dm' "
                    f"ORDER BY (ended_at IS NULL) DESC, {_activity(cols)} DESC LIMIT 200").fetchall()
                for row in rows:
                    if platforms.is_chat(row["source"]) and only in ("auto", row["source"]):
                        return {**dict(row), "profile": profile}
        except (sqlite3.Error, StoreError):
            pass
        return None

    def session(self, profile: str, sid: str) -> dict | None:
        if not SESSION_ID_RE.match(sid or ""):
            return None
        try:
            with _db(profile) as con:
                cols = self._session_cols(profile, con)
                row = con.execute(f"SELECT {', '.join(cols)} FROM sessions WHERE id=?", (sid,)).fetchone()
                if not row:
                    return None
                d = dict(row)
                d["profile"] = profile
                # lineage: earlier segments of the same conversation (same session_key)
                chain = []
                cur = d.get("parent_session_id")
                seen = set()
                while cur and cur not in seen and len(chain) < 50:
                    seen.add(cur)
                    p = con.execute("SELECT id, session_key, parent_session_id, end_reason, started_at, title, "
                                    "message_count FROM sessions WHERE id=?", (cur,)).fetchone()
                    if not p:
                        break
                    # Earlier parts of the SAME conversation share a session_key (compression / reset chain).
                    # A sub-agent's parent, or any keyless row, is a different conversation.
                    if not d.get("session_key") or p["session_key"] != d.get("session_key"):
                        break
                    chain.append(dict(p))
                    cur = p["parent_session_id"]
                d["lineage"] = chain
                child = con.execute("SELECT id FROM sessions WHERE parent_session_id=? AND session_key = ? "
                                    "ORDER BY started_at DESC LIMIT 1", (sid, d.get("session_key"))).fetchone() if d.get("session_key") else None
                d["continued_by"] = child["id"] if child else None
                return d
        except (sqlite3.Error, StoreError):
            return None

    # ------------------------------------------------------------------ messages

    def messages(self, profile: str, sid: str, *, after_id: int = 0, before_id: int | None = None,
                 limit: int = 200) -> list[dict]:
        """Display rows for one session segment, ordered oldest→newest.

        after_id: only rows with id > after_id (live polling). before_id: page backwards."""
        if not SESSION_ID_RE.match(sid or ""):
            return []
        limit = max(1, min(int(limit), 1000))
        try:
            with _db(profile) as con:
                have = _cols(con, "messages")
                want = [c for c in ("id", "role", "content", "tool_call_id", "tool_calls", "tool_name", "timestamp",
                                    "reasoning", "display_kind", "display_metadata", "active", "compacted",
                                    "finish_reason", "platform_message_id") if c in have]
                cond = ["session_id=?"]
                args: list = [sid]
                if "active" in have:
                    cond.append("COALESCE(active,1)=1")
                if after_id:
                    cond.append("id>?")
                    args.append(int(after_id))
                if before_id:
                    cond.append("id<?")
                    args.append(int(before_id))
                order = "ASC" if after_id else "DESC"
                rows = con.execute(f"SELECT {', '.join(want)} FROM messages WHERE {' AND '.join(cond)} "
                                   f"ORDER BY id {order} LIMIT ?", (*args, limit)).fetchall()
        except (sqlite3.Error, StoreError):
            return []
        rows = [dict(r) for r in rows]
        if order == "DESC":
            rows.reverse()
        shown = [m for m in (normalize_row(r) for r in rows) if m]
        from .app_platform import add_files
        return add_files(profile, shown)


def _json(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return json.loads(value)
    except ValueError:
        return None


MAX_TEXT = 40_000
# Hermes stores a scheduled report as if the owner had written it (cron/scheduler_delivery.py, _cron_mirror_message).
_REPORT_RE = re.compile(r"^\[Cron delivery: ([^\n]{1,300})\]\n")


def normalize_row(r: dict) -> dict | None:
    """Turn a messages row into a display item. Content stays raw text (rendered client-side as sanitised
    markdown); tool output is truncated."""
    role = r.get("role")
    kind = r.get("display_kind")
    meta = _json(r.get("display_metadata")) or {}
    content = r.get("content")
    if isinstance(content, str) and content.startswith("[") and role in ("user", "assistant"):
        parsed = _json(content)
        if isinstance(parsed, list):
            texts, attachments = [], []
            for b in parsed:
                if isinstance(b, dict):
                    if b.get("type") in ("text", "input_text", "output_text"):
                        texts.append(str(b.get("text", "")))
                    elif b.get("type") in ("image_url", "image", "input_image"):
                        attachments.append({"kind": "image"})
                    elif b.get("type") in ("input_audio", "audio"):
                        attachments.append({"kind": "audio"})
            content = "\n".join(texts)
            if attachments:
                meta = {**meta, "attachments": attachments}
    text = content if isinstance(content, str) else ("" if content is None else str(content))
    base = {"id": r.get("id"), "ts": r.get("timestamp"), "role": role, "display_kind": kind}
    if role == "session_meta" or kind == "hidden":
        return None
    if role == "user" and "Hermes Agent Manager opened this conversation]" in f"{text}{r.get('display_metadata') or ''}"[:4000]:
        return None  # not something the owner wrote (server/app_platform.py)
    if role == "tool":
        out, cut = text[:MAX_TEXT], len(text) > MAX_TEXT
        return {**base, "kind": "tool_result", "tool_call_id": r.get("tool_call_id"), "name": r.get("tool_name"),
                "text": out, "truncated": cut}
    if role == "assistant":
        calls = []
        for c in _json(r.get("tool_calls")) or []:
            if not isinstance(c, dict):
                continue
            fn = c.get("function") if isinstance(c.get("function"), dict) else {}
            args = fn.get("arguments") if fn else c.get("arguments")
            name = fn.get("name") or c.get("name") or "tool"
            if name == "tool_call":
                # Provider wrapper: {"calls": [{"name": ..., "arguments": {...}}, ...]} -> show the real tools.
                inner = _json(args) if isinstance(args, str) else args
                calls_in = inner.get("calls") if isinstance(inner, dict) else None
                if isinstance(calls_in, list) and calls_in:
                    names = [str(x.get("name", "tool")) for x in calls_in if isinstance(x, dict)]
                    name = ", ".join(_short_tool(n) for n in names[:4]) + ("…" if len(names) > 4 else "")
                    first = calls_in[0].get("arguments") if isinstance(calls_in[0], dict) else None
                    args = first if len(calls_in) == 1 else calls_in
            if isinstance(args, str):
                parsed = _json(args)
                args = json.dumps(parsed, indent=2, ensure_ascii=False) if parsed is not None else args
            elif args is not None:
                args = json.dumps(args, indent=2, ensure_ascii=False)
            calls.append({"id": c.get("id") or c.get("call_id"), "name": name,
                          "args": (args or "")[:20_000]})
        reasoning = r.get("reasoning") if isinstance(r.get("reasoning"), str) else None
        if not text.strip() and not calls and not reasoning:
            return None
        text, media = split_media(text)
        return {**base, "kind": "assistant", "text": text[:MAX_TEXT], "tool_calls": calls, "media": public_media(media),
                "reasoning": (reasoning or "")[:20_000] or None, "meta": _safe_meta(meta)}
    if role == "user" and (m := _REPORT_RE.match(text)):
        body, media = split_media(text[m.end():])
        return {**base, "role": "assistant", "kind": "assistant", "text": f"**{m[1]}**\n\n{body}"[:MAX_TEXT], "tool_calls": [],
                "media": public_media(media), "reasoning": None, "meta": _safe_meta(meta), "report": m[1]}
    if role == "user":
        k = "user"
        text, wrapper, notice_title = unwrap_user(text)
        if kind == "internal_notification" or wrapper == "notice":
            # Gateway/runtime scaffolding (background-process results, internal notifications): a neutral,
            # collapsed system note — never shown as something the owner typed.
            return {**base, "kind": "notice", "title": redact_text(notice_title or "Gateway notification"),
                    "text": redact_text(text)[:MAX_TEXT], "media": []}
        text, media = split_media(text)
        sub = meta.get("submission_id") if isinstance(meta.get("submission_id"), str) else None
        return {**base, "kind": k, "text": text[:MAX_TEXT], "steer": kind == "steer" or wrapper == "steer", "meta": _safe_meta(meta),
                "media": public_media(media),
                # Correlation keys for the web client's optimistic/pending bubbles (opaque ids, no paths).
                "submission_id": sub, "admission_id": r.get("platform_message_id") if sub else None}
    if role == "system":
        return {**base, "kind": "system", "text": text[:4000]}
    return None


def _short_tool(name: str) -> str:
    """mcp__server__tool -> server.tool"""
    if name.startswith("mcp__"):
        parts = name.split("__")
        if len(parts) >= 3:
            return f"{parts[1]}.{'__'.join(parts[2:])}"
    return name


def _safe_meta(meta: dict) -> dict:
    out = {}
    if not isinstance(meta, dict):
        return out
    for k in ("attachments", "voice", "audio", "media", "transcribed", "source", "platform"):
        if k in meta:
            out[k] = meta[k]
    if "gateway_input_owner" in meta:
        out["via_gateway"] = True
    if meta.get("submission_id"):
        out["via_app"] = True  # submitted by an app client (Hermes Agent Manager / Hermes app), not received from the chat app
    return out


# ---------------------------------------------------------------------------------------------- sub-agents

_LIVE_STATES = {"running", "claimed"}
_FAILED_OUTCOMES = {"failed", "error", "timeout", "interrupted", "stalled", "unknown"}


def _pid_alive(pid) -> bool:
    try:
        return isinstance(pid, int) and pid > 0 and psutil.pid_exists(pid)
    except OSError:
        return False


def subagents_of(profile: str, parent_id: str) -> list[dict]:
    """Delegated children of a session, read-only from state.db:
    sessions(source='subagent', parent_session_id) + resumable_subagents(record_json) +
    the parent's delegate_task tool results (status/summary) + async_delegations (background units)."""
    if not SESSION_ID_RE.match(parent_id or ""):
        return []
    try:
        with _db(profile) as con:
            scols = _cols(con, "sessions")
            want = [c for c in ("id", "title", "started_at", "ended_at", "end_reason", "message_count", "model",
                                "model_config", "last_activity_at", "tool_call_count") if c in scols]
            kids = [dict(r) for r in con.execute(
                f"SELECT {', '.join(want)} FROM sessions WHERE source='subagent' AND parent_session_id=? "
                f"ORDER BY started_at", (parent_id,))]
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            resumable = {}
            if "resumable_subagents" in tables:
                for r in con.execute("SELECT subagent_id, state, stop_cause, owner_pid, record_json, updated_at "
                                     "FROM resumable_subagents"):
                    rec = _json(r["record_json"]) or {}
                    owners = rec.get("owners") or []
                    if rec.get("session_id") in {k["id"] for k in kids} or parent_id in owners:
                        resumable[r["subagent_id"]] = {**dict(r), "record": rec}
            results = {}
            for (content,) in con.execute("SELECT content FROM messages WHERE session_id=? AND role='tool' "
                                          "AND tool_name='delegate_task'", (parent_id,)):
                data = _json(content) or {}
                for res in data.get("results") or [] if isinstance(data, dict) else []:
                    if isinstance(res, dict) and res.get("subagent_id"):
                        results[res["subagent_id"]] = res
            asyncs = []
            if "async_delegations" in tables:
                pid = "owner_pid" if "owner_pid" in _cols(con, "async_delegations") else "NULL"
                for r in con.execute(f"SELECT delegation_id, state, dispatched_at, completed_at, event_json, task_json, {pid} AS owner_pid "
                                     "FROM async_delegations WHERE parent_session_id=? OR origin_session_id=?",
                                     (parent_id, parent_id)):
                    asyncs.append(dict(r))
    except (sqlite3.Error, StoreError):
        return []
    out = []
    seen = set()
    for k in kids:
        cfg = _json(k.pop("model_config", None)) or {}
        said = cfg.get("_subagent_id") if isinstance(cfg, dict) else None
        rz = resumable.get(said) or {}
        rec = rz.get("record") or {}
        res = results.get(said) or {}
        state = rz.get("state")
        if k.get("ended_at") is None and (state in _LIVE_STATES and _pid_alive(rz.get("owner_pid")) or not rz):
            status = "running" if k.get("ended_at") is None else "finished"
        else:
            outcome = res.get("status") or rec.get("outcome") or state
            if outcome == "completed":
                status = "finished"
            elif outcome in ("interrupted",) or state in ("stopped", "resumable"):
                status = "interrupted" if (outcome == "interrupted" or rz.get("stop_cause")) else "failed"
            elif outcome in _FAILED_OUTCOMES:
                status = "failed"
            else:
                status = "finished" if k.get("ended_at") else "unknown"
        seen.add(said)
        out.append({
            "session_id": k["id"], "subagent_id": said, "title": k.get("title"), "status": status,
            "state": state, "outcome": res.get("status") or rec.get("outcome"),
            "goal": redact_text(str(rec.get("goal") or (k.get("title") or "").removeprefix("Subagent: "))[:4000]),
            "context": redact_text(str(rec.get("context") or "")[:6000]),
            "summary": redact_text(str(res.get("summary") or "")[:6000]),
            "error": redact_text(str(res.get("error") or rec.get("failure_reason") or "")[:2000]),
            "stop_cause": rz.get("stop_cause"), "resume_mode": rec.get("resume_mode"),
            "model": k.get("model") or res.get("model"), "messages": k.get("message_count"),
            "tool_calls": k.get("tool_call_count"), "duration": res.get("duration_seconds"),
            "started_at": k.get("started_at"), "ended_at": k.get("ended_at"),
            "last_at": k.get("last_activity_at") or k.get("ended_at") or k.get("started_at"),
            "delegation_id": rec.get("delegation_id"), "background": False,
        })
    by_deleg = {o["delegation_id"]: o for o in out if o.get("delegation_id")}
    for a in asyncs:
        twin = by_deleg.get(a.get("delegation_id"))
        if twin is not None:
            # A background delegation and its child session are one unit: show it once, tagged background.
            twin["background"] = True
            continue
        ev = _json(a.get("event_json")) or {}
        task = _json(a.get("task_json")) or {}
        # One whose Hermes process is gone (a restart in the middle) never gets another state.
        live = a.get("state") in ("running", "stalling", "finalizing") and (a.get("owner_pid") is None or _pid_alive(a["owner_pid"]))
        out.append({
            "session_id": None, "subagent_id": None, "delegation_id": a.get("delegation_id"), "background": True,
            "title": "Background delegation", "status": "running" if live else (
                "finished" if a.get("state") == "completed" else "failed"),
            "state": a.get("state"), "outcome": ev.get("status"),
            "goal": redact_text(str(task.get("goal") or ev.get("goal") or "")[:4000]),
            "context": redact_text(str(task.get("context") or ev.get("context") or "")[:6000]),
            "summary": redact_text(str(ev.get("summary") or "")[:6000]),
            "error": redact_text(str(ev.get("error") or "")[:2000]),
            "started_at": a.get("dispatched_at"), "ended_at": a.get("completed_at"),
            "last_at": a.get("completed_at") or a.get("dispatched_at"),
        })
    return out


def row_by_id(profile: str, sid: str, row_id: int) -> dict | None:
    """One stored row as the clients see it, with the files that belong to it."""
    rows = HermesStore().messages(profile, sid, after_id=int(row_id) - 1, limit=1) if int(row_id) > 1 else \
        HermesStore().messages(profile, sid, before_id=2, limit=1)
    return rows[0] if rows and rows[0].get("id") == int(row_id) else None


def row_media_path(profile: str, sid: str, row_id: int, index: int) -> tuple[str, str] | None:
    """(kind, path) of the index-th media note in one stored row of one session (server-side only)."""
    if not SESSION_ID_RE.match(sid or ""):
        return None
    try:
        with _db(profile) as con:
            r = con.execute("SELECT content FROM messages WHERE id=? AND session_id=?", (int(row_id), sid)).fetchone()
    except (sqlite3.Error, StoreError, ValueError):
        return None
    if not r or not isinstance(r["content"], str):
        return None
    _text, items = split_media(r["content"])
    if not 0 <= index < len(items):
        return None
    return items[index]["kind"], items[index]["path"]
