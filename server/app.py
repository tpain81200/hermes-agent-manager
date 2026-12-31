"""Hermes Agent Manager: aiohttp application (REST + WebSocket for browsers and apps + static web app)."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from aiohttp import WSMsgType, web

from . import claude_sessions as cs
from . import config, cron, manage
from .fsutil import WriteError, atomic_write
from .gateway_bridge import GatewayBridge, GatewayError
from .hermes_store import HermesStore
from .security import bearer, guard, origin_ok
from . import agentline, app_platform, approvals, auth, channel, documents, followup, hermes_voice, live, move_run, news, owner_input, pictures, platforms, reads, redact, routes_claude_live, routes_extra, routes_settings, servers, settings, tidy, updates, voice
from .hermes_store import remember_app_chat, subagents_of

log = logging.getLogger("ham.app")

PREFS_PATH = config.DATA_DIR / "prefs.json"
MAX_WATCHES_PER_CONN = 16
PREF_KEY_RE = re.compile(r"^(hermes:(?:s[0-9a-f]{8}~)?[a-z0-9_-]{1,64}:[A-Za-z0-9_.:-]{1,128}|claude:[0-9a-f-]{36}(:agent-[0-9a-f]{6,64})?)$")
PREF_KINDS = ("pins", "archived", "hidden")

AUDIO_EXT = {".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg",
             ".wav": "audio/wav", ".aac": "audio/aac", ".webm": "audio/webm", ".flac": "audio/flac"}
IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


def jerr(message: str, status: int = 400, **extra):
    return web.json_response({"error": message, **extra}, status=status)


def _profile(request, key="profile", allow_all=False) -> str:
    p = request.query.get(key, "")
    if allow_all and p in ("", "all"):
        return "all"
    if p not in config.PROFILES:
        raise web.HTTPBadRequest(text=json.dumps({"error": "unknown profile"}), content_type="application/json")
    return p


async def _json_body(request, limit=2 * 1024 * 1024) -> dict:
    if request.content_length and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise web.HTTPBadRequest(text=json.dumps({"error": "invalid JSON"}), content_type="application/json")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text=json.dumps({"error": "JSON object expected"}), content_type="application/json")
    return data


def _write_errors(fn):
    async def wrapper(request):
        try:
            return await fn(request)
        except WriteError as exc:
            return jerr(str(exc), exc.status)
        except cs.MoveError as exc:
            return jerr(str(exc), exc.status)
        except GatewayError as exc:
            return jerr(exc.message, 502, gateway=exc.to_dict())
    return wrapper


# ------------------------------------------------------------------------------------------- prefs

_prefs_lock = asyncio.Lock()


def load_prefs() -> dict:
    try:
        data = json.loads(PREFS_PATH.read_text("utf-8"))
        if isinstance(data, dict):
            data.setdefault("pins", {})
            data.setdefault("archived", {})
            data.setdefault("hidden", {})
            return data
    except (OSError, ValueError):
        pass
    return {"pins": {}, "archived": {}, "hidden": {}}


async def api_prefs(request):
    return web.json_response(load_prefs())


async def api_prefs_set(request):
    body = await _json_body(request)
    key = body.get("key")
    kind = body.get("kind")
    if not isinstance(key, str) or not PREF_KEY_RE.match(key) or kind not in PREF_KINDS:
        return jerr("invalid preference")
    async with _prefs_lock:
        prefs = load_prefs()
        if body.get("value"):
            prefs[kind][key] = time.time()
        else:
            prefs[kind].pop(key, None)
        PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(PREFS_PATH, json.dumps(prefs, indent=1), mode=0o600)
    return web.json_response(prefs)


async def api_chat_read(request):
    """The owner has read an agent's main conversation, up to the message of time `at`. Every device is told."""
    body = await _json_body(request)
    profile, sid, at = body.get("profile"), body.get("session_id"), body.get("at")
    if profile not in config.PROFILES:
        return jerr("unknown profile")
    if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float)) or not 0 <= at < 1e11):
        return jerr("invalid time")
    main = await asyncio.to_thread(request.app["store"].chat_session, profile)
    if not main or main.get("id") != sid:
        return web.json_response({"ok": True, "main": False})
    at, changed = await asyncio.to_thread(reads.mark, profile, at)
    if changed:
        await _broadcast(request.app, {"type": "read", "profile": profile, "at": at})
    return web.json_response({"ok": True, "main": True, "read_at": at})


# ------------------------------------------------------------------------------------------- core

