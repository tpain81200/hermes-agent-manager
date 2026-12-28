"""Cron: every Hermes cron job across profiles, plus read-only system schedules.

Reads: the gateway's dashboard REST (`GET /api/cron/jobs?profile=all`, the same route the built-in app uses),
falling back to a read-only parse of each profile's cron/jobs.json. Run output is read from
<profile>/cron/output/<job_id>/*.md and run records from cron/executions.db (opened read-only).
Changes go ONLY through Hermes' supported dashboard REST routes (pause, resume, trigger, PUT updates, DELETE);
the job store files are never written by this app.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import config
from .manage import load_config
from .redact import redact_text

JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
OUTPUT_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.md$")
DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
EDITABLE = {"name", "prompt", "schedule", "deliver", "skills", "timezone", "model"}


# ---------------------------------------------------------------------------------- plain English

def _time(h: int, m: int) -> str:
    suffix = "am" if h < 12 else "pm"
    hh = h % 12 or 12
    return f"{hh}:{m:02d} {suffix}" if m else f"{hh} {suffix}"


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def describe_cron(expr: str) -> str | None:
    """Plain English for common 5-field cron shapes (port of Hermes web/src/lib/schedule.ts logic, extended
    with day lists and simple hour steps). None when the shape would be misleading to humanise."""
    parts = (expr or "").split()
    if len(parts) != 5:
        return None
    mi, hr, dom, mon, dow = parts
    if mon != "*":
        return None
    if not mi.isdigit():
        if mi.startswith("*/") and mi[2:].isdigit() and hr == "*" and dom == "*" and dow == "*":
            return f"Every {int(mi[2:])} minutes"
        return None
    m = int(mi)
    if hr.startswith("*/") and hr[2:].isdigit() and dom == "*" and dow == "*":
        return f"Every {int(hr[2:])} hours at :{m:02d}"
    hours = [int(h) for h in hr.split(",")] if re.fullmatch(r"\d{1,2}(,\d{1,2})*", hr) else None
    if hours is None:
        return None
    times = " and ".join(_time(h, m) for h in hours)
    if dom == "*" and dow == "*":
        return f"Every day at {times}"
    if dom == "*":
        days = _days(dow)
        if days is None:
            return None
        if days == [1, 2, 3, 4, 5]:
            return f"Weekdays at {times}"
        if days == [0, 6]:
            return f"Weekends at {times}"
        if len(days) == 1:
            return f"Every {['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'][days[0]]} at {times}"
        return f"Every {', '.join(DAYS[d] for d in days)} at {times}"
    if dow == "*" and dom.isdigit():
        return f"Monthly on the {_ordinal(int(dom))} at {times}"
    return None


def _days(dow: str) -> list[int] | None:
    out: set[int] = set()
    for part in dow.split(","):
        if re.fullmatch(r"\d", part):
            out.add(int(part) % 7)
        elif re.fullmatch(r"\d-\d", part):
            a, b = map(int, part.split("-"))
            if a > b:
                return None
            out.update(x % 7 for x in range(a, b + 1))
        else:
            return None
    return sorted(out)


def describe_schedule(schedule, display: str | None, tz: str | None) -> str:
    sched = schedule if isinstance(schedule, dict) else {}
    kind = sched.get("kind")
    if kind == "interval" and isinstance(sched.get("minutes"), (int, float)):
        n = int(sched["minutes"])
        if n % 1440 == 0:
            return f"Every {n // 1440} day{'s' if n // 1440 > 1 else ''}"
        if n % 60 == 0:
            return f"Every {n // 60} hour{'s' if n // 60 > 1 else ''}"
        return f"Every {n} minutes"
    if kind == "once" and sched.get("run_at"):
        try:
            d = datetime.fromisoformat(str(sched["run_at"]))
            return f"Once, {d.strftime('%a %b')} {d.day} at {_time(d.hour, d.minute)}"
        except ValueError:
            return f"Once at {sched['run_at']}"
    expr = sched.get("expr") or display or (schedule if isinstance(schedule, str) else "")
    return describe_cron(str(expr)) or str(display or expr or "—")


# ---------------------------------------------------------------------------------- reading

def _profile_tz(profile: str) -> str:
    return str(load_config(profile).get("timezone") or config.TIMEZONE)


def _cron_mode(profile: str) -> str:
    appr = load_config(profile).get("approvals")
    mode = appr.get("cron_mode") if isinstance(appr, dict) else None
    return str(mode or "deny")


def jobs_from_files() -> list[dict]:
    out = []
    for p in config.PROFILES:
        path = config.profile_home(p) / "cron" / "jobs.json"
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        for j in (data.get("jobs") if isinstance(data, dict) else data) or []:
            if isinstance(j, dict):
                out.append({**j, "profile": p})
    return out


def enrich(job: dict) -> dict:
    p = job.get("profile") if job.get("profile") in config.PROFILES else "default"
    sched = job.get("schedule") if isinstance(job.get("schedule"), dict) else {}
    tz = job.get("timezone") or _profile_tz(p)
    skills = job.get("skills") or ([job["skill"]] if job.get("skill") else [])
    enabled = job.get("enabled", True) is not False
    state = job.get("state") or ("scheduled" if enabled else "paused")
    if not enabled and state == "scheduled":
        state = "paused"
    return {
        "id": str(job.get("id")), "profile": p, "agent": config.PROFILE_LABELS.get(p, p),
        "name": job.get("name") or job.get("id"), "prompt": redact_text(str(job.get("prompt") or ""))[:8000],
        "schedule_text": describe_schedule(sched or job.get("schedule"), job.get("schedule_display"), tz),
        "schedule_raw": sched.get("expr") or sched.get("run_at") or job.get("schedule_display") or "",
        "schedule_kind": sched.get("kind"), "timezone": tz,
        "next_run_at": job.get("next_run_at"), "last_run_at": job.get("last_run_at"),
        "last_status": job.get("last_status"), "last_error": redact_text(str(job.get("last_error") or ""))[:1000] or None,
        "last_delivery_error": redact_text(str(job.get("last_delivery_error") or ""))[:500] or None,
        "failure_streak": job.get("failure_streak") or 0,
        "deliver": job.get("deliver"), "enabled": enabled, "state": state,
        "paused_reason": job.get("paused_reason"), "skills": [str(s) for s in skills if s],
        "model": job.get("model"), "workdir": job.get("workdir"), "no_agent": bool(job.get("no_agent")),
        "repeat": job.get("repeat"), "created_at": job.get("created_at"),
        "cron_mode": _cron_mode(p),
        "runs": list_outputs(p, str(job.get("id")))[:12],
    }


def output_dir(profile: str, job_id: str) -> Path | None:
    if profile not in config.PROFILES or not JOB_ID_RE.match(job_id or ""):
        return None
    root = (config.profile_home(profile) / "cron" / "output").resolve()
    d = root / job_id
    try:
        if d.is_symlink() or not d.is_dir() or d.resolve().parent != root:
            return None
    except OSError:
        return None
    return d


def list_outputs(profile: str, job_id: str) -> list[dict]:
    d = output_dir(profile, job_id)
    if d is None:
        return []
    out = []
    for name in sorted((n for n in d.iterdir() if OUTPUT_NAME_RE.match(n.name)), key=lambda x: x.name, reverse=True)[:50]:
        try:
            st = name.stat()
            text = name.read_text("utf-8", "replace")[:300_000]
        except OSError:
            continue
        head = text[:4000]
        status = re.search(r"\*\*Status:\*\*\s*(.+)", head)
        # The response follows the (often long) prompt: take the text after the LAST "## Response" heading.
        resp = text.rsplit("## Response", 1)[1].strip() if "## Response" in text else ""
        out.append({"file": name.name, "size": st.st_size, "mtime": st.st_mtime,
                    "at": name.stem.replace("_", " ").replace("-", ":", 2).replace(":", "-", 2),
                    "status": status.group(1).strip()[:80] if status else None,
                    "preview": redact_text(" ".join(resp.split())[:400])})
    return out


def read_output(profile: str, job_id: str, name: str) -> str | None:
    d = output_dir(profile, job_id)
    if d is None or not OUTPUT_NAME_RE.match(name or ""):
        return None
    f = d / name
    try:
        if f.is_symlink() or not f.is_file():
            return None
        return redact_text(f.read_text("utf-8", "replace")[:400_000])
    except OSError:
        return None


def executions(profile: str, job_id: str, limit: int = 20) -> list[dict]:
    if profile not in config.PROFILES or not JOB_ID_RE.match(job_id or ""):
        return []
    path = config.profile_home(profile) / "cron" / "executions.db"
    if not path.exists():
        return []
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        try:
            con.row_factory = sqlite3.Row
            rows = con.execute("SELECT status, source, claimed_at, started_at, finished_at, error, delivery_outcome "
                               "FROM executions WHERE job_id=? ORDER BY julianday(claimed_at) DESC LIMIT ?",
                               (job_id, limit)).fetchall()
            return [{k: (redact_text(str(v))[:500] if k == "error" and v else v) for k, v in dict(r).items()} for r in rows]
        finally:
            con.close()
    except sqlite3.Error:
        return []


CRONTAB_REFUSED_HINT = (
    "The crontab can't be read from inside the hardened service: `crontab -l` needs setgid, which "
    "NoNewPrivileges switches off. The unit file bind-mounts the crontab read-only to {path} to avoid that; "
    "it is not there, so either the unit in use is an older copy or the user has no crontab.")


def _read_crontab() -> tuple[str | None, str | None, dict | None]:
    """(text, source, error). Tries the read-only bind-mounted copy first, then `crontab -l`."""
    f = config.CRONTAB_FILE
    try:
        if f.is_file():
            st = f.stat()
            return f.read_text("utf-8", "replace")[:200_000], f"{f} (copy as of service start, {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))})", None
    except OSError as exc:
        file_err = exc.strerror or type(exc).__name__
    else:
        file_err = None
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, None, {"kind": "unavailable", "message": f"crontab is not available ({type(exc).__name__})",
                            "hint": CRONTAB_REFUSED_HINT.format(path=f)}
    if r.returncode == 0:
        return r.stdout, "crontab -l", None
    msg = (r.stderr or "").strip()[:200]
    if config.IS_MAC and not msg:
        return "", "crontab -l (none)", None
    if re.search(r"no crontab for", msg, re.I):
        return "", "crontab -l (none)", None
    refused = re.search(r"permission denied|not allowed|operation not permitted|cannot open|setgid|seteuid", msg, re.I)
    return None, None, {"kind": "refused" if refused else "error", "message": msg or f"crontab -l exited {r.returncode}",
                        "hint": CRONTAB_REFUSED_HINT.format(path=f) + (f" (copy unreadable: {file_err})" if file_err else "")}


def system_jobs() -> dict:
    """Read-only context: this user's crontab and systemd timers."""
    out = {"crontab": [], "crontab_error": None, "timers": [], "timers_error": None}
    text, source, err = _read_crontab()
    out["crontab_source"] = source
    if text is None:
        out["crontab_error"] = err
    else:
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if re.match(r"^[A-Z_][A-Z0-9_]*=", s):
                out["crontab"].append({"env": redact_text(s)})
                continue
            parts = s.split(None, 5)
            if s.startswith("@"):
                sched, cmd = parts[0], " ".join(parts[1:])
            else:
                sched, cmd = " ".join(parts[:5]), (parts[5] if len(parts) > 5 else "")
            out["crontab"].append({"schedule": sched, "text": describe_cron(sched) or sched,
                                   "command": redact_text(cmd)[:500]})
    if config.IS_MAC:
        return out  # launchd has no list of upcoming runs
    try:
        r = subprocess.run(["systemctl", "list-timers", "--all", "--no-pager", "--output=json"],
                           capture_output=True, text=True, timeout=5)
        data = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip().startswith("[") else None
        if isinstance(data, list):
            for t in data:
                if isinstance(t, dict):
                    out["timers"].append({"unit": t.get("unit"), "activates": t.get("activates"),
                                          "next": t.get("next"), "last": t.get("last"), "left": t.get("left"),
                                          "passed": t.get("passed")})
        else:
            r = subprocess.run(["systemctl", "list-timers", "--all", "--no-pager"], capture_output=True,
                               text=True, timeout=5)
            out["timers_text"] = r.stdout[-20000:] if r.returncode == 0 else None
            if r.returncode != 0:
                out["timers_error"] = (r.stderr.strip() or "systemctl failed")[:200]
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        out["timers_error"] = type(exc).__name__
    return out


