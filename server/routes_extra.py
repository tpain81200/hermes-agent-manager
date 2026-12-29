"""Follow-up features: sub-agents, Cron, Capabilities (skills hub, toolsets, MCP, plugins), web voice notes.

Every change goes through Hermes' own supported interfaces (the gateway's dashboard REST API or its canonical
JSON-RPC), with the dashboard token held server-side. Nothing here writes Hermes' state.db or job store.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from collections import deque
from urllib.parse import quote, urlsplit

from aiohttp import web

from . import claude_sessions as cs
from . import config, cron, voice
from .gateway_bridge import GatewayBridge, GatewayError
from .hermes_store import HermesStore, subagents_of

log = logging.getLogger("ham.extra")

SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
IDENT_RE = re.compile(r"^[A-Za-z0-9_.:@+/-]{1,300}$")
ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,160}$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")
SUBAGENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
PLATFORM_RE = re.compile(r"^[a-z0-9_-]{1,40}$")
HUB_SOURCES = {"all", "official", "skills-sh", "well-known", "github", "clawhub", "lobehub", "browse-sh", "nvidia",
               "openai", "anthropic", "huggingface", "voltagent", "gstack", "minimax"}


def jerr(message, status=400, **extra):
    return web.json_response({"error": message, **extra}, status=status)


def _profile(value, allow_all=False):
    if allow_all and value in ("all", "", None):
        return "all"
    if value not in config.PROFILES or not config.profile_home(value).is_dir():
        raise web.HTTPBadRequest(text=json.dumps({"error": "unknown profile"}), content_type="application/json")
    return value


async def _body(request, limit=2 * 1024 * 1024):
    if request.content_length and request.content_length > limit:
        raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=request.content_length)
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise web.HTTPBadRequest(text=json.dumps({"error": "invalid JSON"}), content_type="application/json")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text=json.dumps({"error": "JSON object expected"}), content_type="application/json")
    return data


def _confirmed(body):
    if body.get("confirm") is not True:
        raise web.HTTPBadRequest(text=json.dumps({"error": "confirmation required"}), content_type="application/json")
    if not config.ALLOW_WRITES:
        raise web.HTTPForbidden(text=json.dumps({"error": "writes are disabled on this deployment"}),
                                content_type="application/json")


def _gw(fn):
    async def wrapper(request):
        try:
            return await fn(request)
        except GatewayError as exc:
            status = exc.code if isinstance(exc.code, int) and 400 <= exc.code < 600 else 502
            return jerr(exc.message, status, gateway=exc.to_dict())
    return wrapper


def _bridge(request) -> GatewayBridge:
    return request.app["bridge"]


# ============================================================================================ sub-agents

@_gw
async def hermes_subagents(request):
    profile = _profile(request.query.get("profile"))
    parent = request.query.get("id", "")
    rows = await asyncio.to_thread(subagents_of, profile, parent)
    live = []
    bridge = _bridge(request)
    w = bridge._find_watch(profile, parent)
    if w is not None and w.subscription_id:
        try:
            live = (await bridge.subagent_list(profile, parent))["subagents"]
        except GatewayError:
            live = []
    by_id = {r.get("subagent_id"): r for r in rows if r.get("subagent_id")}
    for lv in live:
        r = by_id.get(lv.get("subagent_id"))
        if r is None:
            r = {"session_id": lv.get("child_session_id"), "subagent_id": lv.get("subagent_id"),
                 "goal": str(lv.get("goal") or "")[:4000], "context": "", "summary": "", "error": "",
                 "title": "Sub-agent", "background": False, "started_at": lv.get("started_at")}
            rows.append(r)
        r.update({"status": "running", "live": True, "tool_count": lv.get("tool_count"),
                  "last_tool": lv.get("last_tool"), "depth": lv.get("depth"), "model": lv.get("model") or r.get("model")})
    return web.json_response({"subagents": rows, "attached": bool(w and w.subscription_id)})


@_gw
async def hermes_subagent_interrupt(request):
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    parent = str(body.get("session_id") or "")
    said = str(body.get("subagent_id") or "")
    if not SUBAGENT_ID_RE.match(said):
        return jerr("invalid sub-agent id")
    bridge = _bridge(request)
    temp = None
    w = bridge._find_watch(profile, parent)
    if w is None or not w.subscription_id:
        # The parent must be attached on our gateway socket; attach it just for this call.
        async def temp(_msg):
            return None
        await bridge.watch(temp, profile, parent)
    try:
        res = await bridge.subagent_interrupt(profile, parent, said)
    finally:
        if temp is not None:
            await bridge.unwatch(temp, profile, parent)
    log.info("sub-agent interrupt profile=%s parent=%s subagent=%s found=%s", profile, parent, said,
             res.get("found") if isinstance(res, dict) else None)
    return web.json_response({"ok": True, "found": bool(isinstance(res, dict) and res.get("found"))})


async def claude_subagents(request):
    sid = request.query.get("id", "")
    rows = await asyncio.to_thread(cs.list_subagents, sid)
    return web.json_response({"subagents": rows})


async def claude_subagent(request):
    data = await asyncio.to_thread(cs.subagent_transcript, request.query.get("id", ""), request.query.get("agent", ""))
    if data is None:
        return jerr("sub-agent not found", 404)
    return web.json_response(data)


# ============================================================================================ cron

@_gw
async def cron_jobs(request):
    bridge = _bridge(request)
    profiles = [p for p in config.PROFILES if config.profile_home(p).is_dir()]

    async def of(p):
        res = await bridge.rest("GET", "/api/cron/jobs", profile=p, timeout=20)
        rows = res.get("data") if isinstance(res.get("data"), list) else res.get("jobs") or []
        return [{**j, "profile": p} for j in rows if isinstance(j, dict)]

    got = await asyncio.gather(*(of(p) for p in profiles), return_exceptions=True)
    raw, missing = [], []
    for p, rows in zip(profiles, got):
        if isinstance(rows, list):
            raw += rows
        elif isinstance(rows, GatewayError):
            missing.append(p)
        else:
            raise rows
    source = "gateway"
    if missing:  # an agent the gateway does not serve right now: read its job file instead
        raw += [j for j in await asyncio.to_thread(cron.jobs_from_files) if j.get("profile") in missing]
        source = "files" if len(missing) == len(profiles) else "gateway and files"
    jobs = await asyncio.to_thread(lambda: [cron.enrich(j) for j in raw if isinstance(j, dict)])
    return web.json_response({"jobs": jobs, "source": source, "now": time.time()})


async def cron_runs(request):
    profile = _profile(request.query.get("profile"))
    job = request.query.get("job", "")
    if not cron.JOB_ID_RE.match(job):
        return jerr("invalid job id")
    outputs = await asyncio.to_thread(cron.list_outputs, profile, job)
    execs = await asyncio.to_thread(cron.executions, profile, job, 40)
    store: HermesStore = request.app["store"]

    def merged():
        jobs = cron.jobs_from_files()
        j = next((x for x in jobs if x.get("profile") == profile and str(x.get("id")) == job), {"id": job, "profile": profile})
        sessions = [r for r in store.list_sessions(profile, limit=2000, include_hidden=True) if r.get("source") == "cron"]
        return cron.merge_runs(j, execs, outputs, sessions, jobs=jobs)
    runs = await asyncio.to_thread(merged)
    return web.json_response({"outputs": outputs, "executions": execs, "runs": runs})


async def cron_output(request):
    profile = _profile(request.query.get("profile"))
    text = await asyncio.to_thread(cron.read_output, profile, request.query.get("job", ""), request.query.get("file", ""))
    if text is None:
        return jerr("output not found", 404)
    return web.json_response({"text": text})


async def cron_system(request):
    return web.json_response(await asyncio.to_thread(cron.system_jobs))


@_gw
async def cron_action(request):
    """pause | resume | trigger | delete | update — via the gateway's dashboard cron REST routes."""
    body = await _body(request)
    _confirmed(body)
    action = request.match_info["action"]
    profile = _profile(body.get("profile"))
    job = str(body.get("job") or "")
    if not cron.JOB_ID_RE.match(job):
        return jerr("invalid job id")
    bridge = _bridge(request)
    path = f"/api/cron/jobs/{quote(job, safe='')}"
    if action in ("pause", "resume", "trigger"):
        res = await bridge.rest("POST", f"{path}/{action}", profile=profile, timeout=60)
    elif action == "delete":
        res = await bridge.rest("DELETE", path, profile=profile, timeout=30)
    elif action == "update":
        updates = body.get("updates")
        if not isinstance(updates, dict) or not updates or set(updates) - cron.EDITABLE:
            return jerr(f"only these fields can be edited here: {', '.join(sorted(cron.EDITABLE))}")
        for k, v in updates.items():
            if k == "skills":
                if not isinstance(v, list) or not all(isinstance(s, str) and SKILL_NAME_RE.match(s) for s in v):
                    return jerr("skills must be a list of skill names")
            elif not isinstance(v, str) or len(v) > 20000:
                return jerr(f"invalid value for {k}")
        res = await bridge.rest("PUT", path, profile=profile, body={"updates": updates}, timeout=30)
    else:
        return jerr("unknown action", 404)
    log.info("cron %s profile=%s job=%s", action, profile, job)
    return web.json_response({"ok": True, "result": res})