async def api_bootstrap(request):
    store: HermesStore = request.app["store"]
    bridge: GatewayBridge = request.app["bridge"]

    def collect():
        agents = []
        for p in config.AGENT_PROFILES:
            sig = store.chat_session(p)
            pin = os.environ.get(f"HAM_TEST_PIN_{p.upper()}")  # test-only: stand-in for the chat session
            if pin:
                sig = store.session(p, pin)
            agents.append({"id": p, "label": config.PROFILE_LABELS.get(p, p.title()), "picture": pictures.version(p),
                           "chat": _pinned_view(sig)})
        return agents

    agents = await asyncio.to_thread(collect)
    return web.json_response({
        "app": config.APP_ID, "version": config.VERSION, "api": config.API_VERSION, "name": settings.load()["name"],
        "instance": request.app["servers"].instance,
        "profiles": [{"id": p, "label": config.PROFILE_LABELS.get(p, p.title()), "agent": p in config.AGENT_PROFILES,
                      "picture": pictures.version(p)}
                     for p in config.PROFILES if config.profile_home(p).is_dir()],
        "agents": agents,
        "platforms": {**platforms.LABELS, **{a["chat"]["source"]: platforms.label(a["chat"]["source"]) for a in agents
                                             if a["chat"] and platforms.is_chat(a["chat"]["source"])},
                      **({"signal": "App"} if await asyncio.to_thread(channel.app_only) else {})},
        "voice": await asyncio.to_thread(live.public_status),
        "features": {"agent_line": len(config.PROFILES) > 1, "owner_input": True, "system_cron": True,
                     "claude_code": config.CLAUDE_DIR.is_dir()},
        "timezone": config.TIMEZONE,
        "allow_writes": config.ALLOW_WRITES,
        "bridge": bridge.status(),
        "home": str(config.HOME),
        "import_storage": config.IMPORT_STORAGE,
        "update": request.app["updates"].view(),
    })


def _pinned_view(sig: dict | None) -> dict | None:
    if not sig:
        return None
    return {k: sig.get(k) for k in ("id", "title", "source", "message_count", "last_activity_at", "started_at",
                                    "ended_at", "routed", "lineage", "chat_type", "model")}


async def api_status(request):
    bridge: GatewayBridge = request.app["bridge"]
    gw = await asyncio.to_thread(manage.gateway_status)
    running = await asyncio.to_thread(cs.running_processes)
    watches = {f"{w.profile}:{w.requested_id}": {"running": w.running, "pending": len(w.pending)}
               for w in bridge.watches.values()}
    return web.json_response({"gateway": gw, "bridge": bridge.status(), "claude_running": len(
        [p for p in running if not p["hermes_internal"]]), "watches": watches, "now": time.time()})


# ------------------------------------------------------------------------------------------- hermes

async def api_hermes_sessions(request):
    store: HermesStore = request.app["store"]
    profile = _profile(request, allow_all=True)
    include_hidden = request.query.get("include_hidden") == "1"
    profiles = config.PROFILES if profile == "all" else [profile]

    def collect():
        rows = []
        for p in profiles:
            if config.profile_home(p).is_dir():
                rows.extend(store.list_sessions(p, include_hidden=include_hidden))
        pinned = {}
        for p in config.AGENT_PROFILES:
            if p in profiles:
                s = store.chat_session(p)
                if s:
                    pinned[p] = s["id"]
        rows.sort(key=lambda r: r.get("last_at") or 0, reverse=True)
        # Last message of each agent's live conversation, for the "Live Agent Sessions" rows.
        for r in rows:
            if pinned.get(r["profile"]) == r["id"]:
                r["last_message"] = _last_message(store, r["profile"], r["id"])
                r["read_at"] = reads.read_at(r["profile"], (r["last_message"] or {}).get("ts"))
        _settle_helpers(rows)
        return rows, pinned

    rows, pinned = await asyncio.to_thread(collect)
    bridge: GatewayBridge = request.app["bridge"]
    running = {(w.profile, w.requested_id): w.running for w in bridge.watches.values()}
    running.update(await _live_running(request.app, profiles))
    jobs = await asyncio.to_thread(cron.jobs_from_files) if any(r.get("source") == "cron" for r in rows) else []
    for r in rows:
        r["chat_pinned"] = pinned.get(r["profile"]) == r["id"]
        r["turn_running"] = bool(running.get((r["profile"], r["id"]), False))
        # Scheduled / one-shot runs are not conversations: the Chats list hides them by default.
        r["machine"] = r.get("source") in cron.MACHINE_SOURCES
        if isinstance(r.get("preview"), str):
            r["preview"] = live.plain(r["preview"])
        if r.get("source") == "cron":
            j = cron.job_for_session(r["profile"], r.get("title"), jobs)
            r["cron_job"] = {"id": j.get("id"), "name": j.get("name"), "profile": j.get("profile")} if j else None
    return web.json_response({"sessions": rows, "pinned": pinned})


def _settle_helpers(rows: list[dict]) -> None:
    """A sub-agent whose Hermes process went away in the middle never gets its end stored. It is not running."""
    parents = {(r["profile"], r["parent_session_id"]) for r in rows
               if r.get("source") == "subagent" and r.get("ended_at") is None and r.get("parent_session_id")}
    status = {(p, k["session_id"]): k["status"] for p, up in parents for k in subagents_of(p, up)}
    for r in rows:
        s = status.get((r["profile"], r["id"]))
        if r.get("ended_at") is None and s not in (None, "running"):
            r["ended_at"], r["end_reason"] = r.get("last_at"), r.get("end_reason") or s


def _last_message(store: HermesStore, profile: str, sid: str) -> dict | None:
    """Newest user/assistant row with visible text (wrappers and media notes already stripped)."""
    try:
        rows = store.messages(profile, sid, limit=40)
    except Exception:  # noqa: BLE001
        return None
    for r in reversed(rows):
        if r.get("role") in ("user", "assistant") and r.get("kind") not in ("notice",) and (r.get("text") or "").strip():
            return {"role": r["role"], "text": live.plain(r["text"])[:160], "ts": r.get("ts")}
        if r.get("role") in ("user", "assistant") and r.get("media"):
            return {"role": r["role"], "text": "(attachment)", "ts": r.get("ts")}
    return None


