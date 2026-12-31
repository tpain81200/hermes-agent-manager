"""Update notices, and the button "Update server".

    GET  /api/updates          -> what is behind, whether this server can update itself, and the last update
    POST /api/updates/check    {}                look again now
    POST /api/updates/server   {"confirm": true} update this server
    /api/bootstrap has the same (without `blocked`) as `update`.

Looking: only at the repository this copy was installed from (its git remote `origin`), at most every six hours, and only
while somebody uses the app. For GitHub that is release.json of the branch and the list of releases, asked without any
sign-in, version or name of this server. Another origin is asked with `git fetch`. Settings turns it off.

Updating: refuses unless the folder is a clean git checkout that can simply move forward to what `origin` has. What takes
long (download, new Python packages) happens while the server still runs. Then the server ends normally and hands its own
process to server/update_run.py, which installs, tries the new version, and goes back when it does not start. The process
number stays the same, so systemd (system or user) and launchd see no restart: no root and no service command is needed,
and nothing else, such as the Hermes gateway, is touched."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from . import config, settings
from .fsutil import atomic_write
from .servers import HEADER
from .update_run import drop

log = logging.getLogger("ham.updates")

RAW, API = "https://raw.githubusercontent.com", "https://api.github.com"
CHECK_EVERY, AFTER_ERROR, BY_HAND = 6 * 3600, 1800, 15  # seconds
HEALTH_WAIT = int(os.environ.get("HAM_TEST_UPDATE_WAIT") or 90)  # test-only variable
ACTIVE = ("preparing", "installing", "starting")
TRIAL = "HAM_UPDATE_TRIAL"  # set while update_run.py tries a new version
VERSION_RE = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}")
GITHUB_RE = re.compile(r"(?:https://(?:[^@/]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?")
BY_HAND_TEXT = "By hand, on the server, in the folder of the app: git pull && ./install.sh"

restartable = False  # main() sets it: only then this process may be handed over
_handover: list[str] = []


class Refused(Exception):
    """With a text for the owner."""


def enabled() -> bool:
    return os.environ.get("HAM_UPDATE_CHECK", "1") != "0" and settings.load()["update_check"]


def number(v) -> tuple[int, ...] | None:
    return tuple(map(int, v.split("."))) if isinstance(v, str) and VERSION_RE.fullmatch(v) else None


def newer(a, b) -> bool:
    x, y = number(a), number(b)
    return bool(x and y and x > y)


# --------------------------------------------------------------------------------------------- git

def git(*args, timeout=30, text=True):
    """Never asks anything, never runs a hook."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "false", "SSH_ASKPASS": "false", "LC_ALL": "C"}
    try:
        return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never", *args], cwd=config.APP_DIR, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=text, timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired:
        raise Refused("The place this copy was installed from did not answer in time.") from None
    except OSError:
        raise Refused(f"git is not installed on the server. {BY_HAND_TEXT}") from None


def _out(*args) -> str:
    r = git(*args)
    return r.stdout.strip() if r.returncode == 0 else ""


def is_checkout() -> bool:
    top = _out("rev-parse", "--show-toplevel")
    return bool(top) and Path(top).resolve() == config.APP_DIR.resolve()


def source() -> tuple[str, str]:
    """(address of origin, branch there)."""
    if not is_checkout():
        raise Refused("This copy was not installed with git clone, so it cannot look for updates or update itself.")
    url = _out("remote", "get-url", "origin")
    if not url:
        raise Refused("This copy has no git remote named origin, so it is not known where updates come from.")
    branch = _out("symbolic-ref", "--short", "-q", "HEAD")
    if branch and _out("config", f"branch.{branch}.remote") == "origin":
        merge = _out("config", f"branch.{branch}.merge")
        return url, merge.removeprefix("refs/heads/") or branch
    return url, branch or "main"


def github(url: str) -> str | None:
    m = GITHUB_RE.fullmatch(url)
    return f"{m[1]}/{m[2]}" if m else None


def fetch(branch: str) -> str:
    """The newest commit of *branch* at origin, downloaded."""
    r = git("fetch", "--quiet", "--no-tags", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=180)
    if r.returncode:
        log.warning("git fetch failed: %s", re.sub(r"//[^/@\s]+@", "//", r.stderr.strip())[-400:])
        raise Refused("The newest version could not be downloaded from where this copy was installed (git fetch failed). The server log says why.")
    return _out("rev-parse", "--verify", f"refs/remotes/origin/{branch}^{{commit}}")


