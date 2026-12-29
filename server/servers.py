"""Several servers as one (docs/API.md, section 9).

The owner adds other Hermes Agent Manager servers in Settings. Their agents then appear next to the ones of this server.
Clients keep talking to this server only; it passes a request on when it names an agent of another server:

    "jarvis"              an agent of this server
    "s1a2b3c4d~jarvis"    the same name on the added server s1a2b3c4d   (`~` cannot occur in a Hermes profile name)

What keeps this safe:
  * The sign-in of a server (token, and cookies of a page in front of it) is in data/secrets/server_<id>.json, mode 600. No
    route returns it. It is only ever put on requests to the one address it was made for: `Remote` builds every address
    from its own base, redirects are never followed, and only https is accepted (http on this computer itself).
  * Which server gets a request is decided by the `profile` in it alone. Names in answers get the prefix of the server
    that sent them, so a server cannot speak for another one.
  * Only the paths in PASS are passed on; sign-in, password, device and server routes never are.
  * Answers are data: JSON, pictures or sound. A web page from another server is never delivered under this address.
  * The checks of this server (Host, Origin, X-HAM-Request, cookie or token) run before any of this. The other server sees
    an ordinary signed-in app and does its own checks. Requests carry X-HAM-Server, and a server never passes those on:
    two servers that added each other do not go round in circles.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import time
from html.parser import HTMLParser
from http.cookies import CookieError, SimpleCookie
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp import WSMsgType, web
from yarl import URL

from . import config, documents, redact, settings
from .fsutil import atomic_write

log = logging.getLogger("ham.servers")

HEADER = "X-HAM-Server"
REF_RE = settings.REF_RE
MAX_SERVERS = 20
MAX_JSON = 64 * 1024 * 1024
MERGE_WAIT_S = 6.0
ATTEMPT_S = 600
PASS = ("/api/hermes/", "/api/chat/", "/api/live/", "/api/media/", "/api/voice/", "/api/cron/", "/api/caps/", "/api/manage/",
        "/api/agents/", "/api/owner-input/")
CHANGES = ("/api/cron/", "/api/caps/", "/api/manage/", "/api/agents/", "/api/hermes/", "/api/settings")
MERGED = {"/api/bootstrap", "/api/status", "/api/hermes/sessions", "/api/owner-input", "/api/manage/profiles", "/api/manage/cron",
          "/api/cron/jobs", "/api/settings"}
SAFE_TYPES = re.compile(r"^(audio/[a-z0-9.+-]+|image/(png|jpeg|gif|webp)|application/octet-stream)$")
KEEP_HEADERS = ("Content-Type", "Content-Range", "Accept-Ranges", "Cache-Control", "X-Sample-Rate", "X-Voice-Engine")
OPS_ANSWERED = ("ack", "watch", "event", "rows", "voice", "pong")
VOICE_FILE = "/api/voice/file/"


class ServerError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def split_ref(value) -> tuple[str, str] | None:
    m = REF_RE.match(value) if isinstance(value, str) else None
    return (m[1], m[2]) if m else None


def parse_address(typed) -> str:
    """The base address of a server, or ServerError in words for the owner."""
    s = str(typed or "").strip()
    if "://" not in s:
        s = "https://" + s
    try:
        u = urlsplit(s)
        port = u.port
    except ValueError:
        raise ServerError("That is not a valid address.", 400) from None
    host = (u.hostname or "").lower()
    if u.scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9.-]{1,253}|[0-9a-f:]{2,45}", host) or "@" in u.netloc:
        raise ServerError("That is not a valid address.", 400)
    here = host in ("localhost", "::1") or re.fullmatch(r"127\.\d+\.\d+\.\d+", host)
    if u.scheme == "http" and not here:
        raise ServerError("Use the https:// address of that server. Over http:// its sign-in could be read on the way.", 400)
    name = f"[{host}]" if ":" in host else host
    return f"{u.scheme}://{name}" + (f":{port}" if port and port != {"http": 80, "https": 443}[u.scheme] else "")


# --------------------------------------------------------------------------------------------- the page in front

class _Forms(HTMLParser):
    def __init__(self):
        super().__init__()
        self.forms, self.form, self.label, self.text_of = [], None, None, None

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self.form = {"method": a.get("method", "get").lower(), "action": a.get("action", ""), "inputs": [], "labels": {}, "error": "", "title": ""}
            self.forms.append(self.form)
        elif self.form is not None:
            if tag == "input":
                self.form["inputs"].append(a)
            elif tag == "label":
                self.text_of = ("labels", a.get("for", ""))
            elif tag in ("h1", "h2"):
                self.text_of = ("title", None)
            elif a.get("role") == "alert" or {"err", "error"} & set(a.get("class", "").split()):
                self.text_of = ("error", None)

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        if tag in ("label", "h1", "h2", "p", "div", "span"):
            self.text_of = None

    def handle_data(self, data):
        if self.form is not None and self.text_of:
            kind, key = self.text_of
            if kind == "labels":
                self.form["labels"][key] = " ".join((self.form["labels"].get(key, "") + " " + data).split())[:120]
            else:
                self.form[kind] = " ".join((self.form[kind] + " " + data).split())[:200]


def read_form(page: str, source: str) -> dict | None:
    """The form that asks for one code and goes back to the same address (the same rules as app/lib/core/gate.dart)."""
    p = _Forms()
    with contextlib.suppress(Exception):
        p.feed(source)
    for f in p.forms:
        action = urljoin(page, f["action"])
        if f["method"] != "post" or urlsplit(action)[:2] != urlsplit(page)[:2]:
            continue
        skip = ("submit", "button", "image", "reset", "checkbox", "radio")
        named = [i for i in f["inputs"] if i.get("name") and i.get("type", "text").lower() not in skip]
        hidden = {i["name"]: i.get("value", "") for i in named if i.get("type", "").lower() == "hidden"}
        ask = [i for i in named if i.get("type", "").lower() != "hidden"]
        if len(ask) == 1:
            digits = ask[0].get("maxlength", "")
            return {"action": action, "hidden": hidden, "field": ask[0]["name"], "title": f["title"], "error": f["error"],
                    "label": f["labels"].get(ask[0].get("id", ""), ""), "digits": int(digits) if digits.isdigit() else None}
    return None


# --------------------------------------------------------------------------------------------- one server

class Remote:
    """One added server. The only place that knows its sign-in, and the only place that sends it."""

    def __init__(self, sid: str, url: str, name: str = "", token: str = "", cookies: dict | None = None):
        self.id, self.url, self.name, self.token = sid, url, name, token
        self.cookies: dict[str, list] = dict(cookies or {})  # name -> [value, until]
        self.state, self.error = "connecting", ""  # online | offline | sign_in | connecting
        self.boot: dict = {}
        self.owner: dict = {}
        self.last: dict[str, dict] = {}  # last good answer of a merged route
        self.news_at = 0.0
        self.session: aiohttp.ClientSession | None = None
        self.task: asyncio.Task | None = None
        self.retry = asyncio.Event()
        self.on_cookies = None  # called when the page in front renewed its cookie

    @property
    def online(self) -> bool:
        return self.state == "online"

    @property
    def hermes(self) -> bool:
        return self.online and bool((self.boot.get("bridge") or {}).get("connected"))

    def ref(self, profile: str) -> str:
        return f"{self.id}~{profile}"

    def http(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), headers={"User-Agent": "Hermes Agent Manager"})
        return self.session

    def headers(self) -> dict:
        now = time.time()
        self.cookies = {k: v for k, v in self.cookies.items() if v[1] > now}
        out = {HEADER: "1"}
        if self.token:
            out["Authorization"] = f"Bearer {self.token}"
        if self.cookies:
            out["Cookie"] = "; ".join(f"{k}={v[0]}" for k, v in self.cookies.items())
        return out

    def address(self, path: str) -> URL:
        """*path* on this server. Whatever it contains, it cannot lead to another host."""
        if not path.startswith("/") or path.startswith("//"):
            raise ServerError("bad path", 400)
        return URL(self.url, encoded=True).join(URL(path, encoded=True))

    def take_cookies(self, resp) -> bool:
        changed = False
        for line in resp.headers.getall("Set-Cookie", []):
            jar = SimpleCookie()
            try:
                jar.load(line)
            except CookieError:
                continue
            for k, m in jar.items():
                if k == "ham_login" or not re.fullmatch(r"[\x21\x23-\x3a\x3c-\x7e]{1,4096}", m.coded_value or ""):
                    continue
                age = m["max-age"]
                until = time.time() + (int(age) if str(age).lstrip("-").isdigit() else 30 * 86400)
                if until <= time.time():
                    changed |= self.cookies.pop(k, None) is not None
                elif len(self.cookies) < 30 or k in self.cookies:
                    changed |= self.cookies.get(k, [None])[0] != m.coded_value
                    self.cookies[k] = [m.coded_value, until]
        return changed

    @contextlib.asynccontextmanager
    async def request(self, method: str, path: str, *, params=None, data=None, ctype: str | None = None, headers=None, timeout: float = 30):
        """One request with this server's sign-in. ServerError when it cannot be reached."""
        h = {**(headers or {}), **self.headers()}
        if ctype:
            h["Content-Type"] = ctype
        url = self.address(path)
        if params:
            url = url.with_query(params)
        limit = aiohttp.ClientTimeout(total=None, sock_connect=12, sock_read=timeout)
        try:
            async with self.http().request(method, url, data=data, headers=h, allow_redirects=False, timeout=limit) as resp:
                if self.take_cookies(resp) and self.on_cookies:
                    self.on_cookies(self)
                yield resp
        except aiohttp.ClientConnectorCertificateError:
            raise ServerError(f"The certificate of {self.name or self.url} is not trusted.") from None
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
            raise ServerError(f"{self.name or 'That server'} cannot be reached.") from None

    def in_front(self, resp) -> bool:
        """Not the server itself answered, but a login page in front of it."""
        return resp.status in (301, 302, 303, 307, 308) or \
            (resp.status in (200, 401, 403) and resp.content_type == "text/html")

    async def json(self, method: str, path: str, *, params=None, body=None, timeout: float = 30) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        async with self.request(method, path, params=params, data=data, ctype="application/json" if data is not None else None, timeout=timeout) as r:
            if self.in_front(r):
                raise NeedsCode(self)
            raw = await r.content.read(MAX_JSON + 1)
            while len(raw) <= MAX_JSON and (more := await r.content.read(MAX_JSON + 1 - len(raw))):
                raw += more
            if len(raw) > MAX_JSON:
                raise ServerError("The answer of that server is too large.")
            try:
                out = json.loads(raw)
            except ValueError:
                out = None
            if not isinstance(out, dict):
                raise ServerError("That address does not look like a Hermes Agent Manager server.")
            return r.status, out

    async def get(self, path: str, params=None, timeout: float = MERGE_WAIT_S) -> dict:
        async with asyncio.timeout(timeout):
            status, out = await self.json("GET", path, params=params, timeout=timeout)
        if status == 401:
            raise SignInAgain(self)
        if status != 200:
            raise ServerError(str(out.get("error") or f"{self.name} answered with an error ({status})."))
        return out

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.session is not None:
            await self.session.close()