async def _live_running(app, profiles) -> dict:
    """{(profile, session_id): running} from the gateway's live session list (cached for 3 s)."""
    bridge: GatewayBridge = app["bridge"]
    mem = app["mem"]
    cached = mem.get("live_running")
    if cached and time.time() - cached[0] < 3:
        return cached[1]
    out = {}
    if bridge.connected:
        for p in profiles:
            if p not in config.PROFILES or not config.profile_home(p).is_dir():
                continue
            try:
                res = await bridge.call("session.list", {"profile": p, "limit": 50}, timeout=3)
            except GatewayError:
                continue
            for s in (res.get("sessions") or []) if isinstance(res, dict) else []:
                if isinstance(s, dict) and s.get("running"):
                    sid = s.get("session_id") or s.get("id")
                    out[(p, sid)] = True
    mem["live_running"] = (time.time(), out)
    return out


async def api_hermes_session(request):
    store: HermesStore = request.app["store"]
    profile = _profile(request)
    sid = request.query.get("id", "")
    s = await asyncio.to_thread(store.session, profile, sid)
    if not s:
        return jerr("session not found", 404)
    routed = await asyncio.to_thread(store.routed_chat, profile)
    s["main"] = bool(routed and routed["session_id"] == sid)  # the conversation a new message in its chat app lands in
    s["routed"] = sid in await asyncio.to_thread(store.routed_ids, profile)  # also other chats and threads still open
    s["routed_session_id"] = routed["session_id"] if routed else None
    # Which sessions can be continued from here: gateway-owned conversations that are still open.
    # Channels and groups stay read-only here: a reply there would be read by other people.
    s["chat_platform"] = platforms.is_chat(s.get("source"))
    s["can_send"] = s.get("ended_at") is None and (s.get("chat_type") == "dm" if s["chat_platform"]
                                                   else s.get("source") in platforms.CONTINUABLE)
    if s.get("source") == "cron":
        j = cron.job_for_session(profile, s.get("title"), await asyncio.to_thread(cron.jobs_from_files))
        s["cron_job"] = {"id": j.get("id"), "name": j.get("name"), "profile": j.get("profile")} if j else None
    if s.get("source") == "subagent" and s.get("parent_session_id"):
        kids = await asyncio.to_thread(subagents_of, profile, s["parent_session_id"])
        s["subagent"] = next((k for k in kids if k.get("session_id") == sid), None)
        parent = await asyncio.to_thread(store.session, profile, s["parent_session_id"])
        s["parent"] = {"id": s["parent_session_id"], "title": (parent or {}).get("title"),
                       "source": (parent or {}).get("source"), "exists": bool(parent)}
    s.pop("model_config", None)
    return web.json_response(s)


async def api_hermes_messages(request):
    store: HermesStore = request.app["store"]
    profile = _profile(request)
    sid = request.query.get("id", "")
    try:
        after = int(request.query.get("after_id", "0") or 0)
        before = int(request.query.get("before_id", "0") or 0) or None
        limit = int(request.query.get("limit", "150"))
    except ValueError:
        return jerr("invalid paging")
    rows = await asyncio.to_thread(store.messages, profile, sid, after_id=after, before_id=before, limit=limit)
    await asyncio.to_thread(annotate_voice, profile, sid, rows)
    return web.json_response({"rows": redact.mask_live_tree(rows), "has_more": (not after) and len(rows) >= limit})


def annotate_voice(profile: str, sid: str, rows: list[dict]) -> None:
    """Attach web voice notes (recorded clip / synthesized reply) to the rows whose text they belong to."""
    entries = voice.entries(profile, sid)
    if not entries:
        return
    by_key = {}
    for e in entries:
        by_key.setdefault((e["kind"], e.get("text_key")), e)
    for r in rows:
        kind = "in" if r.get("kind") == "user" else "out" if r.get("kind") == "assistant" else None
        if kind and r.get("text"):
            e = by_key.get((kind, voice.text_key(r["text"])))
            if e:
                r["voice"] = {k: e.get(k) for k in ("id", "kind", "mime", "transcript", "duration")}


def _media_roots(profile: str) -> list[Path]:
    home = config.profile_home(profile)
    roots = [home / "cache" / "documents", home / "cache" / "images", home / "cache" / "audio", home / "audio_cache",
             home / "image_cache", config.HERMES_HOME / "audio_cache", config.HERMES_HOME / "image_cache",
             config.HERMES_HOME / "cache" / "documents", config.HERMES_HOME / "cache" / "images"]
    return [r for r in roots if r.is_dir()]


async def api_media_row(request):
    """An attachment of a stored message, addressed by (session, row id, index) — the browser never sees a path.
    The path comes from the row's own media note and must resolve inside the profile's Hermes media caches."""
    profile = _profile(request)
    try:
        row_id = int(request.query.get("id", ""))
        index = int(request.query.get("i", "0"))
    except ValueError:
        return jerr("invalid id")
    found = await asyncio.to_thread(hermes_store_row_media, profile, request.query.get("session", ""), row_id, index)
    kept = await asyncio.to_thread(_kept_file, profile, request.query.get("session", ""), row_id, index)
    if kept:
        path, name = kept
        ctype = app_platform.content_type(name)
        how = "inline" if ctype != "application/octet-stream" else "attachment"
        return web.FileResponse(path, headers={"Content-Type": ctype, "Content-Disposition": f"{how}; filename*=UTF-8''{quote(name)}",
                                               "Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"})
    if not found:
        return jerr("no longer available", 410)  # 410 not 404: old media is expected to be gone, and not an error
    return _serve_media_file(profile, found[1])


