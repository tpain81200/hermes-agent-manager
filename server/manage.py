"""Manage area: profiles, skills, memory, cron, config (redacted), gateway status and logs.

Reads are direct file reads under ~/.hermes. Writes (skills, memory) are confined, atomic, backed up
and require the UI to have shown a diff and asked for confirmation (the API also requires the caller
to echo the sha256 of the content it based the edit on, so a stale editor cannot clobber a newer file).
"""
from __future__ import annotations

import contextlib
import difflib
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import psutil
import yaml

from . import config, platforms
from .fsutil import WriteError, atomic_write, backup, confined, move_to_backup
from .redact import redact_text, redact_tree

SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MEMORY_FILES = {"memory": "MEMORY.md", "user": "USER.md"}
ENTRY_DELIMITER = "\n§\n"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def check_profile(profile: str) -> Path:
    if not isinstance(profile, str) or not PROFILE_RE.match(profile) or profile not in config.PROFILES:
        raise WriteError("unknown profile", 404)
    home = config.profile_home(profile)
    if not home.is_dir():
        raise WriteError("profile directory missing", 404)
    return home


# --------------------------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------------------------

_cfg_cache: dict[str, tuple[float, dict]] = {}


def load_config(profile: str) -> dict:
    path = config.profile_home(profile) / "config.yaml"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _cfg_cache.get(str(path))
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        data = yaml.safe_load(path.read_text("utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _cfg_cache[str(path)] = (mtime, data)
    return data


def env_keys(profile: str) -> set[str]:
    """Names (never values) of variables set in the profile's .env."""
    path = config.profile_home(profile) / ".env"
    keys = set()
    try:
        for line in path.read_text("utf-8", "replace").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.replace("export ", "").strip()
            if v.strip():
                keys.add(k)
    except OSError:
        pass
    return keys


PLATFORM_ENV = {
    "signal": "SIGNAL_ACCOUNT", "telegram": "TELEGRAM_BOT_TOKEN", "discord": "DISCORD_BOT_TOKEN",
    "slack": "SLACK_BOT_TOKEN", "whatsapp": "WHATSAPP_ENABLED", "matrix": "MATRIX_ACCESS_TOKEN",
    "email": "EMAIL_ADDRESS", "sms": "TWILIO_ACCOUNT_SID", "homeassistant": "HASS_TOKEN",
}


def config_summary(profile: str) -> dict:
    cfg = load_config(profile)
    model = cfg.get("model") if isinstance(cfg.get("model"), dict) else {}
    pt = cfg.get("platform_toolsets") if isinstance(cfg.get("platform_toolsets"), dict) else {}
    comp = cfg.get("compression") if isinstance(cfg.get("compression"), dict) else {}
    tts = cfg.get("tts") if isinstance(cfg.get("tts"), dict) else {}
    stt = cfg.get("stt") if isinstance(cfg.get("stt"), dict) else {}
    voice = cfg.get("voice") if isinstance(cfg.get("voice"), dict) else {}
    mem = cfg.get("memory") if isinstance(cfg.get("memory"), dict) else {}
    agent = cfg.get("agent") if isinstance(cfg.get("agent"), dict) else {}
    approvals = cfg.get("approvals") if isinstance(cfg.get("approvals"), dict) else {}
    keys = env_keys(profile)
    enabled = cfg.get("platforms") if isinstance(cfg.get("platforms"), dict) else {}
    apps = sorted({p for p, k in PLATFORM_ENV.items() if k in keys}
                  | {str(p) for p, v in enabled.items() if isinstance(v, dict) and v.get("enabled") is True})
    approval_mode = (approvals.get("mode") or agent.get("approval_mode") or cfg.get("approval_mode")
                     or ("yolo" if agent.get("yolo") else None))
    return redact_tree({
        "model": model.get("default"),
        "provider": model.get("provider"),
        "toolsets": {k: v for k, v in pt.items() if isinstance(v, list) and (k in ("cli", "cron", "desktop", "tui") or platforms.is_chat(k))},
        "platforms": apps,
        "approvals": approval_mode or "default (ask)",
        "timezone": cfg.get("timezone"),
        "compression": {k: comp.get(k) for k in ("enabled", "threshold", "target_ratio", "summary_model", "protect_last_n")
                        if k in comp},
        "tts": {"provider": tts.get("provider"), "auto_tts": voice.get("auto_tts"), "mode": voice.get("auto_tts_mode")},
        "stt": {k: stt.get(k) for k in ("enabled", "provider", "model") if k in stt},
        "memory": {"memory_char_limit": mem.get("memory_char_limit", 2200),
                   "user_char_limit": mem.get("user_char_limit", 1375),
                   "provider": mem.get("provider")},
        "webapp": cfg.get("webapp") if isinstance(cfg.get("webapp"), dict) else None,
    })


_COMMENT_SECRET = re.compile(r"(?i)(key|token|secret|password|passwd|credential|bearer|auth)")


def config_redacted_text(profile: str) -> str:
    """The config.yaml re-serialised from the parsed tree with secrets redacted (comments dropped)."""
    cfg = load_config(profile)
    tree = redact_tree(cfg)
    # Command lines in tts/stt providers may embed keys as positional args: redact long opaque args.
    text = yaml.safe_dump(tree, sort_keys=False, allow_unicode=True, width=120)
    return redact_text(text)


# --------------------------------------------------------------------------------------------
# Skills
# --------------------------------------------------------------------------------------------

def _frontmatter(text: str) -> dict:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    try:
        data = yaml.safe_load(text[3:end])
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def skills_root(profile: str) -> Path:
    return check_profile(profile) / "skills"


def list_skills(profile: str) -> list[dict]:
    root = skills_root(profile)
    out = []
    if not root.is_dir():
        return out
    root_r = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        depth = Path(dirpath).relative_to(root).parts
        if len(depth) > 4:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        if "SKILL.md" not in filenames:
            continue
        path = Path(dirpath) / "SKILL.md"
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text("utf-8", "replace")
            st = path.stat()
        except OSError:
            continue
        fm = _frontmatter(text)
        real = path.resolve()
        external = True
        with contextlib.suppress(ValueError):
            real.relative_to(root_r)
            external = False
        through_link = any((root / Path(*Path(rel).parts[:i])).is_symlink() for i in range(1, len(Path(rel).parts)))
        parts = Path(rel).parts
        out.append({
            "path": rel,
            "dir": Path(rel).parent.as_posix(),
            "category": parts[0] if len(parts) > 2 else None,
            "name": str(fm.get("name") or Path(rel).parent.name),
            "description": redact_text(str(fm.get("description") or ""))[:400],
            "version": fm.get("version"),
            "size": st.st_size,
            "mtime": st.st_mtime,
            "readonly": external or through_link,
            "readonly_reason": ("symlink to " + str(real.parent).replace(str(config.HOME), "~")) if (external or through_link) else None,
        })
    out.sort(key=lambda s: ((s["category"] or ""), s["name"]))
    return out


def _skill_path(profile: str, rel: str) -> tuple[Path, Path]:
    root = skills_root(profile)
    if not isinstance(rel, str) or rel.startswith("/") or "\\" in rel or "\0" in rel:
        raise WriteError("invalid skill path")
    parts = Path(rel).parts
    if not parts or parts[-1] != "SKILL.md" or any(p in ("..", ".", "") for p in parts) or len(parts) > 5:
        raise WriteError("invalid skill path")
    return root, root / rel


def read_skill(profile: str, rel: str) -> dict:
    root, path = _skill_path(profile, rel)
    # Reads may follow the symlinked skills (they are part of the profile), but must stay a SKILL.md file.
    if not path.is_file():
        raise WriteError("skill not found", 404)
    text = path.read_text("utf-8", "replace")
    writable = True
    try:
        confined(path, root)
    except WriteError:
        writable = False
    return {"path": rel, "content": text, "sha256": sha(text), "writable": writable and config.ALLOW_WRITES,
            "frontmatter": {k: str(v)[:400] for k, v in _frontmatter(text).items()}}


def diff_text(old: str, new: str, name: str) -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), f"a/{name}", f"b/{name}", n=3))