# ============================================================================================ capabilities

@_gw
async def caps_overview(request):
    profile = _profile(request.query.get("profile"))
    bridge = _bridge(request)

    async def safe(coro, default):
        try:
            return await coro
        except GatewayError as exc:
            return {"_error": exc.message, **(default if isinstance(default, dict) else {"items": default})}

    skills, toolsets, mcp, messaging, plugins = await asyncio.gather(
        safe(bridge.rest("GET", "/api/skills", profile=profile), {"data": []}),
        safe(bridge.rest("GET", "/api/tools/toolsets", profile=profile), {"data": []}),
        safe(bridge.rest("GET", "/api/mcp/servers", profile=profile), {"servers": []}),
        safe(bridge.rest("GET", "/api/messaging/platforms", profile=profile), {"platforms": []}),
        safe(bridge.call("plugins.manage", {"action": "list", "profile": profile}, timeout=20), {"plugins": []}),
    )
    from .manage import load_config
    cfg = load_config(profile)
    pt = cfg.get("platform_toolsets") if isinstance(cfg.get("platform_toolsets"), dict) else {}
    known = cfg.get("known_builtin_toolsets") if isinstance(cfg.get("known_builtin_toolsets"), dict) else {}
    plat_toolsets = {p: {"enabled": [t for t in v if isinstance(t, str)],
                         "known": [t for t in (known.get(p) or []) if isinstance(t, str)]}
                     for p, v in pt.items() if isinstance(v, list)}
    platforms = []
    for p in (messaging.get("platforms") or []):
        if isinstance(p, dict):
            platforms.append({k: p.get(k) for k in ("id", "name", "enabled", "configured", "gateway_running", "state",
                                                    "error_message", "home_channel")})
    servers = []
    for s in (mcp.get("servers") or []):
        if isinstance(s, dict):
            servers.append({k: s.get(k) for k in ("name", "transport", "enabled", "tools", "source", "plugin", "auth")}
                           | {"target": s.get("url") or s.get("command")})
    pl = []
    for p in (plugins.get("plugins") or []) if isinstance(plugins, dict) else []:
        if isinstance(p, dict):
            pl.append({k: p.get(k) for k in ("key", "name", "version", "source", "status")}
                      | {"enabled": p.get("status") == "enabled", "description": str(p.get("description") or "")[:400],
                         "tools": [str(t) for t in (p.get("tools") or [])][:40] if isinstance(p.get("tools"), list) else []})
    sk = skills.get("data") if isinstance(skills.get("data"), list) else skills.get("skills") or []
    ts = toolsets.get("data") if isinstance(toolsets.get("data"), list) else toolsets.get("toolsets") or []
    return web.json_response({
        "profile": profile,
        "skills": [{k: s.get(k) for k in ("name", "description", "category", "enabled", "locked", "provenance")}
                   for s in sk if isinstance(s, dict)],
        "toolsets": [{k: t.get(k) for k in ("name", "label", "description", "platform", "enabled", "available",
                                            "configured")} | {"tools": [x if isinstance(x, str) else x.get("name")
                                                                        for x in (t.get("tools") or [])][:60]}
                     for t in ts if isinstance(t, dict)],
        "platform_toolsets": plat_toolsets, "mcp": servers, "plugins": pl, "messaging": platforms,
        "errors": {k: v.get("_error") for k, v in (("skills", skills), ("toolsets", toolsets), ("mcp", mcp),
                                                    ("messaging", messaging), ("plugins", plugins))
                   if isinstance(v, dict) and v.get("_error")},
    })