def _kept_file(profile, sid, row_id, index):
    """A file the agent sent through the app's own platform (server/app_platform.py keeps a copy)."""
    from .hermes_store import row_by_id
    row = row_by_id(profile, sid, row_id)
    return app_platform.file_of(profile, row, index) if row else None


def hermes_store_row_media(profile, sid, row_id, index):
    from .hermes_store import row_media_path
    return row_media_path(profile, sid, row_id, index)


def _serve_media_file(profile: str, raw: str):
    if not isinstance(raw, str) or not raw.startswith("/") or "\0" in raw or len(raw) > 1024:
        return jerr("not found", 404)
    path = Path(raw)
    ext = path.suffix.lower()
    ctype = AUDIO_EXT.get(ext) or IMAGE_EXT.get(ext)
    if not ctype:
        return jerr("unsupported media type", 415)
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return jerr("no longer available", 410)
    ok = False
    for root in _media_roots(profile):
        try:
            real.relative_to(root.resolve())
            ok = True
            break
        except ValueError:
            continue
    if not ok:
        return jerr("not found", 404)
    if not real.is_file():
        return jerr("no longer available", 410)
    resp = web.FileResponse(real, headers={"Content-Type": ctype, "Content-Disposition": "inline",
                                           "Cache-Control": "private, max-age=3600"})
    return resp


@_write_errors
async def api_chat_attach(request):
    bridge: GatewayBridge = request.app["bridge"]
    body = await _json_body(request, limit=16 * 1024 * 1024)
    profile = body.get("profile")
    if profile not in config.AGENT_PROFILES and profile not in config.PROFILES:
        return jerr("unknown profile")
    data = body.get("data_b64")
    if not isinstance(data, str) or not data:
        return jerr("no data")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return jerr("invalid base64")
    if len(raw) > 10 * 1024 * 1024:
        return jerr("image too large (10 MB max)", 413)
    res = await bridge.stage_image(profile, str(body.get("session_id") or ""), data,
                                   str(body.get("filename") or "image.png"))
    return web.json_response(res)


async def api_chat_document(request):
    """Save a spreadsheet/PDF/Office/text file in the profile's Hermes document cache and return the note line
    the browser appends to the message text (the gateway admits only image attachments; see server/documents.py)."""
    # Only this route may exceed the app-wide body cap: a 25 MB file is ~33.4 MB as base64.
    if "body" not in request:  # else servers.py has read it, under the same limit
        request = request.clone(client_max_size=documents.MAX_DOC_REQUEST)
    body = await _json_body(request, limit=documents.MAX_DOC_REQUEST)
    profile = body.get("profile")
    if profile not in config.AGENT_PROFILES and profile not in config.PROFILES:
        return jerr("unknown profile")
    filename = body.get("filename")
    if not isinstance(filename, str) or not filename.strip() or len(filename) > 1024:
        return jerr("invalid file name")
    try:
        documents.sanitize_filename(filename)  # cheap type check before decoding 30 MB of base64
    except documents.DocumentError as exc:
        return jerr(exc.message, exc.status)
    data = body.get("data_b64")
    if not isinstance(data, str) or not data:
        return jerr("no data")
    if len(data) > documents.MAX_DOC_BYTES * 4 // 3 + 4:
        return jerr(f"file too large ({documents.MAX_DOC_BYTES // (1024 * 1024)} MB max)", 413)
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return jerr("invalid base64")
    try:
        res = await asyncio.to_thread(documents.save_document, profile, filename, raw)
    except documents.DocumentError as exc:
        return jerr(exc.message, exc.status)
    except OSError as exc:
        log.warning("document save failed profile=%s: %s", profile, exc.__class__.__name__)
        return jerr("could not save the file", 500)
    log.info("document staged profile=%s bytes=%d", profile, res["size"])
    return web.json_response(res)


@_write_errors
async def api_chat_new(request):
    """Start a new conversation with an agent. For an agent without a chat app it becomes its main one here."""
    body = await _json_body(request)
    profile = body.get("profile")
    if profile not in config.PROFILES:
        return jerr("unknown profile")
    title = " ".join(str(body.get("title") or "").split())[:120] or None
    sid = await request.app["bridge"].new_session(profile, title)
    await asyncio.to_thread(remember_app_chat, profile, sid)
    log.info("new conversation profile=%s session=%s", profile, sid)
    return web.json_response({"ok": True, "profile": profile, "session_id": sid})


async def api_bridge_selftest(request):
    return web.json_response(await request.app["bridge"].probe())


# ------------------------------------------------------------------------------------------- claude

async def api_claude_sessions(request):
    rows = routes_claude_live.annotate_remote(request.app, await asyncio.to_thread(cs.list_sessions))
    running = routes_claude_live.annotate_running(request.app, await asyncio.to_thread(cs.running_processes))
    titles = {r["id"]: r["title"] for r in rows}
    for p in running:
        p["title"] = titles.get(p["session_id"]) if p["session_id"] else None
    return web.json_response({"sessions": rows, "running": running, "now": time.time()})