def blocked() -> str:
    """Why the button would not work, without asking anybody outside; empty when it would."""
    try:
        if not config.ALLOW_WRITES:
            return "Changes are switched off on this server."
        _, _ = source()
        if not _out("symbolic-ref", "-q", "HEAD"):
            return f"The folder of the app is not on a git branch, so it cannot simply move forward. {BY_HAND_TEXT.replace('git pull', 'git checkout main && git pull')}"
        r = git("status", "--porcelain", "--untracked-files=no")
        if r.returncode:
            return "git cannot read the folder of the app. See git status there."
        changed = [line[3:] for line in r.stdout.splitlines()]
        if changed:
            more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
            return f"Files of the app were changed on the server ({', '.join(changed[:3])}{more}). An update would overwrite that. Undo the changes or put them aside with git stash first."
        if not (os.access(config.APP_DIR, os.W_OK) and os.access(config.APP_DIR / ".git", os.W_OK)):
            return "The server may not write to its own folder, so it cannot update itself."
        if not restartable:
            return f"This server was not started in the usual way, so it cannot restart itself. {BY_HAND_TEXT}"
    except Refused as exc:
        return str(exc)
    return ""


def _release_of(commit: str) -> dict:
    try:
        d = json.loads(_out("show", f"{commit}:release.json"))
        return d if isinstance(d, dict) and number(d.get("version")) else {}
    except ValueError:
        return {}


def plan() -> dict:
    """Checks everything and downloads the new version. Nothing of the running copy is changed."""
    why = blocked()
    if why:
        raise Refused(why)
    _, branch = source()
    old, new = _out("rev-parse", "HEAD"), fetch(branch)
    if not new or old == new or git("merge-base", "--is-ancestor", new, old).returncode == 0:
        on_disk = _release_of("HEAD").get("version")
        if newer(on_disk, config.VERSION):
            raise Refused(f"Version {on_disk} is already in the folder of the app. Only a restart of the server is missing: ./ham restart")
        raise Refused("There is nothing newer to install.")
    if git("merge-base", "--is-ancestor", old, new).returncode:
        raise Refused("The copy on the server has changes of its own (commits that are not in the original), so it cannot simply move forward. Update it by hand with git.")
    to = _release_of(new).get("version")
    if not to:
        raise Refused("The newest version does not say which version it is. Update it by hand.")
    if newer(config.VERSION, to):
        raise Refused(f"The original has an older version ({to}).")
    added = set(_out("diff", "--name-only", "--diff-filter=A", old, new).splitlines())
    clash = sorted(added & set(_out("ls-files", "--others").splitlines()))
    if clash:
        raise Refused(f"A file on the server is in the way of a new one: {clash[0]}. Move it away first.")
    want = git("show", f"{new}:requirements.txt", text=False).stdout
    packages = want != (config.APP_DIR / "requirements.txt").read_bytes()
    if packages and Path(sys.prefix).resolve() != (config.APP_DIR / ".venv").resolve():
        raise Refused("The new version needs other Python packages, and this server runs in a Python environment of your own. Update it by hand.")
    return {"old": old, "new": new, "from": config.VERSION, "to": to, "requirements": want.decode() if packages else None}