@_gw
async def caps_skill_toggle(request):
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    name = str(body.get("name") or "")
    if not SKILL_NAME_RE.match(name):
        return jerr("invalid skill name")
    res = await _bridge(request).rest("PUT", "/api/skills/toggle", profile=profile,
                                      body={"name": name, "enabled": bool(body.get("enabled")), "profile": profile})
    log.info("skill toggle profile=%s name=%s enabled=%s", profile, name, bool(body.get("enabled")))
    return web.json_response(res)


@_gw
async def caps_skill_create(request):
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    name = str(body.get("name") or "")
    category = body.get("category") or None
    content = body.get("content")
    if not SKILL_NAME_RE.match(name) or (category and not CATEGORY_RE.match(str(category))):
        return jerr("invalid name or category")
    if not isinstance(content, str) or not content.strip() or len(content) > 256 * 1024:
        return jerr("content required (max 256 KB)")
    payload = {"name": name, "content": content, "profile": profile}
    if category:
        payload["category"] = category
    res = await _bridge(request).rest("POST", "/api/skills", profile=profile, body=payload)
    log.info("skill created via Hermes API profile=%s name=%s", profile, name)
    return web.json_response(res)


@_gw
async def caps_toolset_platform(request):
    """Set the enabled toolset list for one platform (PUT /api/config, Hermes' own config route)."""
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    platform = str(body.get("platform") or "")
    names = body.get("toolsets")
    if not PLATFORM_RE.match(platform) or not isinstance(names, list) or not all(
            isinstance(n, str) and NAME_RE.match(n) for n in names) or len(names) > 80:
        return jerr("invalid platform or toolsets")
    res = await _bridge(request).rest("PUT", "/api/config", profile=profile,
                                      body={"config": {"platform_toolsets": {platform: names}}, "profile": profile})
    log.info("platform toolsets set profile=%s platform=%s n=%d", profile, platform, len(names))
    return web.json_response({"ok": True, "result": res})