async def api_claude_running(request):
    running = routes_claude_live.annotate_running(request.app, await asyncio.to_thread(cs.running_processes))
    return web.json_response({"running": running, "now": time.time()})


async def api_claude_transcript(request):
    sid = request.query.get("id", "")
    try:
        before = int(request.query["before"]) if request.query.get("before") else None
        limit = int(request.query.get("limit", "300"))
    except ValueError:
        return jerr("invalid paging")
    data = await asyncio.to_thread(cs.transcript, sid, before=before, limit=limit)
    if data is None:
        data = routes_claude_live.new_session_stub(request.app, sid)
    if data is None:
        return jerr("session not found", 404)
    data["live"] = request.app["cc"].snapshot(sid)
    if data["live"].get("managed"):
        data["remote_on"] = bool((data["live"].get("remote") or {}).get("enabled"))
    return web.json_response(data)


@_write_errors
async def api_claude_move(request):
    if not config.ALLOW_WRITES:
        return jerr("writes are disabled on this deployment", 403)
    body = await _json_body(request)
    if body.get("confirm") is not True:
        return jerr("confirmation required", 400)
    res = await asyncio.to_thread(cs.move_session, str(body.get("id", "")), str(body.get("project", "")),
                                  str(body.get("direction", "")))
    log.info("claude session %s %s (%s)", res["id"], res["direction"], res["project"])
    return web.json_response(res)


# ------------------------------------------------------------------------------------------- manage

async def api_manage_profiles(request):
    data = await asyncio.to_thread(manage.profiles_overview, request.app["store"])
    return web.json_response({"profiles": data})


@_write_errors
async def api_skills(request):
    profile = _profile(request)
    return web.json_response({"skills": await asyncio.to_thread(manage.list_skills, profile),
                              "writable": config.ALLOW_WRITES})


@_write_errors
async def api_skill(request):
    profile = _profile(request)
    return web.json_response(await asyncio.to_thread(manage.read_skill, profile, request.query.get("path", "")))


@_write_errors
async def api_skill_write(request):
    body = await _json_body(request)
    profile = body.get("profile")
    dry = request.match_info["action"] == "preview"
    if not dry and body.get("confirm") is not True:
        return jerr("confirmation required")
    res = await asyncio.to_thread(manage.write_skill, str(profile), str(body.get("path", "")), body.get("content"),
                                  body.get("base_sha256"), dry_run=dry)
    if not dry:
        log.info("skill saved profile=%s path=%s", profile, body.get("path"))
    return web.json_response(res)


@_write_errors
async def api_skill_create(request):
    body = await _json_body(request)
    if body.get("confirm") is not True:
        return jerr("confirmation required")
    res = await asyncio.to_thread(manage.create_skill, str(body.get("profile")), body.get("category") or None,
                                  str(body.get("name", "")), str(body.get("description", "")), body.get("content"))
    log.info("skill created profile=%s path=%s", body.get("profile"), res.get("path"))
    return web.json_response(res)


@_write_errors
async def api_skill_delete(request):
    body = await _json_body(request)
    if body.get("confirm") is not True:
        return jerr("confirmation required")
    res = await asyncio.to_thread(manage.delete_skill, str(body.get("profile")), str(body.get("path", "")),
                                  body.get("base_sha256"))
    log.info("skill deleted (moved to backups) profile=%s path=%s", body.get("profile"), body.get("path"))
    return web.json_response(res)


@_write_errors
async def api_memory(request):
    profile = _profile(request)
    return web.json_response(await asyncio.to_thread(manage.read_memory, profile))


@_write_errors
async def api_memory_write(request):
    body = await _json_body(request)
    dry = request.match_info["action"] == "preview"
    if not dry and body.get("confirm") is not True:
        return jerr("confirmation required")
    res = await asyncio.to_thread(manage.write_memory, str(body.get("profile")), str(body.get("target")),
                                  body.get("content"), body.get("base_sha256"), dry_run=dry)
    if not dry:
        log.info("memory saved profile=%s target=%s", body.get("profile"), body.get("target"))
    return web.json_response(res)


@_write_errors
async def api_cron(request):
    profile = _profile(request, allow_all=True)
    profiles = config.PROFILES if profile == "all" else [profile]
    jobs = []
    for p in profiles:
        if config.profile_home(p).is_dir():
            for j in await asyncio.to_thread(manage.list_cron, p):
                jobs.append({**j, "profile": p})
    return web.json_response({"jobs": jobs})


@_write_errors
async def api_config(request):
    profile = _profile(request)
    summary = await asyncio.to_thread(manage.config_summary, profile)
    text = await asyncio.to_thread(manage.config_redacted_text, profile)
    return web.json_response({"summary": summary, "yaml": text})


@_write_errors
async def api_logs(request):
    name = request.query.get("name", "gateway")
    profile = request.query.get("profile") or None
    if profile and profile not in config.PROFILES:
        return jerr("unknown profile")
    try:
        n = int(request.query.get("n", "200"))
    except ValueError:
        n = 200
    return web.json_response(await asyncio.to_thread(manage.log_tail, name, n, profile))


