"""Rename / delete / export Hermes sessions through Hermes' own CLI (never by writing state.db).

  hermes -p <profile> sessions rename <id> <title...>
  hermes -p <profile> sessions delete --yes <id>          (Hermes also removes the session's sub-agent children)
  hermes -p <profile> sessions export --session-id <id> --format jsonl <file>

Refused here, before Hermes is asked:
  * the session the gateway currently routes as a profile's live chat-app conversation (gateway_routing
    agent:<profile>:<platform>:dm:...) — neither renamed nor deleted from the web;
  * a session with a running turn (Hermes itself also refuses a busy delete).
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from . import config
from .hermes_store import SESSION_ID_RE, HermesStore, subagents_of

HERMES_BIN = os.environ.get("HAM_HERMES_BIN", str(config.HOME / ".local" / "bin" / "hermes"))
EXPORT_DIR = config.DATA_DIR / "exports"
TITLE_MAX = 120


class AdminError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _run(profile: str, args: list[str], timeout: int = 120) -> str:
    env = {**os.environ, "NO_COLOR": "1", "TERM": "dumb"}
    try:
        r = subprocess.run([HERMES_BIN, "-p", profile, "sessions", *args], capture_output=True, text=True,
                           timeout=timeout, env=env, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise AdminError("the hermes command is not available to the web app", 500)
    except subprocess.TimeoutExpired:
        raise AdminError("hermes did not answer in time", 504)
    out = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    out = re.sub(r"\x1b\[[0-9;]*m", "", out)
    if r.returncode != 0:
        raise AdminError(out.splitlines()[-1][:300] if out else f"hermes exited {r.returncode}", 409)
    return out[-2000:]


def live_chat_ids(store: HermesStore) -> dict[str, str]:
    """{session_id: profile} for every profile's currently routed chat-app conversations."""
    out = {}
    for p in config.PROFILES:
        out.update(dict.fromkeys(store.routed_ids(p), p))
    return out


def check(store: HermesStore, profile: str, sid: str, running: bool) -> dict:
    """The session's row, or AdminError explaining why it can't be renamed/deleted from here."""
    if profile not in config.PROFILES or not SESSION_ID_RE.match(sid or ""):
        raise AdminError("invalid session")
    row = store.session(profile, sid)
    if not row:
        raise AdminError("session not found", 404)
    live = live_chat_ids(store)
    if sid in live:
        raise AdminError("This is a live conversation in a chat app. "
                         "It can't be renamed or deleted from the web (the chat app would lose its conversation).", 409)
    if running:
        raise AdminError("A turn is running in this session. Wait for it to finish (or stop it) first.", 409)
    return row


def info(store: HermesStore, profile: str, sid: str, running: bool) -> dict:
    """What the confirm dialog shows, plus whether the action is allowed and why not."""
    row = store.session(profile, sid) if SESSION_ID_RE.match(sid or "") else None
    if not row:
        raise AdminError("session not found", 404)
    kids = [k for k in subagents_of(profile, sid) if k.get("session_id")]
    reason = None
    try:
        check(store, profile, sid, running)
    except AdminError as exc:
        reason = str(exc)
    return {"id": sid, "profile": profile, "title": row.get("title"), "source": row.get("source"),
            "message_count": row.get("message_count"), "children": len(kids),
            "allowed": reason is None, "reason": reason}


def rename(store: HermesStore, profile: str, sid: str, title: str, running: bool) -> dict:
    check(store, profile, sid, running)
    title = " ".join(str(title or "").split())
    if not title or len(title) > TITLE_MAX:
        raise AdminError(f"title must be 1–{TITLE_MAX} characters")
    _run(profile, ["rename", sid, title])
    return {"ok": True, "title": title}


def export(profile: str, sid: str) -> dict:
    if profile not in config.PROFILES or not SESSION_ID_RE.match(sid or ""):
        raise AdminError("invalid session")
    EXPORT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", sid)[:100]
    dest = EXPORT_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{profile}-{safe}.jsonl"
    _run(profile, ["export", "--session-id", sid, "--format", "jsonl", "--yes", str(dest)], timeout=300)
    if not dest.is_file():
        raise AdminError("hermes reported success but no export file was written", 500)
    dest.chmod(0o600)
    return {"ok": True, "file": f"exports/{dest.name}", "bytes": dest.stat().st_size}


def delete(store: HermesStore, profile: str, sid: str, running: bool, *, export_first: bool) -> dict:
    row = check(store, profile, sid, running)
    kids = [k["session_id"] for k in subagents_of(profile, sid) if k.get("session_id")]
    exported = export(profile, sid) if export_first else None
    _run(profile, ["delete", "--yes", sid])
    gone_children = [k for k in kids if not store.session(profile, k)]
    return {"ok": True, "deleted": sid, "title": row.get("title"), "exported": exported,
            "children": len(kids), "children_removed": len(gone_children)}