@_gw
async def caps_mcp_toggle(request):
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    name = str(body.get("name") or "")
    if not NAME_RE.match(name):
        return jerr("invalid server name")
    res = await _bridge(request).rest("PUT", f"/api/mcp/servers/{quote(name, safe='')}/enabled", profile=profile,
                                      body={"enabled": bool(body.get("enabled"))})
    return web.json_response(res)


@_gw
async def caps_mcp_tools(request):
    """Connects to the MCP server to list its tools (Hermes' own test route; read-only)."""
    body = await _body(request)
    profile = _profile(body.get("profile"))
    name = str(body.get("name") or "")
    if not NAME_RE.match(name):
        return jerr("invalid server name")
    res = await _bridge(request).rest("POST", f"/api/mcp/servers/{quote(name, safe='')}/test", profile=profile,
                                      timeout=90)
    tools = [{"name": t.get("name"), "description": str(t.get("description") or "")[:400]}
             for t in (res.get("tools") or []) if isinstance(t, dict)]
    return web.json_response({"ok": bool(res.get("ok")), "error": res.get("error"), "tools": tools})


@_gw
async def caps_plugin_toggle(request):
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    key = str(body.get("key") or "")
    if not NAME_RE.match(key):
        return jerr("invalid plugin key")
    res = await _bridge(request).call("plugins.manage", {"action": "toggle", "key": key,
                                                         "enable": bool(body.get("enabled")), "profile": profile})
    return web.json_response({"ok": True, "result": res})


# ---- skills hub (all outbound registry traffic happens inside Hermes, never from the browser)

def normalize_identifier(raw: str) -> str | None:
    """Accept a hub identifier, a GitHub URL (converted to Hermes' owner/repo/path form) or a direct SKILL.md URL."""
    raw = (raw or "").strip()
    if raw.startswith(("https://", "http://")):
        parts = urlsplit(raw)
        if parts.scheme != "https" or parts.username or parts.password or not parts.hostname:
            return None
        if parts.hostname == "github.com":
            seg = [s for s in parts.path.split("/") if s]
            # github.com/<owner>/<repo>/(tree|blob)/<branch>/<path...>[/SKILL.md]
            if len(seg) >= 2:
                owner, repo = seg[0], seg[1].removesuffix(".git")
                rest = seg[4:] if len(seg) >= 4 and seg[2] in ("tree", "blob") else seg[2:]
                if rest and rest[-1] == "SKILL.md":
                    rest = rest[:-1]
                ident = "/".join([owner, repo, *rest])
                return ident if IDENT_RE.match(ident) and len(seg) >= 2 else None
            return None
        return raw if raw.endswith(".md") and len(raw) <= 500 and not parts.query and not parts.fragment else None
    return raw if IDENT_RE.match(raw) and ".." not in raw else None


@_gw
async def hub_search(request):
    profile = _profile(request.query.get("profile"))
    q = request.query.get("q", "").strip()
    source = request.query.get("source", "all")
    if not q or len(q) > 120 or source not in HUB_SOURCES:
        return jerr("query required (max 120 chars) and a known source")
    res = await _bridge(request).rest("GET", f"/api/skills/hub/search?q={quote(q)}&source={source}&limit=30",
                                      profile=profile, timeout=60)
    return web.json_response(_clean_hub(res, "results"))