class SignInAgain(ServerError):
    def __init__(self, r: Remote):
        super().__init__(f"The sign-in to {r.name or 'that server'} has ended. Sign in again in Settings, Servers.")


class NeedsCode(SignInAgain):
    pass


# --------------------------------------------------------------------------------------------- names in answers

def prefix(value, r: Remote):
    """Every agent and voice clip named in an answer gets the mark of the server that sent it."""
    if isinstance(value, list):
        return [prefix(v, r) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if k == "profile" and isinstance(v, str):
            out[k] = r.ref(v)
        elif k == "voice" and isinstance(v, dict) and isinstance(v.get("id"), str):
            out[k] = {**v, "id": r.ref(v["id"])}
        else:
            out[k] = prefix(v, r)
    return out


def _rows(value) -> list[dict]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _map(value) -> dict:
    return value if isinstance(value, dict) else {}


def _good(profile) -> bool:
    return isinstance(profile, str) and bool(config.PROFILE_RE.match(profile))


# --------------------------------------------------------------------------------------------- all of them

class Hub:
    def __init__(self, app):
        self.app = app
        self.remotes: dict[str, Remote] = {}
        self.attempts: dict[str, dict] = {}
        self.instance = ""
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ storage

    @staticmethod
    def _path():
        return config.DATA_DIR / "servers.json"

    @staticmethod
    def _secret(sid: str):
        return config.DATA_DIR / "secrets" / f"server_{sid}.json"

    def load(self) -> None:
        p = config.DATA_DIR / "instance_id"
        try:
            self.instance = p.read_text("utf-8").strip()
        except OSError:
            self.instance = ""
        if not self.instance:
            self.instance = secrets.token_hex(16)
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic_write(p, self.instance + "\n", mode=0o600)
        try:
            rows = json.loads(self._path().read_text("utf-8"))
        except (OSError, ValueError):
            rows = []
        for row in _rows(rows):
            sid, url = row.get("id"), row.get("url")
            if not REF_RE.match(f"{sid}~x") or not isinstance(url, str):
                continue
            try:
                kept = json.loads(self._secret(sid).read_text("utf-8"))
            except (OSError, ValueError):
                kept = {}
            if kept.get("url") != url:  # a sign-in belongs to one address
                kept = {}
            self.remotes[sid] = self._known(Remote(sid, url, str(row.get("name") or sid), str(kept.get("token") or ""), _map(kept.get("cookies"))))

    @staticmethod
    def _known(r: Remote) -> Remote:
        for value in (r.token, *(c[0] for c in r.cookies.values())):
            if value:
                redact.register_secret(value)
        return r

    def _save_list(self) -> None:
        atomic_write(self._path(), json.dumps([{"id": r.id, "url": r.url, "name": r.name} for r in self.remotes.values()], indent=1), mode=0o600)

    def _save_secret(self, r: Remote) -> None:
        p = self._secret(r.id)
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(p, json.dumps({"url": r.url, "token": r.token, "cookies": r.cookies}), mode=0o600)
        self._known(r)

    # ------------------------------------------------------------------ what clients see

    def view(self) -> list[dict]:
        return [{"id": r.id, "name": r.name, "url": r.url, "state": r.state, "error": r.error, "hermes": r.hermes,
                 "agents": len(_rows(r.boot.get("agents")))} for r in self.remotes.values()]

    def labels(self) -> dict[str, str]:
        """How each agent of another server is called here. A name that exists twice gets the name of its server."""
        chosen = settings.load()["agents"]
        names = {r.ref(p["id"]): (r, chosen.get(r.ref(p["id"]), {}).get("label") or str(p.get("label") or p["id"]))
                 for r in self.remotes.values() for p in _rows(r.boot.get("profiles")) if _good(p.get("id"))}
        count: dict[str, int] = {}
        for label in [*config.PROFILE_LABELS.values(), *(n for _, n in names.values())]:
            count[label.casefold()] = count.get(label.casefold(), 0) + 1
        return {ref: f"{n} ({r.name})" if count[n.casefold()] > 1 else n for ref, (r, n) in names.items()}

    def push(self, msg: dict) -> None:
        """To the owner's own clients, not to servers that added this one."""
        asyncio.create_task(self.app["broadcast"](self.app, msg, own=True))

    # ------------------------------------------------------------------ the standing connection

    def start(self) -> None:
        self.load()
        for r in self.remotes.values():
            r.on_cookies = self._save_secret
            r.task = asyncio.create_task(self._stay(r), name=f"server-{r.id}")

    async def stop(self) -> None:
        await asyncio.gather(*(r.close() for r in [*self.remotes.values(), *(a["remote"] for a in self.attempts.values())]))

    def set_state(self, r: Remote, state: str, error: str = "") -> None:
        if (r.state, r.error) != (state, error):
            if r.state != state:
                log.info("server %s: %s", r.id, state)
            r.state, r.error = state, error
            self.push({"type": "servers", "servers": self.view()})
            self.push({"type": "settings"})

    def failed(self, r: Remote, exc: Exception) -> None:
        if isinstance(exc, SignInAgain):
            self.set_state(r, "sign_in", "It asks for a code again." if isinstance(exc, NeedsCode) else "The sign-in has ended.")
            r.retry.set()

    async def _stay(self, r: Remote) -> None:
        """Keeps one connection per server: it tells whether the server is there, and brings its news."""
        wait = 2.0
        while True:
            r.retry.clear()
            try:
                await self._load(r)
                async with r.http().ws_connect(r.address("/ws"), headers=r.headers(), heartbeat=30, max_msg_size=MAX_JSON,
                                               timeout=aiohttp.ClientWSTimeout(ws_close=5)) as ws:
                    self.set_state(r, "online")
                    self.push({"type": "sessions_changed"})
                    wait = 2.0
                    async for m in ws:
                        if m.type == WSMsgType.TEXT:
                            with contextlib.suppress(ValueError):
                                await self._heard(r, json.loads(m.data))
                    if ws.close_code == 4401:
                        raise SignInAgain(r)
                self.set_state(r, "offline", "The connection was lost.")
            except SignInAgain as exc:
                self.failed(r, exc)
                wait = 600.0  # nothing changes until the owner signs in again
            except ServerError as exc:
                self.set_state(r, "offline", str(exc))
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError):
                self.set_state(r, "offline", "It cannot be reached.")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one odd server must not end this
                log.exception("server %s", r.id)
                self.set_state(r, "offline", "It answered with something unexpected.")
            r.retry.clear()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(r.retry.wait(), wait)
            wait = min(wait * 2, 60.0) if wait < 600 else wait

    async def _load(self, r: Remote) -> None:
        r.boot = await r.get("/api/bootstrap", timeout=15)
        try:
            r.owner = await r.get("/api/owner-input")
            await self._missed(r)
        except SignInAgain:
            raise
        except (ServerError, asyncio.TimeoutError):
            pass  # an older server

    async def _missed(self, r: Remote) -> None:
        out = await r.get("/api/news", {"after": str(r.news_at or time.time())})
        for n in _rows(out.get("news"))[-10:] if r.news_at else []:
            await self._news(r, n)
        r.news_at = r.news_at or float(out.get("now") or 0)

    async def _news(self, r: Remote, n: dict) -> None:
        p, sid = n.get("profile"), n.get("session_id")
        if not _good(p) or n.get("kind") not in ("reply", "waiting", "job", "job_failed"):
            return
        with contextlib.suppress(TypeError, ValueError):
            r.news_at = max(r.news_at, float(n.get("at") or 0))
        ref = r.ref(p)
        page = str(n.get("page") or "")
        own = re.fullmatch(rf"(chats|cron/job)/{re.escape(p)}/([A-Za-z0-9_.%-]{{1,300}})", page)
        label = self.labels().get(ref, p)
        title = str(n.get("title") or "")[:200]
        was = str(n.get("label") or "")
        if was and title.startswith(was):
            title = label + title[len(was):]
        await self.app["news"].publish({
            "kind": n["kind"], "profile": ref, "session_id": sid if isinstance(sid, str) else "", "label": label, "title": title,
            "text": str(n.get("text") or "")[:200], "picture": str(n.get("picture") or "")[:40], "page": f"{own[1]}/{ref}/{own[2]}" if own else f"chats/{ref}",
            "tag": f"{r.id}~{str(n.get('tag') or '')[:300]}"}, own=True)

    async def _heard(self, r: Remote, msg) -> None:
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind == "news":
            await self._news(r, _map(msg.get("notice")))
        elif kind == "notice":
            n = prefix(_map(msg.get("notice")), r)
            if split_ref(n.get("profile")):
                await self.app["followup"].pass_on({**n, "label": self.labels().get(n["profile"], n["profile"])})
        elif kind in ("gateway", "routes", "settings"):
            r.boot = await r.get("/api/bootstrap", timeout=15)
            self.push({"type": "settings"})
        elif kind == "sessions_changed":
            self.push({"type": "sessions_changed"})
        elif kind == "read":
            if _good(msg.get("profile")) and isinstance(msg.get("at"), (int, float)):
                self.push({"type": "read", "profile": r.ref(msg["profile"]), "at": msg["at"]})
        elif kind == "owner_input":
            r.owner = msg
            self.push({"type": "owner_input", **self.owner(self.app["owner_input"].snapshot())})

    # ------------------------------------------------------------------ adding, signing in, removing

    async def begin(self, url: str, sid: str | None = None) -> dict:
        for k in [k for k, a in self.attempts.items() if a["at"] < time.time() - ATTEMPT_S] + list(self.attempts)[:-4]:
            await self.attempts.pop(k)["remote"].close()
        known = self.remotes.get(sid or "")
        if sid and not known:
            raise ServerError("unknown server", 404)
        url = known.url if known else parse_address(url)
        if not known:
            if any(r.url == url for r in self.remotes.values()):
                raise ServerError("This server is already in the list.", 409)
            if len(self.remotes) >= MAX_SERVERS:
                raise ServerError(f"{MAX_SERVERS} servers at most.", 409)
        r = Remote(known.id if known else "s" + secrets.token_hex(4), url, known.name if known else "",
                   cookies=known.cookies if known else None)
        aid = secrets.token_urlsafe(16)
        self.attempts[aid] = {"remote": r, "at": time.time(), "again": bool(known), "form": None}
        return await self._step(aid)

    def _attempt(self, aid) -> dict:
        a = self.attempts.get(aid) if isinstance(aid, str) else None
        if not a or a["at"] < time.time() - ATTEMPT_S:
            raise ServerError("That took too long. Start again.", 410)
        return a

    async def _step(self, aid: str, error: str = "") -> dict:
        """What the owner has to give next: a code, a password, or nothing more."""
        a = self.attempts[aid]
        r = a["remote"]
        out = {"attempt": aid, "url": r.url, "name": r.name or urlsplit(r.url).hostname}
        try:
            status, hello = await r.json("GET", "/healthz", timeout=15)
            ours = status == 200 and hello.get("app") == config.APP_ID
            signed, login = (0, {}) if not ours else await r.json("GET", "/api/login", timeout=15)
        except NeedsCode:
            a["form"] = await self._form(r)
            return {**out, "step": "code", "error": error, **{k: a["form"][k] for k in ("title", "label", "digits")}}
        if status == 421:
            raise ServerError("That server does not know this address yet. Add it there in Settings, Server.")
        if status != 200 or hello.get("app") != config.APP_ID:
            raise ServerError("That address does not look like a Hermes Agent Manager server.")
        if signed != 200:
            raise ServerError(str(login.get("error") or f"That server answered with an error ({signed})."))
        # A server can count the page in front of it as the whole sign-in; then it wants no password.
        step = "ready" if login.get("signed_in") is True else "password"
        if step == "password" and login.get("setup_needed"):
            raise ServerError("No password has been set on that server yet. Finish its setup first.")
        return {**out, "step": step, "name": r.name or str(login.get("name") or "")[:40] or out["name"], "error": error}

    async def _form(self, r: Remote) -> dict:
        page = "/api/login"
        for _ in range(3):
            async with r.request("GET", page, timeout=15) as resp:
                if resp.status in (301, 302, 303, 307, 308):
                    to = urljoin(r.url + page, resp.headers.get("Location", ""))
                    if urlsplit(to)[:2] != urlsplit(r.url)[:2]:
                        break
                    page = to[len(r.url):] or "/"
                    continue
                form = read_form(r.url + page, (await resp.content.read(300_000)).decode("utf-8", "replace"))
                if form:
                    return form
            break
        raise ServerError("A page in front of that server asks for something that cannot be filled in here. See docs/CONNECT.md.")

    async def code(self, aid, code) -> dict:
        a = self._attempt(aid)
        r, form = a["remote"], a["form"]
        if not form or not isinstance(code, str) or not 0 < len(code.strip()) <= 200:
            raise ServerError("Enter the code.", 400)
        data = aiohttp.FormData({**form["hidden"], form["field"]: code.strip()})
        async with r.request("POST", form["action"][len(r.url):], data=data, headers={"Origin": r.url}, timeout=20) as resp:
            again = None
            if resp.content_type == "text/html":
                again = read_form(form["action"], (await resp.content.read(300_000)).decode("utf-8", "replace"))
            if again:
                a["form"] = again
                return {"attempt": aid, "url": r.url, "name": r.name, "step": "code", "title": again["title"], "label": again["label"],
                        "digits": again["digits"], "error": again["error"] or "That code did not work."}
            if resp.status >= 400:
                raise ServerError(f"The page answered with an error ({resp.status}).")
        a["form"] = None
        return await self._step(aid)

    async def finish(self, aid, password, name) -> Remote:
        a = self._attempt(aid)
        r = a["remote"]
        status, out = await r.json("POST", "/api/token", body={"password": password if isinstance(password, str) else "",
                                                               "client": f"Server {settings.load()['name']}"[:60]}, timeout=30)
        if status != 200 or not isinstance(out.get("token"), str) or not out["token"]:
            raise ServerError(str(out.get("error") or "The sign-in did not work."), 403 if status == 403 else 502)
        r.token = out["token"]
        boot = await r.get("/api/bootstrap", timeout=20)
        mine = boot.get("instance")
        if mine and (mine == self.instance or any(o.boot.get("instance") == mine and o.id != r.id for o in self.remotes.values())):
            with contextlib.suppress(ServerError):
                await r.json("POST", "/api/logout", body={}, timeout=5)
            raise ServerError("That is this server itself." if mine == self.instance else "This server is already in the list, under another address.", 409)
        async with self._lock:
            old = self.remotes.get(r.id)
            if a["again"] and not old:
                raise ServerError("unknown server", 404)
            wanted = " ".join("".join(c for c in str(name or "") if c.isprintable()).split())[:40]
            r.name = old.name if old else self._free_name(wanted or str(boot.get("name") or "")[:40] or urlsplit(r.url).hostname)
            if old:
                r.news_at = old.news_at
                await old.close()
            self.remotes[r.id], r.boot = r, boot
            self._save_secret(r)
            self._save_list()
            del self.attempts[aid]
            r.on_cookies = self._save_secret
            r.task = asyncio.create_task(self._stay(r), name=f"server-{r.id}")
        log.info("server %s %s", r.id, "signed in again" if a["again"] else "added")
        return r

    def _free_name(self, name: str, but: str = "") -> str:
        taken = {r.name.casefold() for r in self.remotes.values() if r.id != but}
        n, out = 2, name
        while out.casefold() in taken:
            out, n = f"{name} {n}", n + 1
        return out

    def rename(self, sid, name) -> None:
        r = self.remotes.get(sid)
        name = " ".join("".join(c for c in str(name or "") if c.isprintable()).split())[:40]
        if not r or not name:
            raise ServerError("Enter a name.", 400)
        r.name = self._free_name(name, sid)
        self._save_list()

    async def remove(self, sid) -> None:
        async with self._lock:
            r = self.remotes.pop(sid, None) if isinstance(sid, str) else None
            if not r:
                raise ServerError("unknown server", 404)
            self._save_list()
            self._secret(sid).unlink(missing_ok=True)
        if r.token:
            with contextlib.suppress(ServerError, asyncio.TimeoutError):
                async with asyncio.timeout(6):
                    await r.json("POST", "/api/logout", body={}, timeout=5)
        await r.close()
        settings.forget_server(sid)
        for conn in list(self.app["browsers"]):
            if link := conn.links.pop(sid, None):
                await link.close()
        log.info("server %s removed", sid)

    # ------------------------------------------------------------------ passing requests on

    async def remote(self, sid: str) -> Remote:
        r = self.remotes.get(sid)
        if not r:
            raise ServerError("This server was removed.", 404)
        if r.state == "sign_in":
            raise ServerError(str(SignInAgain(r)))
        return r

    async def pass_on(self, request: web.Request, sid: str, body: dict | None, raw: bytes | None) -> web.StreamResponse:
        r = await self.remote(sid)
        path = request.rel_url.raw_path
        if path.startswith(VOICE_FILE):
            path = VOICE_FILE + split_ref(request.match_info.get("vid", ""))[1]
        params = [(k, (split_ref(v) or (0, v))[1] if k == "profile" else v) for k, v in request.query.items()]
        ctype = "application/json" if body is not None else request.headers.get("Content-Type")
        data = json.dumps(body).encode() if body is not None else raw
        headers = {k: request.headers[k] for k in ("Range", "Accept") if k in request.headers}
        async with r.request(request.method, path, params=params or None, data=data, ctype=ctype if data is not None else None,
                             headers=headers, timeout=180) as resp:
            kind = resp.content_type
            if r.in_front(resp):
                self.failed(r, NeedsCode(r))
                raise NeedsCode(r)
            if resp.status == 401:  # to the client a 401 would mean: signed out of this server here
                self.failed(r, SignInAgain(r))
                raise SignInAgain(r)
            if kind == "application/json":
                raw = await resp.read()
                try:
                    out = json.loads(raw)
                except ValueError:
                    raise ServerError(f"{r.name} answered with something unexpected.") from None
                return web.json_response(redact.mask_live_tree(self._named(path, prefix(out, r), r)), status=resp.status if resp.status != 421 else 502)
            if not SAFE_TYPES.match(kind) or resp.status not in (200, 206, 416):
                raise ServerError(f"{r.name} answered with something unexpected ({resp.status}).")
            out = web.StreamResponse(status=resp.status, headers={k: resp.headers[k] for k in KEEP_HEADERS if k in resp.headers})
            if "Content-Length" in resp.headers and "Content-Encoding" not in resp.headers:
                out.content_length = int(resp.headers["Content-Length"])
            await out.prepare(request)
            with contextlib.suppress(ConnectionError):  # the listener stopped, or the other side broke off
                async for chunk in resp.content.iter_any():
                    await out.write(chunk)
                await out.write_eof()
            return out

    def _named(self, path: str, out, r: Remote):
        if path == "/api/voice/list" and isinstance(out, dict):
            for k, v in out.items():
                if isinstance(v, list):
                    out[k] = [{**x, "id": r.ref(x["id"])} if isinstance(x, dict) and isinstance(x.get("id"), str) else x for x in v]
        return out

    # ------------------------------------------------------------------ one list out of many

    async def ask_all(self, path: str, params=None) -> list[tuple[Remote, dict]]:
        """The answers of the servers that are there. A slow or broken one is left out, or its last answer is used."""
        async def one(r: Remote):
            if r.online:
                try:
                    r.last[path] = await r.get(path, params)
                except (ServerError, asyncio.TimeoutError) as exc:
                    self.failed(r, exc)
            return r, r.last.get(path)
        got = await asyncio.gather(*(one(r) for r in list(self.remotes.values())))
        return [(r, out) for r, out in got if out]

    def _sorted(self, rows: list[dict]) -> list[dict]:
        order = settings.load()["order"]
        return sorted(rows, key=lambda a: order.index(a["id"]) if a["id"] in order else len(order))

    def bootstrap(self, out: dict) -> dict:
        chosen, labels = settings.load()["agents"], self.labels()
        for r in self.remotes.values():
            about = {"server": {"id": r.id, "name": r.name}, "up": r.hermes}
            hidden = {p["id"] for p in _rows(r.boot.get("profiles")) if _good(p.get("id")) and chosen.get(r.ref(p["id"]), {}).get("hidden")}
            for a in _rows(r.boot.get("agents")):
                if _good(a.get("id")) and a["id"] not in hidden:
                    out["agents"].append({**prefix(a, r), "id": r.ref(a["id"]), "label": labels.get(r.ref(a["id"]), a["id"]), **about})
            for p in _rows(r.boot.get("profiles")):
                if _good(p.get("id")):
                    out["profiles"].append({**p, "id": r.ref(p["id"]), "label": labels.get(r.ref(p["id"]), p["id"]),
                                            "agent": bool(p.get("agent")) and p["id"] not in hidden, **about})
            out["platforms"] = {**{str(k): str(v) for k, v in _map(r.boot.get("platforms")).items()}, **out["platforms"]}
        out["agents"], out["profiles"] = self._sorted(out["agents"]), self._sorted(out["profiles"])
        out["servers"] = self.view()
        return out

    async def status(self, out: dict) -> dict:
        chat = out["gateway"].setdefault("chat", {}) if isinstance(out.get("gateway"), dict) else {}
        for r, s in await self.ask_all("/api/status"):
            if not r.online:
                continue
            for k, v in _map(s.get("watches")).items():
                out["watches"][r.ref(str(k))] = v
            for k, v in _map(_map(s.get("gateway")).get("chat")).items():
                chat[r.ref(str(k))] = v
        for r in self.remotes.values():
            if not r.hermes:
                for p in _rows(r.boot.get("profiles")):
                    chat[r.ref(str(p.get("id")))] = {"platform": r.name, "state": "offline", "at": ""}
        out["servers"] = self.view()
        return out

    async def sessions(self, out: dict, params) -> dict:
        for r, s in await self.ask_all("/api/hermes/sessions", params):
            out["sessions"] += prefix(_rows(s.get("sessions")), r)
            out["pinned"].update({r.ref(str(k)): v for k, v in _map(s.get("pinned")).items()})
        out["sessions"].sort(key=lambda x: x.get("last_at") if isinstance(x.get("last_at"), (int, float)) else 0, reverse=True)
        return out

    def owner(self, out: dict) -> dict:
        labels = self.labels()
        out = {**out, "pending": list(out.get("pending") or []), "recent": list(out.get("recent") or [])}
        now = out.get("now") or time.time()
        for r in self.remotes.values():
            if not r.online:
                continue
            theirs = r.owner.get("now")
            skew = now - theirs if isinstance(theirs, (int, float)) and abs(now - theirs) > 60 else 0  # their clock is off
            for k in ("pending", "recent"):
                for x in _rows(r.owner.get(k)):
                    if _good(x.get("profile")):
                        ref = r.ref(x["profile"])
                        more = {"expires": x["expires"] + skew} if isinstance(x.get("expires"), (int, float)) else {}
                        out[k].append({**x, "profile": ref, "label_profile": labels.get(ref, x["profile"]), **more})
        return out

    async def lists(self, path: str, out: dict, params) -> dict:
        labels = self.labels()
        for r, s in await self.ask_all(path, params):
            if path == "/api/manage/profiles":
                out["profiles"] += [{**prefix(p, r), "id": r.ref(p["id"]), "label": labels.get(r.ref(p["id"]), p["id"])}
                                    for p in _rows(s.get("profiles")) if _good(p.get("id"))]
            else:
                for j in prefix(_rows(s.get("jobs")), r):
                    out["jobs"].append({**j, **({"agent": labels.get(j.get("profile"), j["agent"])} if "agent" in j else {})})
        return out

    async def settings(self, out: dict) -> dict:
        chosen, labels = settings.load()["agents"], self.labels()
        rows = [{"id": k, **v} for k, v in out["agents"].items()]
        for r, s in await self.ask_all("/api/settings"):
            for p, a in _map(s.get("agents")).items():
                if _good(p) and isinstance(a, dict):
                    ref = r.ref(p)
                    rows.append({**a, "id": ref, "label": labels.get(ref, p), "custom_label": chosen.get(ref, {}).get("label", ""),
                                 "hidden": bool(chosen.get(ref, {}).get("hidden")), "server": {"id": r.id, "name": r.name}, "online": r.online})
        rows = self._sorted(rows)
        out["agents"] = {a.pop("id"): a for a in rows}
        out["order"], out["servers"] = list(out["agents"]), self.view()
        return out

    async def merge(self, path: str, out: dict, request) -> dict:
        if path == "/api/bootstrap":
            return self.bootstrap(out)
        if path == "/api/status":
            return await self.status(out)
        if path == "/api/hermes/sessions":
            return await self.sessions(out, dict(request.query))
        if path == "/api/owner-input":
            return self.owner(out)
        if path.startswith("/api/settings"):
            return await self.settings(out)
        return await self.lists(path, out, dict(request.query))

    async def split_settings(self, body: dict) -> dict:
        """The part of a settings change that is for this server. The rest goes to the servers it names: an agent's name and
        whether it is shown are kept here, its voices and its main chat belong to its own server."""
        agents = body.get("agents")
        if not isinstance(agents, dict):
            return body
        mine: dict = {}
        away: dict[str, dict] = {}
        for k, v in agents.items():
            ref = split_ref(k)
            if ref and isinstance(v, dict):
                here = {x: v[x] for x in ("label", "hidden") if x in v}
                there = {x: v[x] for x in v if x not in here}
                if here:
                    mine[k] = here
                if there:
                    away.setdefault(ref[0], {})[ref[1]] = there
            else:
                mine[k] = v
        problem = ""
        for sid, theirs in away.items():
            r = await self.remote(sid)
            status, out = await r.json("POST", "/api/settings", body={"agents": theirs}, timeout=60)
            if status == 401:
                self.failed(r, SignInAgain(r))
                raise SignInAgain(r)
            if status != 200:
                raise ServerError(str(out.get("error") or f"{r.name} did not accept that."), 400)
            r.last["/api/settings"] = out
            problem = problem or str(_map(out.get("voice")).get("problem") or "")
        rest = {k: v for k, v in body.items() if k != "agents"}
        if mine:
            rest["agents"] = mine
        if away:
            self.app["voice_problem"]["text"] = problem
        return rest