async def api_system(request):
    gw = await asyncio.to_thread(manage.gateway_status)
    disk = await asyncio.to_thread(manage.hermes_disk_usage)
    return web.json_response({"gateway": gw, "disk": disk, "bridge": request.app["bridge"].status()})


# ------------------------------------------------------------------------------------------- browser WS

class BrowserConn:
    def __init__(self, ws: web.WebSocketResponse, app):
        self.ws = ws
        self.app = app
        self.watching: dict[tuple[str, str], int] = {}  # (profile, sid) -> last db row id sent
        self.lock = asyncio.Lock()
        self.tasks: set = set()
        self.server = False  # another server that added this one, not the owner's browser or app
        self.links: dict[str, servers.Link] = {}

    async def send(self, msg: dict):
        if self.ws.closed:
            raise ConnectionError("closed")
        msg = redact.mask_live_tree(msg)
        async with self.lock:
            await self.ws.send_str(json.dumps(msg, default=str))


async def browser_ws(request):
    if bearer(request) is None and not origin_ok(request.headers.get("Origin"), request.app.get("port"), request.headers.get("Host")):
        return jerr("origin not allowed", 403)
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1024 * 1024, protocols=("ham.v1",))
    await ws.prepare(request)
    app = request.app
    bridge: GatewayBridge = app["bridge"]
    conn = BrowserConn(ws, app)
    conn.token = auth.credential(request)
    conn.server = servers.HEADER in request.headers
    app["browsers"].add(conn)
    bridge.listeners.add(conn.send)
    await conn.send({"type": "gateway", **bridge.status()})
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(data, dict):
                continue
            if len(conn.tasks) >= 32:
                continue  # a client flooding requests gets them dropped rather than queued
            task = asyncio.create_task(_handle_browser(conn, data))
            conn.tasks.add(task)
            task.add_done_callback(conn.tasks.discard)
    finally:
        app["browsers"].discard(conn)
        routes_claude_live.on_disconnect(conn)
        bridge.listeners.discard(conn.send)
        await bridge.unwatch(conn.send)
        for link in list(conn.links.values()):
            await link.close()
    return ws


async def _handle_browser(conn: BrowserConn, data: dict):
    bridge: GatewayBridge = conn.app["bridge"]
    op = data.get("op")
    nonce = data.get("nonce")
    if isinstance(op, str) and op.startswith("cc."):
        await routes_claude_live.handle_ws(conn, data)
        return
    if await servers.relay_op(conn, data):
        return
    profile = data.get("profile")
    sid = data.get("session_id")
    valid = profile in config.PROFILES and isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", sid or "")
    try:
        if op == "ping":
            await conn.send({"type": "pong", "nonce": nonce})
            return
        if not valid:
            await conn.send({"type": "ack", "nonce": nonce, "ok": False, "error": "invalid session"})
            return
        if op == "watch":
            try:
                last = max(0, int(data.get("after_id") or 0))
            except (TypeError, ValueError):
                last = 0
            if (profile, sid) not in conn.watching and len(conn.watching) >= MAX_WATCHES_PER_CONN:
                raise GatewayError(-3, "too many conversations open in this tab")
            store: HermesStore = conn.app["store"]
            if not await asyncio.to_thread(store.session, profile, sid):
                raise GatewayError(-3, "unknown session")
            conn.watching[(profile, sid)] = last
            w = await bridge.watch(conn.send, profile, sid)
            await conn.send({"type": "watch", **w.snapshot()})
        elif op == "unwatch":
            conn.watching.pop((profile, sid), None)
            await bridge.unwatch(conn.send, profile, sid)
        elif op == "send":
            text = data.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
                raise GatewayError(-3, "message is empty or too long")
            atts = [a for a in (data.get("attachments") or []) if isinstance(a, str)][:8]
            conn.app["voice_last"].pop((profile, sid), None)
            receipt = await bridge.submit(profile, sid, text, atts)
            log.info("prompt submitted profile=%s session=%s chars=%d", profile, sid, len(text))
            await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op,
                             "receipt": {k: receipt.get(k) for k in ("admission_id", "status", "outcome", "sequence", "submission_id")}
                             if isinstance(receipt, dict) else None})
        elif op == "live_send":
            # Live talk mode: a transcribed utterance. Goes into the running work, or starts a turn; never answers a prompt.
            text = live.spoken_text(data.get("text"))
            if not text:
                raise GatewayError(-3, "nothing was said")
            out = await bridge.live_send(profile, sid, text, interrupted=data.get("interrupted") is True)
            rc = out.pop("receipt", None)
            log.info("live send profile=%s session=%s mode=%s chars=%d", profile, sid, out.get("mode"), len(text))
            await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op, "steer": out, "text": text,
                             "receipt": {k: rc.get(k) for k in ("admission_id", "status", "outcome", "sequence", "submission_id")}
                             if isinstance(rc, dict) else None})
        elif op in ("steer", "steer_queued"):
            # 'Send now': force the message into the running turn instead of the queue.
            if op == "steer":
                text = data.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 100_000:
                    raise GatewayError(-3, "message is empty or too long")
                atts = [a for a in (data.get("attachments") or []) if isinstance(a, str)][:8]
                conn.app["voice_last"].pop((profile, sid), None)
                out = await bridge.steer(profile, sid, text, atts)
            else:
                out = await bridge.steer_queued(profile, sid, str(data.get("admission_id") or ""))
            rc = out.pop("receipt", None)
            log.info("send now op=%s profile=%s session=%s mode=%s", op, profile, sid, out.get("mode"))
            await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op, "steer": out,
                             "receipt": {k: rc.get(k) for k in ("admission_id", "status", "outcome", "sequence", "submission_id")}
                             if isinstance(rc, dict) else None})
        elif op == "interrupt":
            await bridge.interrupt(profile, sid)
            await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op})
        elif op == "cancel":
            await bridge.cancel_queued(profile, sid, str(data.get("admission_id") or ""))
            await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op})
        elif op == "respond":
            await bridge.respond(profile, sid, str(data.get("kind")), str(data.get("prompt_id")), str(data.get("answer")))
            await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op})
    except GatewayError as exc:
        try:
            await conn.send({"type": "ack", "nonce": nonce, "ok": False, "op": op, "error": exc.message,
                             "gateway": exc.to_dict()})
        except ConnectionError:
            pass
    except ConnectionError:
        pass