@_gw
async def hub_official(request):
    profile = _profile(request.query.get("profile"))
    res = await _bridge(request).rest("GET", "/api/skills/hub/official", profile=profile, timeout=60)
    return web.json_response(_clean_hub(res, "skills"))


@_gw
async def hub_sources(request):
    profile = _profile(request.query.get("profile"))
    res = await _bridge(request).rest("GET", "/api/skills/hub/sources", profile=profile, timeout=60)
    out = {"sources": [{k: s.get(k) for k in ("id", "label", "searchable", "available", "rate_limited")}
                       for s in (res.get("sources") or []) if isinstance(s, dict)],
           "featured": _clean_hub({"featured": res.get("featured") or []}, "featured")["featured"],
           "installed": res.get("installed") if isinstance(res.get("installed"), dict) else {}}
    return web.json_response(out)


def _clean_hub(res: dict, key: str) -> dict:
    rows = []
    for r in (res.get(key) or []) if isinstance(res, dict) else []:
        if isinstance(r, dict):
            rows.append({"name": str(r.get("name") or "")[:120], "description": str(r.get("description") or "")[:600],
                         "source": str(r.get("source") or "")[:60], "identifier": str(r.get("identifier") or "")[:300],
                         "trust_level": str(r.get("trust_level") or "")[:30], "repo": str(r.get("repo") or "")[:200],
                         "category": str(r.get("category") or "")[:60], "installed": bool(r.get("installed")),
                         "tags": [str(t)[:40] for t in (r.get("tags") or [])][:8]})
    out = {key: rows}
    if isinstance(res, dict):
        for extra in ("timed_out", "source_counts", "installed"):
            if extra in res and key != "installed":
                out[extra] = res[extra]
    return out


@_gw
async def hub_preview(request):
    profile = _profile(request.query.get("profile"))
    ident = normalize_identifier(request.query.get("identifier", ""))
    if not ident:
        return jerr("not a skill identifier, GitHub skill URL or https …/SKILL.md URL")
    bridge = _bridge(request)
    preview, scan = await asyncio.gather(
        bridge.rest("GET", f"/api/skills/hub/preview?identifier={quote(ident, safe='')}", profile=profile, timeout=90),
        bridge.rest("GET", f"/api/skills/hub/scan?identifier={quote(ident, safe='')}", profile=profile, timeout=120),
        return_exceptions=True)
    if isinstance(preview, Exception):
        raise preview if isinstance(preview, GatewayError) else GatewayError(-1, "preview failed")
    out = {k: preview.get(k) for k in ("name", "description", "source", "identifier", "trust_level", "repo", "tags")}
    out["identifier"] = out.get("identifier") or ident
    out["skill_md"] = str(preview.get("skill_md") or "")[:200_000]
    out["files"] = [str(f)[:200] for f in (preview.get("files") or [])][:200]
    if isinstance(scan, Exception):
        out["scan"] = {"error": scan.message if isinstance(scan, GatewayError) else "scan failed"}
    else:
        out["scan"] = {k: scan.get(k) for k in ("verdict", "summary", "policy", "policy_reason", "severity_counts",
                                                "trust_level", "tier1")}
        out["scan"]["findings"] = [{k: str(f.get(k) or "")[:300] for k in ("severity", "category", "file", "line",
                                                                          "description")}
                                   for f in (scan.get("findings") or []) if isinstance(f, dict)][:100]
    return web.json_response(out)


@_gw
async def hub_install(request):
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    ident = normalize_identifier(str(body.get("identifier") or ""))
    if not ident:
        return jerr("invalid identifier")
    if body.get("reviewed") is not True:
        return jerr("review the skill and its security scan before installing")
    res = await _bridge(request).rest("POST", "/api/skills/hub/install", profile=profile,
                                      body={"identifier": ident, "profile": profile}, timeout=60)
    log.info("skill hub install started profile=%s identifier=%s action=%s", profile, ident, res.get("name"))
    return web.json_response({"ok": bool(res.get("ok", True)), "action": res.get("name"), "identifier": ident})