# --------------------------------------------------------------------------------------------
# Run history: executions.db + output files + the run's own Hermes session, merged
# --------------------------------------------------------------------------------------------

MACHINE_SOURCES = ("cron", "oneshot")  # scheduled / one-shot runs, not conversations: hidden in Chats by default
MATCH_WINDOW = 600  # seconds between an execution's finish and its output file / session end


def _epoch(t) -> float | None:
    if isinstance(t, (int, float)):
        return float(t)
    if not isinstance(t, str) or not t:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(t.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def title_base(job: dict) -> str:
    """Hermes titles a cron run session '<job name, whitespace-collapsed, max 60> · <Mon DD HH:MM>'
    (fallback 'cron <job id>'), see hermes-agent cron/scheduler.py."""
    return " ".join(str(job.get("name") or "").split())[:60].strip()


def session_matches_job(title: str | None, job: dict) -> bool:
    t = (title or "").strip()
    jid = str(job.get("id") or "")
    if jid and (t == f"cron {jid}" or t.startswith(f"cron {jid} ")):
        return True
    base = title_base(job)
    return bool(base) and t.startswith(base + " · ")


def job_for_session(profile: str, title: str | None, jobs: list[dict]) -> dict | None:
    cands = [j for j in jobs if j.get("profile") == profile and session_matches_job(title, j)]
    # the longest name wins when one job's name is a prefix of another's ("Check" vs "Check ads")
    cands.sort(key=lambda j: len(title_base(j)), reverse=True)
    return cands[0] if cands else None


def merge_runs(job: dict, execs: list[dict], outputs: list[dict], sessions: list[dict], limit: int = 30,
               jobs: list[dict] | None = None) -> list[dict]:
    """One row per run, newest first: time, status, duration, delivery, error, output file + preview and
    the run's session (openable as a transcript). Pieces are paired by time; unpaired pieces still show."""
    runs: list[dict] = []
    outs = [dict(o, _t=o.get("mtime")) for o in outputs]
    stamp = lambda s: dict(s, _t=_epoch(s.get("ended_at")) or _epoch(s.get("last_at")) or _epoch(s.get("started_at")),  # noqa: E731
                           _s=_epoch(s.get("started_at")))
    sess = [stamp(s) for s in sessions if session_matches_job(s.get("title"), job)]
    # A run the owner renamed no longer carries the job name: it can still pair with its execution when
    # it started within two minutes of it (other jobs' runs are not taken that way unless they started
    # at that same moment).
    others = [j for j in (jobs or []) if j.get("id") != job.get("id") and j.get("profile") == job.get("profile")]
    renamed = [stamp(s) for s in sessions if not session_matches_job(s.get("title"), job)
               and not any(session_matches_job(s.get("title"), o) for o in others)]

    def take(pool, t):
        if t is None:
            return None
        best = min((p for p in pool if p["_t"] is not None and abs(p["_t"] - t) <= MATCH_WINDOW),
                   key=lambda p: abs(p["_t"] - t), default=None)
        if best is not None:
            pool.remove(best)
        return best

    for ex in execs:
        start, end = _epoch(ex.get("started_at")) or _epoch(ex.get("claimed_at")), _epoch(ex.get("finished_at"))
        anchor = end or start
        s_ = take(sess, anchor)
        if s_ is None and start is not None:
            s_ = min((x for x in renamed if x["_s"] is not None and abs(x["_s"] - start) <= 120 and x["id"]),
                     key=lambda x: abs(x["_s"] - start), default=None)
            if s_ is not None:
                renamed.remove(s_)
        runs.append({"at": anchor, "started_at": start, "finished_at": end, "status": ex.get("status"),
                     "delivery": ex.get("delivery_outcome"), "error": ex.get("error"),
                     "_out": take(outs, anchor), "_sess": s_})
    for o in outs:   # output files without an execution row (older Hermes, pruned executions)
        runs.append({"at": o["_t"], "status": o.get("status"), "_out": o, "_sess": take(sess, o["_t"])})
    for s in sess:   # sessions without either
        runs.append({"at": s["_t"], "started_at": _epoch(s.get("started_at")), "finished_at": _epoch(s.get("ended_at")),
                     "status": (s.get("end_reason") or "").replace("cron_", "") or None, "_sess": s})
    out = []
    for r in sorted(runs, key=lambda r: r.get("at") or 0, reverse=True)[:limit]:
        o, s = r.pop("_out", None), r.pop("_sess", None)
        if s and not r.get("started_at"):
            r["started_at"] = _epoch(s.get("started_at"))
        if s and not r.get("finished_at"):
            r["finished_at"] = _epoch(s.get("ended_at"))
        st, fin = r.get("started_at"), r.get("finished_at")
        r["duration_s"] = round(fin - st, 1) if st and fin and fin >= st else None
        if o:
            r.update({"output_file": o["file"], "preview": o.get("preview"), "output_status": o.get("status")})
        if s:
            r.update({"session_id": s["id"], "session_title": s.get("title"), "messages": s.get("message_count"),
                      "end_reason": s.get("end_reason"), "cost_usd": s.get("estimated_cost_usd")})
        out.append(r)
    return out