async def _db_poller(app):
    """Live mirror: push new state.db rows (chat-app messages, replies, tool rows) to watching browsers,
    route changes for the agents' main conversations, and Claude running-process changes."""
    store: HermesStore = app["store"]
    last_running = None
    last_routes: dict[str, str | None] = {}
    tick = 0
    while True:
        await asyncio.sleep(1.5)
        tick += 1
        try:
            for conn in list(app["browsers"]):
                if not auth.valid(conn.token):  # signed out, expired, or the password was changed
                    await conn.ws.close(code=4401)
                    continue
                for (profile, sid), last in list(conn.watching.items()):
                    rows = await asyncio.to_thread(store.messages, profile, sid, after_id=last, limit=200) if last else []
                    if not last:
                        latest = await asyncio.to_thread(store.messages, profile, sid, limit=1)
                        conn.watching[(profile, sid)] = latest[-1]["id"] if latest else 0
                        continue
                    if rows:
                        conn.watching[(profile, sid)] = rows[-1]["id"]
                        await asyncio.to_thread(annotate_voice, profile, sid, rows)
                        try:
                            await conn.send({"type": "rows", "profile": profile, "session_id": sid, "rows": rows})
                        except ConnectionError:
                            pass
            if tick % 2 == 0:
                routes = {}
                for p in config.AGENT_PROFILES:
                    r = await asyncio.to_thread(store.routed_chat, p)
                    routes[p] = r["session_id"] if r else None
                if last_routes and routes != last_routes:
                    await _broadcast(app, {"type": "routes", "routes": routes})
                last_routes = routes
                running = routes_claude_live.annotate_running(app, await asyncio.to_thread(cs.running_processes))
                sig = [(p["pid"], p["session_id"], p["status"], p["managed"]) for p in running]
                if sig != last_running:
                    last_running = sig
                    await _broadcast(app, {"type": "claude_running", "running": running, "now": time.time()})
            if tick % 4 == 0:
                act = await asyncio.to_thread(_activity_signature, store)
                mem = app["mem"]
                if act != mem.get("activity_sig"):
                    if mem.get("activity_sig") is not None:
                        await _broadcast(app, {"type": "sessions_changed"})
                    mem["activity_sig"] = act
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("poller iteration failed")


def _activity_signature(store: HermesStore):
    sig = []
    for p in config.PROFILES:
        rows = store.list_sessions(p, limit=5)
        sig.append(tuple((r["id"], r.get("message_count"), r.get("last_at"), r.get("ended_at")) for r in rows))
    return tuple(sig)


async def _broadcast(app, msg, own=False):
    """own: only for the owner's own clients, not for a server that added this one."""
    hub = app["servers"]
    for conn in list(app["browsers"]):
        if own and conn.server:
            continue
        try:
            whole = not own and not conn.server and hub.remotes and msg.get("type") == "owner_input"
            await conn.send(hub.owner(msg) if whole else msg)
        except ConnectionError:
            pass


# ------------------------------------------------------------------------------------------- agent line

async def api_agentline(request):
    """Agent-to-agent conversations grouped by pair of agents (read-only, redacted)."""
    pairs = await asyncio.to_thread(agentline.pairs)
    return web.json_response({"pairs": pairs, "now": time.time()})


async def api_agentline_pair(request):
    key = request.match_info.get("pair", "")
    if not agentline.PAIR_RE.match(key):
        return jerr("invalid pair")
    data = await asyncio.to_thread(agentline.transcript, key)
    if not data:
        return jerr("no conversation between these agents", 404)
    data["now"] = time.time()
    return web.json_response(data)


# ------------------------------------------------------------------------------------------- static