@_gw
async def hub_action_status(request):
    name = request.query.get("name", "")
    if not ACTION_RE.match(name) or not name.startswith("skills-"):
        return jerr("invalid action")
    res = await _bridge(request).rest("GET", f"/api/actions/{quote(name, safe='')}/status?lines=200",
                                      profile=_profile(request.query.get("profile") or "default"), timeout=20)
    from .redact import redact_text
    lines = [redact_text(str(l))[:500] for l in (res.get("lines") or [])][-200:]
    blocked = next((l for l in lines if "Not installed" in l or "BLOCKED" in l), None)
    return web.json_response({"running": bool(res.get("running")), "exit_code": res.get("exit_code"),
                              "lines": lines, "blocked": blocked})


# ============================================================================================ voice

@_gw
async def chat_voice(request):
    """Browser recording -> Hermes STT -> prompt.submit(voice_turn) into the same session."""
    body = await _body(request, limit=30 * 1024 * 1024)
    profile = _profile(body.get("profile"))
    sid = str(body.get("session_id") or "")
    mime = voice.norm_mime(str(body.get("mime") or "audio/webm"))
    if mime not in voice.EXT:
        return jerr("unsupported audio format")
    try:
        audio = base64.b64decode(str(body.get("data_b64") or ""), validate=True)
    except ValueError:
        return jerr("invalid base64")
    if not audio or len(audio) > voice.MAX_BYTES:
        return jerr("recording is empty or too large (20 MB max)", 413)
    bridge = _bridge(request)
    bridge._attached(profile, sid)  # must be attached to the live conversation before spending STT time
    stt = await bridge.rest("POST", "/api/audio/transcribe", profile=profile, timeout=180,
                            body={"data_url": f"data:{mime};base64,{base64.b64encode(audio).decode()}", "mime_type": mime})
    transcript = str(stt.get("transcript") or "").strip()
    if not transcript:
        return web.json_response({"ok": False, "empty": True, "error": "No speech detected in the recording"})
    text = voice.voice_text(transcript)
    sub_id = f"ham-voice-{uuid.uuid4()}"
    receipt = await bridge.submit(profile, sid, text, voice_turn=True, submission_id=sub_id)
    adm = receipt.get("admission_id") if isinstance(receipt, dict) else None
    duration = body.get("duration") if isinstance(body.get("duration"), (int, float)) else None
    entry = await asyncio.to_thread(voice.save, "in", profile, sid, audio, mime, text=text, transcript=transcript,
                                    admission_id=adm, duration=duration)
    if adm:
        request.app["voice_turns"][adm] = {"profile": profile, "session_id": sid, "at": time.time()}
        request.app["voice_last"][(profile, sid)] = time.time()
    log.info("voice note submitted profile=%s session=%s bytes=%d", profile, sid, len(audio))
    return web.json_response({"ok": True, "transcript": transcript, "voice": _voice_public(entry),
                              "receipt": {k: receipt.get(k) for k in ("admission_id", "status", "submission_id")}
                              if isinstance(receipt, dict) else None})


def _voice_public(e: dict) -> dict:
    return {k: e.get(k) for k in ("id", "kind", "mime", "transcript", "duration", "at", "text_key")}


async def voice_list(request):
    profile = _profile(request.query.get("profile"))
    sid = request.query.get("session_id", "")
    rows = await asyncio.to_thread(voice.entries, profile, sid)
    return web.json_response({"voice": [_voice_public(e) for e in rows]})


async def voice_file(request):
    got = voice.file_for(request.match_info["vid"])
    if not got:
        return jerr("not found", 404)
    path, mime = got
    return web.FileResponse(path, headers={"Content-Type": mime, "Content-Disposition": "inline",
                                           "Cache-Control": "private, max-age=86400"})


VOICE_AFTER_S = 1800