def _require_writes():
    if not config.ALLOW_WRITES:
        raise WriteError("writes are disabled on this deployment (HAM_ALLOW_WRITES=0)", 403)


def write_skill(profile: str, rel: str, content: str, base_sha: str | None, *, dry_run: bool) -> dict:
    _require_writes()
    root, path = _skill_path(profile, rel)
    if not isinstance(content, str) or len(content) > 512 * 1024:
        raise WriteError("content missing or too large")
    if not path.is_file():
        raise WriteError("skill not found", 404)
    confined(path, root)
    old = path.read_text("utf-8", "replace")
    if base_sha and base_sha != sha(old):
        raise WriteError("the skill changed on disk since you opened it; reload and re-apply", 409)
    d = diff_text(old, content, rel)
    if dry_run:
        return {"diff": d, "changed": old != content, "sha256": sha(old)}
    if not base_sha:
        raise WriteError("base sha256 required to save", 400)
    if old == content:
        return {"ok": True, "changed": False}
    saved = backup(path, f"{profile}-skill-{rel.replace('/', '__')}")
    atomic_write(path, content)
    return {"ok": True, "changed": True, "backup": str(saved.relative_to(config.APP_DIR)) if saved else None,
            "sha256": sha(content)}


SKILL_TEMPLATE = """---
name: {name}
description: {description}
---

# {title}

Describe when to use this skill and the steps to follow.
"""