async def manifest(request):
    """The installable web app is named after the assistant."""
    data = json.loads((config.WEB_DIR / "assets" / "manifest.webmanifest").read_text("utf-8"))
    data["name"] = data["short_name"] = settings.load()["name"]
    return web.json_response(data, content_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


async def icon(request):
    """The app icon: the owner's own file in data/icons/ when there is one."""
    own = config.DATA_DIR / "icons" / request.match_info["name"]
    return web.FileResponse(own if own.is_file() else config.WEB_DIR / "assets" / request.match_info["name"])


async def index(request):
    resp = web.FileResponse(config.WEB_DIR / "index.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


async def service_worker(request):
    """At the top level, so it may show notifications for the whole app."""
    return web.FileResponse(config.WEB_DIR / "sw.js", headers={"Cache-Control": "no-cache", "Content-Type": "text/javascript"})


async def healthz(request):
    return web.json_response({"ok": True, "app": config.APP_ID, "version": config.VERSION, "api": config.API_VERSION})


@web.middleware
async def static_cache(request, handler):
    resp = await handler(request)
    if request.path.startswith("/assets/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


async def on_startup(app):
    config.look_for_tailscale()
    app["bridge"].start()
    app["poller"] = asyncio.create_task(_db_poller(app))
    if config.ALLOW_WRITES:
        app["new_voices"] = asyncio.create_task(hermes_voice.adopt_new_agents(app["bridge"]))


async def close_sockets(app):
    """Apps and browsers connect again by themselves. Without this, stopping waits for them for up to a minute."""
    await asyncio.gather(*(c.ws.close(code=1001) for c in list(app["browsers"])), return_exceptions=True)


async def on_cleanup(app):
    app["poller"].cancel()
    if "new_voices" in app:
        app["new_voices"].cancel()
    await app["bridge"].stop()


def make_app(port: int | None = None) -> web.Application:
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("application/manifest+json", ".webmanifest")
    app = web.Application(middlewares=[guard, auth.gate, static_cache, servers.middleware], client_max_size=32 * 1024 * 1024)
    app["port"] = port or config.PORT
    app["store"] = HermesStore()
    app["bridge"] = GatewayBridge()
    app["browsers"] = set()
    app["mem"] = {}
    r = app.router
    r.add_get("/", index)
    r.add_get("/healthz", healthz)
    r.add_get("/sw.js", service_worker)
    r.add_get("/ws", browser_ws)
    r.add_get("/api/bootstrap", api_bootstrap)
    r.add_get("/api/status", api_status)
    r.add_get("/api/prefs", api_prefs)
    r.add_post("/api/prefs", api_prefs_set)
    r.add_post("/api/chat/read", api_chat_read)
    r.add_get("/api/hermes/sessions", api_hermes_sessions)
    r.add_get("/api/hermes/session", api_hermes_session)
    r.add_get("/api/hermes/messages", api_hermes_messages)
    r.add_get("/api/media/row", api_media_row)
    r.add_post("/api/chat/attach", api_chat_attach)
    r.add_post("/api/chat/document", api_chat_document)
    r.add_post("/api/chat/new", api_chat_new)
    r.add_get("/api/bridge/selftest", api_bridge_selftest)
    r.add_get("/api/claude/sessions", api_claude_sessions)
    r.add_get("/api/claude/running", api_claude_running)
    r.add_get("/api/claude/transcript", api_claude_transcript)
    r.add_post("/api/claude/move", api_claude_move)
    r.add_get("/api/manage/profiles", api_manage_profiles)
    r.add_get("/api/manage/skills", api_skills)
    r.add_get("/api/manage/skill", api_skill)
    r.add_post("/api/manage/skill/{action:preview|save}", api_skill_write)
    r.add_post("/api/manage/skill/create", api_skill_create)
    r.add_post("/api/manage/skill/delete", api_skill_delete)
    r.add_get("/api/manage/memory", api_memory)
    r.add_post("/api/manage/memory/{action:preview|save}", api_memory_write)
    r.add_get("/api/manage/cron", api_cron)
    r.add_get("/api/manage/config", api_config)
    r.add_get("/api/manage/logs", api_logs)
    r.add_get("/api/manage/system", api_system)
    r.add_get("/api/agentline", api_agentline)
    r.add_get("/api/agentline/{pair}", api_agentline_pair)
    r.add_get("/assets/manifest.webmanifest", manifest)
    r.add_get(r"/assets/{name:icon(-192\.png|-512\.png|\.svg)}", icon)
    r.add_static("/assets/", config.WEB_DIR / "assets", show_index=False, follow_symlinks=False)
    routes_extra.register(app)
    routes_claude_live.register(app)
    app["broadcast"] = _broadcast
    auth.register(app)
    owner_input.register(app, _broadcast)
    routes_settings.register(app)
    live.register(app)
    followup.register(app)
    news.register(app)
    approvals.register(app)
    channel.register(app)
    app_platform.register(app)
    pictures.register(app)
    tidy.register(app)
    move_run.register(app)
    servers.register(app)
    updates.register(app)
    app.on_shutdown.append(close_sockets)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main():
    logging.basicConfig(level=os.environ.get("HAM_LOG", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    redact.install_log_filter()
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    app = make_app(config.PORT)
    log.info("Hermes Agent Manager listening on http://%s:%s", config.HOST, config.PORT)
    if config.HOST not in ("127.0.0.1", "::1", "localhost"):
        log.warning("listening beyond this machine without encryption: put it behind HTTPS (docs/INSTALL.md)")
    if not auth.password_set():
        auth.setup_code()
        log.info("no password yet: run `./ham setup-link` and open the link it prints")
    updates.restartable = True
    web.run_app(app, host=config.HOST, port=config.PORT, access_log=None, print=None, shutdown_timeout=10)
    updates.hand_over()


if __name__ == "__main__":
    main()