def make_voice_reply_hook(app):
    """When a web voice turn completes, synthesize the reply with Hermes' own voice."""
    async def on_complete(profile, session_id, admission_id, payload):
        if not admission_id or (profile, session_id, admission_id) in app["voice_seen"]:
            return
        app["voice_seen"].append((profile, session_id, admission_id))
        turn = app["voice_turns"].pop(admission_id, None)
        if turn is None and time.time() - app["voice_last"].get((profile, session_id), 0) < VOICE_AFTER_S:
            turn = {}  # what a helper brings back after a voice note is spoken too, until the owner types something
        for k, v in list(app["voice_turns"].items()):
            if time.time() - v["at"] > 3600:
                app["voice_turns"].pop(k, None)
        if turn is None or payload.get("status") not in (None, "complete"):
            return
        text = payload.get("text") if isinstance(payload.get("text"), str) else ""
        store: HermesStore = app["store"]
        row_id = None
        await asyncio.sleep(1.0)
        rows = await asyncio.to_thread(store.messages, profile, session_id, limit=20)
        for r in reversed(rows):
            if r.get("kind") == "assistant" and (r.get("text") or "").strip():
                if not text or voice.text_key(r["text"]) == voice.text_key(text):
                    text, row_id = r["text"], r["id"]
                    break
        if not text.strip():
            return
        bridge: GatewayBridge = app["bridge"]
        try:
            res = await bridge.rest("POST", "/api/audio/speak", profile=profile, body={"text": text[:4000]}, timeout=240)
            audio, mime = voice.decode_data_url(res.get("data_url"))
            entry = await asyncio.to_thread(voice.save, "out", profile, session_id, audio, mime, text=text,
                                            transcript=text[:8000])
        except (GatewayError, ValueError) as exc:
            log.warning("voice reply synthesis failed: %s", getattr(exc, "message", exc))
            return
        msg = {"type": "voice", "profile": profile, "session_id": session_id, "row_id": row_id,
               "voice": _voice_public(entry)}
        for conn in list(app["browsers"]):
            if (profile, session_id) in conn.watching:
                try:
                    await conn.send(msg)
                except ConnectionError:
                    pass
    return on_complete


# ============================================================================================ rename / delete

async def _hermes_running(request, profile: str, sid: str) -> bool:
    from .app import _live_running
    bridge = _bridge(request)
    w = bridge._find_watch(profile, sid)
    if w is not None and w.running:
        return True
    live = await _live_running(request.app, [profile])
    return bool(live.get((profile, sid)))


def _admin(fn):
    async def wrapper(request):
        from .session_admin import AdminError
        try:
            return await fn(request)
        except AdminError as exc:
            return jerr(str(exc), exc.status)
        except cs.MoveError as exc:
            return jerr(str(exc), exc.status)
    return wrapper


@_admin
async def hermes_session_admin(request):
    from . import session_admin
    profile = _profile(request.query.get("profile"))
    sid = request.query.get("id", "")
    running = await _hermes_running(request, profile, sid)
    return web.json_response(await asyncio.to_thread(session_admin.info, request.app["store"], profile, sid, running))


@_admin
async def hermes_session_rename(request):
    from . import session_admin
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    sid = str(body.get("id") or "")
    running = await _hermes_running(request, profile, sid)
    res = await asyncio.to_thread(session_admin.rename, request.app["store"], profile, sid, str(body.get("title") or ""), running)
    log.info("hermes session renamed profile=%s id=%s", profile, sid)
    return web.json_response(res)


@_admin
async def hermes_session_delete(request):
    from . import session_admin
    body = await _body(request)
    _confirmed(body)
    profile = _profile(body.get("profile"))
    sid = str(body.get("id") or "")
    row = await asyncio.to_thread(request.app["store"].session, profile, sid)
    if not row:
        return jerr("session not found", 404)
    if body.get("confirm_text") not in ("DELETE", row.get("title")):
        return jerr("type DELETE (or the session title) to confirm")
    running = await _hermes_running(request, profile, sid)
    res = await asyncio.to_thread(session_admin.delete, request.app["store"], profile, sid, running,
                                  export_first=bool(body.get("export_first")))
    log.info("hermes session deleted profile=%s id=%s children=%s exported=%s", profile, sid, res.get("children"),
             bool(res.get("exported")))
    return web.json_response(res)


@_admin
async def hermes_session_unarchive(request):
    from .session_admin import SESSION_ID_RE
    if not config.ALLOW_WRITES:
        return jerr("changes are disabled on this deployment", 403)
    body = await _body(request)
    profile, sid = _profile(body.get("profile")), str(body.get("id") or "")
    if not SESSION_ID_RE.match(sid) or not await asyncio.to_thread(request.app["store"].session, profile, sid):
        return jerr("session not found", 404)
    try:
        # pinned in the same step: Hermes' bulk archive spares pinned chats, so the daily sweep leaves it from now on
        rest, path = request.app["bridge"].rest, f"/api/sessions/{quote(sid, safe='')}"
        # Hermes only takes a change that names the version of the chat it was made against
        seen = await rest("GET", path, profile=profile, timeout=30)
        await rest("PATCH", path, profile=profile, timeout=30, body={
            "archived": False, "pinned": True, "profile": profile, "request_id": uuid.uuid4().hex,
            "expected_revision": seen.get("runtime_revision") or 0})
    except GatewayError as exc:
        return jerr(f"Hermes did not bring it back: {exc.message}", 502)
    return web.json_response({"ok": True})