def create_skill(profile: str, category: str | None, name: str, description: str, content: str | None) -> dict:
    _require_writes()
    root = skills_root(profile)
    if not SKILL_NAME_RE.match(name or ""):
        raise WriteError("skill name must be lowercase letters, digits, '.', '_' or '-'")
    if category and not CATEGORY_RE.match(category):
        raise WriteError("invalid category name")
    desc = " ".join(str(description or "").split())[:300]
    if not desc:
        raise WriteError("description required")
    skill_dir = (root / category / name) if category else (root / name)
    if category:
        cat_dir = root / category
        if cat_dir.exists():
            confined(cat_dir / "x", root)  # category must not be a symlink leaving the root
    if skill_dir.exists():
        raise WriteError("a skill with that name already exists", 409)
    confined(skill_dir / "SKILL.md", root)
    text = content if isinstance(content, str) and content.strip() else SKILL_TEMPLATE.format(
        name=name, description=json.dumps(desc), title=name.replace("-", " ").title())
    if len(text) > 512 * 1024:
        raise WriteError("content too large")
    skill_dir.mkdir(parents=True, exist_ok=False, mode=0o755)
    atomic_write(skill_dir / "SKILL.md", text, mode=0o644)
    rel = (skill_dir / "SKILL.md").relative_to(root).as_posix()
    return {"ok": True, "path": rel}


def delete_skill(profile: str, rel: str, base_sha: str | None) -> dict:
    _require_writes()
    root, path = _skill_path(profile, rel)
    if not path.is_file():
        raise WriteError("skill not found", 404)
    skill_dir = path.parent
    if skill_dir.is_symlink():
        raise WriteError("this skill is a symlink to another folder; refusing to delete it from here", 403)
    confined(path, root)
    if skill_dir.resolve() == root.resolve():
        raise WriteError("refusing to delete the skills root", 403)
    nested = [p for p in skill_dir.rglob("SKILL.md") if p != path]
    if nested:
        raise WriteError(f"this folder also contains {len(nested)} other skill(s); delete those first", 409)
    old = path.read_text("utf-8", "replace")
    if not base_sha or base_sha != sha(old):
        raise WriteError("the skill changed on disk since you opened it; reload first", 409)
    # Never destroy: the whole skill folder is moved into the backups folder.
    dest = move_to_backup(skill_dir, f"{profile}-skill-{rel.replace('/', '__')[:-9]}")
    return {"ok": True, "moved_to": str(dest.relative_to(config.APP_DIR))}


# --------------------------------------------------------------------------------------------
# Memory
# --------------------------------------------------------------------------------------------

def _memory_limits(profile: str) -> dict:
    mem = load_config(profile).get("memory")
    mem = mem if isinstance(mem, dict) else {}
    return {"memory": int(mem.get("memory_char_limit", 2200) or 2200),
            "user": int(mem.get("user_char_limit", 1375) or 1375)}