# --------------------------------------------------------------------------------------------- live socket of one client

class Link:
    """The conversations one browser or app follows on one other server."""

    def __init__(self, hub: Hub, conn, r: Remote):
        self.hub, self.conn, self.r = hub, conn, r
        self.watching: dict[tuple[str, str], dict] = {}
        self.ws = None
        self.task: asyncio.Task | None = None
        self.ready = asyncio.Event()

    async def send(self, data: dict) -> None:
        op, key = data.get("op"), (data["profile"], str(data.get("session_id")))
        if op == "watch":
            self.watching[key] = {k: data.get(k) for k in ("op", "profile", "session_id", "after_id")}
        elif op == "unwatch":
            self.watching.pop(key, None)
        if self.task is None or self.task.done():
            self.ready.clear()
            self.task = asyncio.create_task(self._run())
            if op == "watch":
                return  # sent as soon as the connection is there
        try:
            await asyncio.wait_for(self.ready.wait(), 15)
            await self.ws.send_str(json.dumps(data))
        except (asyncio.TimeoutError, ConnectionError, AttributeError, aiohttp.ClientError):
            if op not in ("watch", "unwatch"):
                raise ServerError(f"{self.r.name} cannot be reached.") from None

    async def _run(self) -> None:
        wait = 1.0
        while True:
            why = f"{self.r.name} cannot be reached."
            try:
                async with self.r.http().ws_connect(self.r.address("/ws"), headers=self.r.headers(), heartbeat=30, max_msg_size=MAX_JSON,
                                                    timeout=aiohttp.ClientWSTimeout(ws_close=5)) as ws:
                    for w in list(self.watching.values()):
                        await ws.send_str(json.dumps(w))
                    self.ws, wait = ws, 1.0
                    self.ready.set()
                    async for m in ws:
                        if m.type == WSMsgType.TEXT:
                            await self._heard(json.loads(m.data))
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
                pass
            self.ws = None
            self.ready.clear()
            if self.conn.ws.closed or not self.watching or self.r.id not in self.hub.remotes:
                return
            for p, sid in list(self.watching):
                await self._tell({"type": "watch", "profile": self.r.ref(p), "session_id": sid, "running": False, "pending": [], "prompts": [],
                                  "attached": False, "error": {"message": why}})
            await asyncio.sleep(wait)
            wait = min(wait * 2, 30.0)
            self.r = self.hub.remotes.get(self.r.id, self.r)  # signed in again since

    async def _heard(self, msg) -> None:
        if not isinstance(msg, dict) or msg.get("type") not in OPS_ANSWERED:
            return
        if msg["type"] == "rows":
            w = self.watching.get((msg.get("profile"), msg.get("session_id")))
            ids = [x["id"] for x in _rows(msg.get("rows")) if isinstance(x.get("id"), int)]
            if w and ids:
                w["after_id"] = max(ids)
        await self._tell(prefix(msg, self.r))

    async def _tell(self, msg: dict) -> None:
        with contextlib.suppress(ConnectionError):
            await self.conn.send(msg)

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