def build_venv(requirements: str) -> None:
    """The packages of the new version, next to those in use."""
    app = config.APP_DIR
    for name in (".venv.new", ".venv.old"):
        drop(app / name)
    py, list_file = app / ".venv.new" / "bin" / "python", app / ".venv.new" / "requirements.txt"
    try:
        for i, cmd in enumerate(([sys._base_executable, "-m", "venv", str(app / ".venv.new")],
                                 [str(py), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--only-binary", ":all:", "-r", str(list_file)],
                                 [str(py), "-c", "import aiohttp, cryptography, psutil, yaml"])):
            if i == 1:
                list_file.write_text(requirements, "utf-8")
            r = subprocess.run(cmd, cwd=app, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
            if r.returncode:
                log.warning("preparing the packages failed: %s", r.stderr.strip()[-800:])
                raise Refused("The Python packages of the new version could not be installed. Nothing was changed. The server log says why.")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("preparing the packages failed: %s", exc)
        raise Refused("The Python packages of the new version could not be installed. Nothing was changed.") from None


# --------------------------------------------------------------------------------------------- the last update

def job_path() -> Path:
    return config.DATA_DIR / "update.json"


def job() -> dict | None:
    try:
        d = json.loads(job_path().read_text("utf-8"))
        return d if isinstance(d, dict) and d.get("state") else None
    except (OSError, ValueError):
        return None


def set_job(**kw) -> None:
    d = {**(job() or {}), **kw, "at": time.time()}
    config.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(job_path(), json.dumps(d), mode=0o600)


def settle() -> None:
    """At the start: an update that was cut off (power, a restart in the middle) is not running any more."""
    j = job()
    if j and j["state"] in ACTIVE and not os.environ.get(TRIAL):
        done = j.get("to") == config.VERSION
        set_job(state="done" if done else "failed", step="", error="" if done else "The update was interrupted. The server runs the version it had before.")


def health_url() -> str:
    host = {"0.0.0.0": "127.0.0.1", "": "127.0.0.1", "::": "::1"}.get(config.HOST, config.HOST)
    return f"http://[{host}]:{config.PORT}/healthz" if ":" in host else f"http://{host}:{config.PORT}/healthz"


def _write_handover(p: dict) -> None:
    file = config.DATA_DIR / "update_job.json"
    atomic_write(file, json.dumps({
        "app": str(config.APP_DIR), "old": p["old"], "new": p["new"], "from": p["from"], "to": p["to"], "venv": p["requirements"] is not None,
        "argv": [sys.executable, *sys.orig_argv[1:]], "cwd": os.getcwd(), "health": health_url(), "wait": HEALTH_WAIT, "status": str(job_path())}), mode=0o600)
    _handover[:] = [sys.executable, "-I", str(config.APP_DIR / "server" / "update_run.py"), str(file)]


def hand_over() -> None:
    """The end of main(). After an ordinary stop it does nothing."""
    if not _handover:
        return
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        os.execv(_handover[0], _handover)
    except OSError as exc:
        set_job(state="failed", step="", error=f"The update could not be started ({exc.strerror}). Nothing was changed.")
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


# --------------------------------------------------------------------------------------------- looking for a new version

class Checker:
    def __init__(self, app):
        self.app, self.task, self.updating, self.lock = app, None, None, asyncio.Lock()
        self.path = config.DATA_DIR / "update_check.json"
        try:
            d = json.loads(self.path.read_text("utf-8"))
            self.seen = d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.seen = {}

    async def _github(self, repo: str, branch: str) -> dict | None:
        """None: not readable without a sign-in."""
        async with aiohttp.ClientSession(headers={"User-Agent": config.APP_ID}, timeout=aiohttp.ClientTimeout(total=20), cookie_jar=aiohttp.DummyCookieJar()) as http:
            async with http.get(f"{RAW}/{repo}/{branch}/release.json", allow_redirects=False) as r:
                if r.status == 404:
                    return None
                r.raise_for_status()
                rel = json.loads(await r.content.read(100_000))
            apps = {}
            async with http.get(f"{API}/repos/{repo}/releases", params={"per_page": "30"}, headers={"Accept": "application/vnd.github+json"}, allow_redirects=False) as r:
                if r.status == 200:
                    apps = app_releases(await r.json(), repo)
        return {**_clean(rel), "apps": apps, "changelog": f"https://github.com/{repo}/blob/{branch}/CHANGELOG.md"}

    async def look(self) -> None:
        async with self.lock:
            now = {"checked_at": time.time(), "error": ""}
            try:
                url, branch = await asyncio.to_thread(source)
                repo = github(url)
                found = await self._github(repo, branch) if repo else None
                if found is None:  # not on GitHub, or a private copy: git knows how to get in
                    commit = await asyncio.to_thread(fetch, branch)
                    found = {**_clean(await asyncio.to_thread(_release_of, commit)), "apps": {}, "changelog": ""}
                self.seen = {**found, **now}
            except Refused as exc:
                self.seen = {**self.seen, **now, "error": str(exc)}
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError) as exc:
                log.info("could not look for updates: %s", type(exc).__name__)
                self.seen = {**self.seen, **now, "error": "Could not look for updates. Check the internet connection of the server."}
            config.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(self.path, json.dumps(self.seen), mode=0o600)

    async def _look_and_tell(self) -> None:
        before = self.view(ask=False)
        await self.look()
        after = self.view(ask=False)
        if {**before, "checked_at": 0} != {**after, "checked_at": 0}:
            await self.app["broadcast"](self.app, {"type": "settings"})

    def view(self, ask=True) -> dict:
        on, s = enabled(), self.seen
        age = time.time() - (s.get("checked_at") or 0)
        if ask and on and not 0 <= age < (AFTER_ERROR if s.get("error") else CHECK_EVERY) and (self.task is None or self.task.done()):
            self.task = asyncio.create_task(self._look_and_tell())
        out = {"check": on, "checked_at": s.get("checked_at") if on else None, "error": s.get("error", "") if on else "", "job": job(),
               "server": {"version": config.VERSION, "latest": None, "behind": False, "gateway_restart": False}, "apps": {}, "app_latest": None, "changelog": ""}
        if on:
            latest = s.get("version")
            behind = newer(latest, config.VERSION)
            out["server"] |= {"latest": latest, "behind": behind, "gateway_restart": behind and any(
                newer(v, config.VERSION) and not newer(v, latest) for v in s.get("gateway_restart") or [])}
            out |= {"apps": s.get("apps") or {}, "app_latest": s.get("app"), "changelog": s.get("changelog") or ""}
        return out


def _clean(rel) -> dict:
    if not isinstance(rel, dict) or not number(rel.get("version")):
        raise Refused("The place this copy was installed from does not say what its newest version is.")
    again = rel.get("gateway_restart")
    return {"version": rel["version"], "app": rel["app"] if number(rel.get("app")) else None,
            "gateway_restart": [v for v in again if number(v)] if isinstance(again, list) else []}


def app_releases(rows, repo: str) -> dict:
    """The apps that can be downloaded now: {platform: {version, url}}. The version is the last word of the release's title."""
    out = {}
    for r in rows if isinstance(rows, list) else []:
        m = re.fullmatch(r"(android|linux|macos)-latest", str(r.get("tag_name"))) if isinstance(r, dict) and not r.get("draft") else None
        version = str(r.get("name")).split(" ")[-1] if m else None
        url = next((str(a.get("browser_download_url")) for a in r.get("assets") or [] if isinstance(a, dict)), "") if m else ""
        if m and number(version) and url.lower().startswith(f"https://github.com/{repo}/releases/download/".lower()):
            out[m[1]] = {"version": version, "url": url}
    return out


# --------------------------------------------------------------------------------------------- routes

def _owner(change: bool):
    def deco(fn):
        async def wrapper(request):
            if HEADER in request.headers:  # another server passes requests on for agents only
                return web.json_response({"error": "only for the owner"}, status=403)
            if change:
                if not config.ALLOW_WRITES:
                    return web.json_response({"error": "changes are disabled on this deployment"}, status=403)
                try:
                    body = await request.json()
                except (ValueError, UnicodeDecodeError):
                    body = None
                if not isinstance(body, dict):
                    return web.json_response({"error": "JSON object expected"}, status=400)
                request["body"] = body
            return await fn(request)
        return wrapper
    return deco


async def _full(c: Checker):
    return web.json_response({**c.view(), "blocked": await asyncio.to_thread(blocked)})


@_owner(False)
async def get_updates(request):
    return await _full(request.app["updates"])


@_owner(True)
async def post_check(request):
    c: Checker = request.app["updates"]
    if not enabled():
        return web.json_response({"error": "Looking for updates is turned off."}, status=409)
    if not 0 <= time.time() - (c.seen.get("checked_at") or 0) < BY_HAND:
        await c.look()
        await request.app["broadcast"](request.app, {"type": "settings"})
    return await _full(c)


@_owner(True)
async def post_server(request):
    c: Checker = request.app["updates"]
    if request["body"].get("confirm") is not True:
        return web.json_response({"error": "confirm is needed"}, status=400)
    if c.updating or (job() or {}).get("state") in ACTIVE:
        return web.json_response({"error": "An update is already running."}, status=409)
    c.updating = True
    try:
        p = await asyncio.to_thread(plan)
        await asyncio.to_thread(set_job, state="preparing", step="Getting ready", error="", **{k: p[k] for k in ("from", "to")})
    except Refused as exc:
        c.updating = None
        return web.json_response({"error": str(exc)}, status=409)
    except BaseException:
        c.updating = None
        raise
    log.info("updating from %s to %s", p["from"], p["to"])
    c.updating = asyncio.create_task(_update(c, p))
    return await _full(c)


async def _update(c: Checker, p: dict) -> None:
    try:
        if p["requirements"] is not None:
            set_job(step="Installing the Python packages of the new version")
            await asyncio.to_thread(build_venv, p["requirements"])
        _write_handover(p)
        await asyncio.sleep(0.5)  # the answer to the tap gets out first
        os.kill(os.getpid(), signal.SIGTERM)  # an ordinary end; main() then calls hand_over()
    except (Refused, OSError) as exc:
        log.warning("update stopped: %s", exc)
        set_job(state="failed", step="", error=str(exc))
        c.updating = None


async def _with_parent() -> None:
    """While it is only tried, a new version does not outlive the program that tries it."""
    parent = os.getppid()
    while os.getppid() == parent:
        await asyncio.sleep(2)
    os.kill(os.getpid(), signal.SIGTERM)


async def _start(app):
    await asyncio.to_thread(settle)
    if os.environ.get(TRIAL):
        app["updates_parent"] = asyncio.create_task(_with_parent())


async def _stop(app):
    c = app["updates"]
    for t in (c.task, app.get("updates_parent")):
        if t:
            t.cancel()


def register(app: web.Application) -> None:
    app["updates"], app["updates_parent"] = Checker(app), None
    app.router.add_get("/api/updates", get_updates)
    app.router.add_post("/api/updates/check", post_check)
    app.router.add_post("/api/updates/server", post_server)
    app.on_startup.append(_start)
    app.on_cleanup.append(_stop)