def memory_entries(text: str) -> list[str]:
    return [e.strip() for e in re.split(r"(?m)^\s*§\s*$", text) if e.strip()]


def char_count(text: str) -> int:
    return len(ENTRY_DELIMITER.join(memory_entries(text)))


def read_memory(profile: str) -> dict:
    home = check_profile(profile)
    limits = _memory_limits(profile)
    out = {}
    for target, fname in MEMORY_FILES.items():
        path = home / "memories" / fname
        try:
            text = path.read_text("utf-8", "replace")
            exists = True
        except FileNotFoundError:
            text, exists = "", False
        out[target] = {"file": fname, "exists": exists, "content": text, "sha256": sha(text),
                       "chars": char_count(text), "entries": len(memory_entries(text)), "limit": limits[target]}
    out["writable"] = config.ALLOW_WRITES
    return out


@contextlib.contextmanager
def _hermes_memory_lock(path: Path):
    """Take the same exclusive flock Hermes' memory tool uses (<file>.lock)."""
    lock_path = path.with_suffix(path.suffix + ".lock")
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        deadline = time.time() + 5
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    raise WriteError("memory file is locked by Hermes right now; try again", 409)
                time.sleep(0.1)
        yield
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def write_memory(profile: str, target: str, content: str, base_sha: str | None, *, dry_run: bool) -> dict:
    _require_writes()
    home = check_profile(profile)
    if target not in MEMORY_FILES:
        raise WriteError("unknown memory target")
    if not isinstance(content, str) or len(content) > 64 * 1024:
        raise WriteError("content missing or too large")
    mdir = home / "memories"
    path = mdir / MEMORY_FILES[target]
    confined(path, home)
    limit = _memory_limits(profile)[target]
    old = path.read_text("utf-8", "replace") if path.exists() else ""
    if base_sha and base_sha != sha(old):
        raise WriteError("the file changed on disk since you opened it (the agent may have written to it); reload", 409)
    new_count = char_count(content)
    result = {"diff": diff_text(old, content, MEMORY_FILES[target]), "changed": old != content,
              "chars": new_count, "limit": limit, "over_limit": new_count > limit}
    if dry_run:
        return result
    if not base_sha:
        raise WriteError("base sha256 required to save", 400)
    if new_count > limit:
        raise WriteError(f"over the {limit:,}-character budget ({new_count:,}); Hermes would block further memory writes", 400)
    if old == content:
        return {**result, "ok": True}
    with _hermes_memory_lock(path):
        current = path.read_text("utf-8", "replace") if path.exists() else ""
        if sha(current) != base_sha:
            raise WriteError("the file changed while saving; reload", 409)
        saved = backup(path, f"{profile}-memory-{MEMORY_FILES[target]}")
        atomic_write(path, content if content.endswith("\n") or not content else content)
    return {**result, "ok": True, "backup": str(saved.relative_to(config.APP_DIR)) if saved else None,
            "sha256": sha(content)}


# --------------------------------------------------------------------------------------------
# Cron
# --------------------------------------------------------------------------------------------

def list_cron(profile: str) -> list[dict]:
    home = check_profile(profile)
    path = home / "cron" / "jobs.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    out = []
    for j in jobs if isinstance(jobs, list) else []:
        if not isinstance(j, dict):
            continue
        sched = j.get("schedule") if isinstance(j.get("schedule"), dict) else {}
        out.append(redact_tree({
            "id": j.get("id"), "name": j.get("name"), "enabled": j.get("enabled"), "state": j.get("state"),
            "schedule": j.get("schedule_display") or sched.get("display") or sched.get("expr"),
            "next_run_at": j.get("next_run_at"), "last_run_at": j.get("last_run_at"),
            "last_status": j.get("last_status"), "last_error": (str(j.get("last_error"))[:400] if j.get("last_error") else None),
            "deliver": j.get("deliver"), "model": j.get("model"), "skills": j.get("skills") or ([j["skill"]] if j.get("skill") else []),
            "workdir": j.get("workdir"), "timezone": j.get("timezone"), "failure_streak": j.get("failure_streak"),
            "paused_reason": j.get("paused_reason"),
            "prompt": str(j.get("prompt") or "")[:1200],
        }))
    return out