async def relay_op(conn, data: dict) -> bool:
    """True when this message was for a conversation on another server."""
    ref = split_ref(data.get("profile"))
    if not ref or conn.server:
        return False
    hub: Hub = conn.app["servers"]
    try:
        r = await hub.remote(ref[0])
        link = conn.links.get(r.id)
        if link is None:
            link = conn.links[r.id] = Link(hub, conn, r)
        await link.send({**data, "profile": ref[1]})
    except ServerError as exc:
        with contextlib.suppress(ConnectionError):
            await conn.send({"type": "ack", "nonce": data.get("nonce"), "ok": False, "op": data.get("op"), "error": str(exc)})
    return True


# --------------------------------------------------------------------------------------------- in front of the routes

def _error(exc: ServerError) -> web.Response:
    return web.json_response({"ok": False, "error": str(exc)}, status=exc.status)


@web.middleware
async def middleware(request: web.Request, handler):
    """Runs after the host, origin and sign-in checks."""
    hub: Hub = request.app["servers"]
    path = request.path
    if not hub.remotes or not path.startswith("/api/") or HEADER in request.headers:
        return await handler(request)
    try:
        return await _route(hub, request, path, handler)
    except ServerError as exc:
        return _error(exc)


async def _route(hub: Hub, request, path, handler):
    named = split_ref(request.query.get("profile")) or (split_ref(request.match_info.get("vid")) if path.startswith(VOICE_FILE) else None)
    post = request.method == "POST"
    passes = path.startswith(PASS)
    per_agent = path in ("/api/settings/speaking", "/api/settings/piper-voice", "/api/settings/stt")
    if request.match_info.http_exception is not None:
        return await handler(request)  # no such route here: nothing to pass on
    if post and not named and (passes or per_agent or path == "/api/settings") and "json" in request.headers.get("Content-Type", ""):
        if path == "/api/chat/document":
            request._client_max_size = documents.MAX_DOC_REQUEST  # the limit of that route (app.py)
        request["body"] = await request.read()
        try:
            body = json.loads(request["body"])
        except (ValueError, UnicodeDecodeError):
            body = None
        if isinstance(body, dict):
            ref = split_ref(body.get("profile"))
            if ref:
                _may_change(path)
                theirs = {**body, "profile": ref[1]}
                if not per_agent:
                    return await hub.pass_on(request, ref[0], theirs, None)
                r = await hub.remote(ref[0])
                status, out = await r.json("POST", path, body=theirs, timeout=900 if "piper" in path else 60)
                if status != 200:
                    raise ServerError(str(out.get("error") or f"{r.name} did not accept that."), 502 if status == 401 else 400)
                return await _whole_settings(hub, request)
            if path == "/api/settings":
                _may_change(path)
                rest = await hub.split_settings(body)
                if rest != body:
                    if not rest:
                        await request.app["broadcast"](request.app, {"type": "settings"})
                        return await _whole_settings(hub, request)
                    request._read_bytes = json.dumps(rest).encode()  # what the ordinary route reads
    elif named:
        if not passes:
            raise ServerError("Not available for an agent on another server.", 400)
        if post:
            _may_change(path)
        raw = await request.read() if post else None
        return await hub.pass_on(request, named[0], None, raw)

    resp = await handler(request)
    everything = request.query.get("profile", "all") in ("", "all")
    if resp.status == 200 and isinstance(resp, web.Response) and everything and (
            (path in MERGED and request.method == "GET") or (post and path.startswith("/api/settings") and path != "/api/settings/fish-test")):
        out = json.loads(resp.body)
        return web.json_response(await hub.merge(path, out, request))
    return resp