@_admin
async def hermes_session_export(request):
    from . import session_admin
    body = await _body(request)
    profile = _profile(body.get("profile"))
    return web.json_response(await asyncio.to_thread(session_admin.export, profile, str(body.get("id") or "")))


async def claude_helper(request):
    """Manual override of the automatic helper classification ("Mark as helper" / "Mark as mine").
    Writes data/helper_overrides.json; an override equal to the automatic result is simply removed."""
    from . import helper_agents
    body = await _body(request)
    sid = str(body.get("id") or "")
    want = body.get("helper")
    if not isinstance(want, bool):
        return jerr("helper must be true or false")
    found = await asyncio.to_thread(cs.find_session, sid)
    if not found:
        return jerr("session not found", 404)
    _state, project, path = found
    summ = await asyncio.to_thread(cs.summarize, path)
    reg = helper_agents.load()
    base = helper_agents.auto_helper(summ.get("entrypoint")) or project in reg["helper_projects"]
    try:
        await asyncio.to_thread(helper_agents.set_override, sid, want, base)
    except ValueError as exc:
        return jerr(str(exc))
    info = await asyncio.to_thread(cs.helper_info, sid, project, summ)
    log.info("claude session %s marked as %s", sid, "helper" if want else "the owner's")
    return web.json_response({"ok": True, **info})


@_admin
async def claude_rename(request):
    body = await _body(request)
    _confirmed(body)
    res = await asyncio.to_thread(cs.rename_session, str(body.get("id") or ""), str(body.get("project") or ""),
                                  str(body.get("title") or ""))
    log.info("claude session renamed id=%s", res["id"])
    return web.json_response(res)


@_admin
async def claude_delete(request):
    body = await _body(request)
    _confirmed(body)
    res = await asyncio.to_thread(cs.delete_session, str(body.get("id") or ""), str(body.get("project") or ""),
                                  str(body.get("confirm_text") or ""))
    log.info("claude session deleted id=%s", res["id"])
    return web.json_response(res)


def register(app: web.Application):
    app["voice_turns"] = {}
    app["voice_last"] = {}   # (profile, session): when the owner last spoke there, unless something typed came after it
    app["voice_seen"] = deque(maxlen=200)
    app["bridge"].on_complete = make_voice_reply_hook(app)
    r = app.router
    r.add_get("/api/hermes/subagents", hermes_subagents)
    r.add_get("/api/hermes/session/admin", hermes_session_admin)
    r.add_post("/api/hermes/session/rename", hermes_session_rename)
    r.add_post("/api/hermes/session/delete", hermes_session_delete)
    r.add_post("/api/hermes/session/export", hermes_session_export)
    r.add_post("/api/hermes/session/unarchive", hermes_session_unarchive)
    r.add_post("/api/claude/rename", claude_rename)
    r.add_post("/api/claude/helper", claude_helper)
    r.add_post("/api/claude/delete", claude_delete)
    r.add_post("/api/hermes/subagent/interrupt", hermes_subagent_interrupt)
    r.add_get("/api/claude/subagents", claude_subagents)
    r.add_get("/api/claude/subagent", claude_subagent)
    r.add_get("/api/cron/jobs", cron_jobs)
    r.add_get("/api/cron/runs", cron_runs)
    r.add_get("/api/cron/output", cron_output)
    r.add_get("/api/cron/system", cron_system)
    r.add_post("/api/cron/{action:pause|resume|trigger|delete|update}", cron_action)
    r.add_get("/api/caps/overview", caps_overview)
    r.add_post("/api/caps/skill/toggle", caps_skill_toggle)
    r.add_post("/api/caps/skill/create", caps_skill_create)
    r.add_post("/api/caps/toolsets/platform", caps_toolset_platform)
    r.add_post("/api/caps/mcp/toggle", caps_mcp_toggle)
    r.add_post("/api/caps/mcp/tools", caps_mcp_tools)
    r.add_post("/api/caps/plugin/toggle", caps_plugin_toggle)
    r.add_get("/api/caps/hub/search", hub_search)
    r.add_get("/api/caps/hub/official", hub_official)
    r.add_get("/api/caps/hub/sources", hub_sources)
    r.add_get("/api/caps/hub/preview", hub_preview)
    r.add_post("/api/caps/hub/install", hub_install)
    r.add_get("/api/caps/hub/action", hub_action_status)
    r.add_post("/api/chat/voice", chat_voice)
    r.add_get("/api/voice/list", voice_list)
    r.add_get("/api/voice/file/{vid}", voice_file)