# --------------------------------------------------------------------------------------------
# Gateway / system status
# --------------------------------------------------------------------------------------------

def service_state() -> str:
    """'active' when the machine's service manager (launchd or systemd) runs the Hermes gateway."""
    return launchd_state(config.GATEWAY_LABEL) if config.IS_MAC else systemd_state(config.GATEWAY_UNIT)


def systemd_state(unit: str) -> str:
    """The system service, else the user service; 'unknown' without systemd (a container, WSL)."""
    best = "unknown"
    for scope in ([], ["--user"]):
        try:
            r = subprocess.run(["systemctl", *scope, "is-active", unit], capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        got = r.stdout.strip()[:40]
        if got == "active":
            return got
        best = got or best
    return best


def launchd_state(label: str) -> str:
    """'active' when launchd has the service running, in the logged-in session or in the background one."""
    for domain in ("gui", "user"):
        try:
            r = subprocess.run(["/bin/launchctl", "print", f"{domain}/{os.getuid()}/{label}"], capture_output=True,
                               text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return "unknown"
        if r.returncode == 0:
            m = re.search(r"^\s*state = (.+)$", r.stdout, re.M)
            return "active" if m and m.group(1).strip() == "running" else (m.group(1).strip()[:40] if m else "loaded")
    return "not loaded"


_du_cache: dict = {"at": 0.0, "bytes": None, "running": False}


def _du_worker():
    total = 0
    for dirpath, dirnames, filenames in os.walk(config.HERMES_HOME):
        for f in filenames:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(dirpath, f)).st_blocks * 512
    _du_cache.update(at=time.time(), bytes=total, running=False)


def hermes_disk_usage() -> dict:
    if not _du_cache["running"] and time.time() - _du_cache["at"] > 600:
        _du_cache["running"] = True
        threading.Thread(target=_du_worker, daemon=True).start()
    fs = shutil.disk_usage(config.HERMES_HOME)
    return {"hermes_bytes": _du_cache["bytes"], "measured_at": _du_cache["at"] or None,
            "fs_total": fs.total, "fs_used": fs.used, "fs_free": fs.free}


def tail_lines(path: Path, n: int, max_bytes: int = 2_000_000) -> list[str]:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            chunk = min(size, max_bytes)
            fh.seek(size - chunk)
            data = fh.read(chunk)
    except OSError:
        return []
    lines = data.decode("utf-8", "replace").splitlines()
    if chunk < size and lines:
        lines = lines[1:]
    return lines[-n:]


_CONN_RE = re.compile(r"^(\S+ \S+).*?\b([a-z][a-z0-9_]{2,30}) (connected|disconnected)\b.*?\(profile: ([a-z0-9_-]+)\)", re.I)


def chat_status(state: dict, lines: list[str]) -> dict:
    """{profile: {platform, state, at}} of each agent's chat app: from the gateway's own state file (keys are
    '<platform>' or '<profile>:<platform>'), else from the newest connect/disconnect line in its log."""
    out: dict[str, dict] = {}
    for line in lines:
        m = _CONN_RE.search(line)
        if m and platforms.is_chat(m.group(2).lower()):
            out[m.group(4)] = {"platform": m.group(2).lower(), "state": m.group(3).lower(), "at": m.group(1)[:19]}
    rows = state.get("platforms") if isinstance(state, dict) else None
    seen: dict[str, dict] = {}
    for key, v in (rows or {}).items() if isinstance(rows, dict) else ():
        profile, _, platform = str(key).rpartition(":")
        if isinstance(v, dict) and platforms.is_chat(platform):
            row = {"platform": platform, "state": v.get("state"), "at": str(v.get("updated_at") or "")[:19].replace("T", " ")}
            if seen.get(profile or "default", {}).get("state") != "connected":
                seen[profile or "default"] = row
    return {**out, **seen}


def _same_process(pid: int, want) -> float | None:
    """The process' start time when *pid* is still the process that wrote *want* as its start time, else None."""
    try:
        started = psutil.Process(pid).create_time()
    except psutil.Error:
        return None
    if not isinstance(want, (int, float)):
        return started
    ticks = proc_ticks(pid)  # Linux: clock ticks since boot. macOS: hundredths of a second since 1970.
    if ticks is not None:
        return started if ticks == want else None
    return started if abs(want / 100 - started) < 3 else None


def proc_ticks(pid: int) -> int | None:
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
        return int(raw[raw.rfind(")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def gateway_status() -> dict:
    state = {}
    with contextlib.suppress(OSError, ValueError):
        state = json.loads((config.HERMES_HOME / "gateway_state.json").read_text("utf-8"))
    pid = state.get("pid") if isinstance(state, dict) else None
    started = _same_process(pid, state.get("start_time")) if isinstance(pid, int) else None
    alive = started is not None
    uptime = time.time() - started if alive else None
    lines = tail_lines(config.HERMES_HOME / "logs" / "gateway.log", 4000)
    return {
        "service": service_state(),
        "manager": "launchd" if config.IS_MAC else "systemd",
        "pid_alive": alive,
        "uptime": uptime,
        "state": state.get("gateway_state") if isinstance(state, dict) else None,
        "version": state.get("code_version") if isinstance(state, dict) else None,
        "active_agents": state.get("active_agents") if isinstance(state, dict) else None,
        "served_profiles": state.get("served_profiles") if isinstance(state, dict) else [],
        "updated_at": state.get("updated_at") if isinstance(state, dict) else None,
        "chat": chat_status(state, lines),
    }


def log_tail(name: str = "gateway", n: int = 200, profile: str | None = None) -> dict:
    allowed = {"gateway": "gateway.log", "errors": "errors.log", "agent": "agent.log"}
    if name not in allowed:
        raise WriteError("unknown log")
    base = config.HERMES_HOME if not profile or profile == "default" else check_profile(profile)
    path = base / "logs" / allowed[name]
    n = max(10, min(int(n), 1000))
    lines = [redact_text(l) for l in tail_lines(path, n)]
    return {"file": str(path).replace(str(config.HOME), "~"), "lines": lines}


# --------------------------------------------------------------------------------------------
# Profiles overview
# --------------------------------------------------------------------------------------------

def _db_stats(profile: str) -> dict:
    path = config.profile_home(profile) / "state.db"
    if not path.exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return {}
    try:
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
        out = {}
        if "source" in cols:
            out["sessions_by_source"] = {r[0] or "unknown": r[1] for r in con.execute(
                "SELECT source, COUNT(*) FROM sessions GROUP BY source")}
        tok = [c for c in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "estimated_cost_usd")
               if c in cols]
        if tok:
            row = con.execute("SELECT " + ", ".join(f"COALESCE(SUM({c}),0)" for c in tok) + " FROM sessions").fetchone()
            out["usage"] = dict(zip(tok, row))
            since = time.time() - 7 * 86400
            if "started_at" in cols:
                row = con.execute("SELECT " + ", ".join(f"COALESCE(SUM({c}),0)" for c in tok) +
                                  " FROM sessions WHERE started_at >= ?", (since,)).fetchone()
                out["usage_7d"] = dict(zip(tok, row))
        return out
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def profiles_overview(hermes_store=None) -> list[dict]:
    out = []
    gw = gateway_status()
    for p in config.PROFILES:
        home = config.profile_home(p)
        if not home.is_dir():
            continue
        summary = config_summary(p)
        stats = _db_stats(p)
        last_chat = hermes_store.last_chat_activity(p) if hermes_store else None
        out.append({
            "id": p, "label": config.PROFILE_LABELS.get(p, p.title()),
            "is_agent": p in config.AGENT_PROFILES,
            "home": str(home).replace(str(config.HOME), "~"),
            "served": p in (gw.get("served_profiles") or []) or (p == "default" and gw["pid_alive"]),
            "chat": (gw.get("chat") or {}).get(p),
            "last_chat_activity": last_chat,
            **summary, **stats,
            "skills_count": len(list_skills(p)) if (home / "skills").is_dir() else 0,
            "cron_count": len(list_cron(p)),
        })
    return out