def _may_change(path: str) -> None:
    if not config.ALLOW_WRITES and path.startswith(CHANGES):
        raise ServerError("changes are disabled on this deployment", 403)


async def _whole_settings(hub: Hub, request) -> web.Response:
    from . import routes_settings
    resp = await routes_settings._answer(request, changed=False)
    return web.json_response(await hub.settings(json.loads(resp.body)))


# --------------------------------------------------------------------------------------------- routes

def _route_errors(fn):
    async def wrapper(request):
        if HEADER in request.headers:
            return web.json_response({"error": "only for the owner"}, status=403)
        if request.method == "POST" and not config.ALLOW_WRITES:
            return web.json_response({"error": "changes are disabled on this deployment"}, status=403)
        body = {}
        if request.method == "POST":
            try:
                body = await request.json()
            except (ValueError, UnicodeDecodeError):
                body = None
            if not isinstance(body, dict):
                return web.json_response({"error": "JSON object expected"}, status=400)
        try:
            return web.json_response(await fn(request.app["servers"], body))
        except ServerError as exc:
            return _error(exc)
        except asyncio.TimeoutError:
            return _error(ServerError("That server did not answer in time."))
    return wrapper


@_route_errors
async def api_list(hub: Hub, body):
    return {"servers": hub.view()}


@_route_errors
async def api_check(hub: Hub, body):
    return await hub.begin(body.get("url"), body.get("id"))


@_route_errors
async def api_code(hub: Hub, body):
    return await hub.code(body.get("attempt"), body.get("code"))


@_route_errors
async def api_add(hub: Hub, body):
    r = await hub.finish(body.get("attempt"), body.pop("password", ""), body.get("name"))
    hub.push({"type": "settings"})
    return {"ok": True, "id": r.id, "servers": hub.view()}


@_route_errors
async def api_rename(hub: Hub, body):
    hub.rename(body.get("id"), body.get("name"))
    hub.push({"type": "settings"})
    return {"servers": hub.view()}


@_route_errors
async def api_remove(hub: Hub, body):
    await hub.remove(body.get("id"))
    hub.push({"type": "settings"})
    hub.push({"type": "sessions_changed"})
    return {"servers": hub.view()}


@_route_errors
async def api_retry(hub: Hub, body):
    for r in hub.remotes.values():
        if r.state == "offline":
            r.retry.set()
    return {"servers": hub.view()}


def register(app: web.Application) -> None:
    app["servers"] = Hub(app)
    r = app.router
    r.add_get("/api/servers", api_list)
    r.add_post("/api/servers/check", api_check)
    r.add_post("/api/servers/code", api_code)
    r.add_post("/api/servers/add", api_add)
    r.add_post("/api/servers/rename", api_rename)
    r.add_post("/api/servers/remove", api_remove)
    r.add_post("/api/servers/retry", api_retry)

    async def start(app):
        app["servers"].start()

    async def stop(app):
        await app["servers"].stop()
    app.on_startup.append(start)
    app.on_cleanup.append(stop)
