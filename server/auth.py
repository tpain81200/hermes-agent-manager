"""The owner's password, browser sign-ins (cookie) and native app sign-ins (bearer token).

There is no default password. The first one is set on the machine itself (`./ham password`) or in the browser with the
one-time setup code from data/setup_code, which only this user can read (the installer opens the page with it). Until
then everything except the sign-in page is refused.

Only an scrypt hash is kept (data/password.json) and only SHA-256 hashes of cookies and tokens (data/logins.json), all
mode 600. A new password ends every sign-in."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import sys
import time

from aiohttp import web

from . import config, settings
from .fsutil import atomic_write
from .security import bearer

log = logging.getLogger("ham.auth")

PASSWORD_FILE = config.DATA_DIR / "password.json"
LOGINS_FILE = config.DATA_DIR / "logins.json"
SETUP_FILE = config.DATA_DIR / "setup_code"
COOKIE = "ham_login"
TOKEN_PREFIX = "hamt_"
MIN_LENGTH = 10
MAX_LENGTH = 200
LIFETIME = {"browser": 30 * 86400, "token": 90 * 86400}
RENEW_AFTER = 86400  # a token in use is extended once a day
FREE_TRIES = 5  # wrong passwords in a row before the login pauses (30 s, doubling up to 15 min)
MAX_LOGINS = 200
PUBLIC_PATHS = {"/login", "/api/login", "/api/token", "/api/setup", "/healthz"}

_cache: dict = {}


def _load(path) -> dict:
    """The JSON object in *path*, re-read only when the file changed; {} when missing or broken."""
    try:
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size, st.st_ino)
        hit = _cache.get(path)
        if hit and hit[0] == key:
            return hit[1]
        data = json.loads(path.read_text("utf-8"))
        data = data if isinstance(data, dict) else {}
        _cache[path] = (key, data)
        return data
    except (OSError, ValueError):
        return {}


def _save(path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(path, json.dumps(data), mode=0o600)
    _cache.pop(path, None)


# --------------------------------------------------------------------------------------------- password

def _hash(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024).hex()


def password_set() -> bool:
    return bool(_load(PASSWORD_FILE).get("hash"))


def set_password(password) -> None:
    if not isinstance(password, str) or not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise ValueError(f"Use at least {MIN_LENGTH} characters (and at most {MAX_LENGTH}).")
    salt = secrets.token_bytes(16)
    digest = _hash(password, salt)
    _save(LOGINS_FILE, {})
    _save(PASSWORD_FILE, {"id": secrets.token_hex(8), "salt": salt.hex(), "hash": digest})
    SETUP_FILE.unlink(missing_ok=True)


def check_password(password) -> bool:
    pw = _load(PASSWORD_FILE)
    if not pw.get("hash") or not isinstance(password, str) or not 0 < len(password) <= MAX_LENGTH:
        return False
    return hmac.compare_digest(_hash(password, bytes.fromhex(pw["salt"])), pw["hash"])


def setup_code() -> str | None:
    """The one-time code for choosing the first password in a browser. None once a password exists."""
    if password_set():
        SETUP_FILE.unlink(missing_ok=True)
        return None
    try:
        code = SETUP_FILE.read_text("utf-8").strip()
        if len(code) >= 20:
            return code
    except OSError:
        pass
    code = secrets.token_urlsafe(18)
    SETUP_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(SETUP_FILE, code + "\n", mode=0o600)
    return code


# --------------------------------------------------------------------------------------------- sign-ins

def _token_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _current(now: float) -> dict:
    return {k: v for k, v in _load(LOGINS_FILE).items() if isinstance(v, dict) and v.get("until", 0) > now}


def new_login(kind: str = "browser", client: str = "") -> str:
    token = (TOKEN_PREFIX if kind == "token" else "") + secrets.token_urlsafe(32)
    now = time.time()
    logins = _current(now)
    while len(logins) >= MAX_LOGINS:
        logins.pop(min(logins, key=lambda k: logins[k].get("used", 0)))
    logins[_token_key(token)] = {"until": now + LIFETIME[kind], "pw": _load(PASSWORD_FILE).get("id"), "kind": kind,
                                 "client": client, "created": now, "used": now}
    _save(LOGINS_FILE, logins)
    return token


def entry(token, kind: str | None = None) -> dict | None:
    """The sign-in this cookie or token belongs to, or None. A cookie never works as a token, nor the other way round."""
    if not isinstance(token, str) or not token or len(token) > 100:
        return None
    e = _load(LOGINS_FILE).get(_token_key(token))
    pw = _load(PASSWORD_FILE)
    if not (e and pw.get("hash") and e.get("pw") == pw.get("id") and e.get("until", 0) > time.time()):
        return None
    return e if kind is None or e.get("kind", "browser") == kind else None


def login_id(token) -> str:
    """Names a sign-in without being usable as one."""
    return _token_key(token or "")


def login_alive(lid) -> bool:
    e = _load(LOGINS_FILE).get(lid) if isinstance(lid, str) else None
    return bool(e and e.get("pw") == _load(PASSWORD_FILE).get("id") and e.get("until", 0) > time.time())


def valid(token) -> bool:
    return entry(token) is not None


def _touch(token: str, e: dict) -> None:
    now = time.time()
    if now - e.get("used", 0) < RENEW_AFTER:
        return
    logins = _current(now)
    cur = logins.get(_token_key(token))
    if cur:
        logins[_token_key(token)] = {**cur, "used": now, **({"until": now + LIFETIME["token"]} if cur.get("kind") == "token" else {})}
        _save(LOGINS_FILE, logins)


def forget(token) -> None:
    if isinstance(token, str) and token:
        logins = dict(_load(LOGINS_FILE))
        if logins.pop(_token_key(token), None):
            _save(LOGINS_FILE, logins)


def credential(request) -> str | None:
    """The token of a native client, else the cookie. Never both: a request that names a bearer token skipped the
    Origin check (security.guard), so its cookie must not count."""
    b = bearer(request)
    return b if b is not None else request.cookies.get(COOKIE)


def signed_in(request) -> bool:
    b = bearer(request)
    e = entry(b, "token") if b is not None else entry(request.cookies.get(COOKIE), "browser")
    if e:
        _touch(b if b is not None else request.cookies.get(COOKIE), e)
    return e is not None


@web.middleware
async def gate(request: web.Request, handler):
    """Runs after security.guard (host and origin are already checked)."""
    path = request.path
    if path in PUBLIC_PATHS or path.startswith("/assets/") or signed_in(request):
        return await handler(request)
    if path == "/":
        return web.Response(status=302, headers={"Location": "/login", "Cache-Control": "no-store"})
    return web.json_response({"error": "sign in first"}, status=401)


# --------------------------------------------------------------------------------------------- routes

def jerr(message, status=400, **extra):
    return web.json_response({"error": message, **extra}, status=status)


async def _body(request) -> dict:
    if "json" not in request.headers.get("Content-Type", ""):
        return {}  # a plain cross-site form post never counts, not even as a wrong guess
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = None
    return body if isinstance(body, dict) else {}


async def _guess(request, right) -> web.Response | None:
    """Run right() (True when the secret is correct) under the shared limit on wrong tries. None = correct."""
    tries = request.app["login_tries"]
    async with tries["lock"]:  # one guess at a time, so parallel guesses cannot pass the limit
        wait = tries["until"] - time.monotonic()
        if wait > 0:
            return jerr(f"Too many wrong tries. Wait {int(wait) + 1} seconds.", 429, retry_after=int(wait) + 1)
        if await asyncio.to_thread(right):
            tries["wrong"] = 0
            return None
        tries["wrong"] += 1
        over = tries["wrong"] - FREE_TRIES
        if over >= 0:
            tries["until"] = time.monotonic() + min(900, 30 * 2 ** min(over, 10))
        log.warning("wrong password or code (%d in a row)", tries["wrong"])
        return jerr("Wrong password.", 403)


async def login_page(request):
    return web.FileResponse(config.WEB_DIR / "login.html", headers={"Cache-Control": "no-cache"})


async def login_state(request):
    return web.json_response({"password_set": password_set(), "setup_needed": not password_set(), "signed_in": signed_in(request),
                              "name": settings.load()["name"], "app": config.APP_ID, "version": config.VERSION, "api": config.API_VERSION})


def _with_cookie(request, resp) -> web.Response:
    ua = request.headers.get("User-Agent", "")
    name = next((n for n in ("Edg", "OPR", "Firefox", "Chrome", "Safari") if n in ua), "Browser")
    name = {"Edg": "Edge", "OPR": "Opera"}.get(name, name)
    system = next((label for key, label in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Mac OS", "Mac"),
                                            ("Windows", "Windows"), ("Linux", "Linux")) if key in ua), "")
    resp.set_cookie(COOKIE, new_login("browser", f"{name} on {system}" if system else name), max_age=LIFETIME["browser"], path="/",
                    httponly=True, samesite="Strict", secure=request.headers.get("Origin", "").startswith("https://"))
    return resp


async def login(request):
    if not password_set():
        return jerr("No password has been set yet.", 409, setup_needed=True)
    password = (await _body(request)).get("password")
    if bad := await _guess(request, lambda: check_password(password)):
        return bad
    log.info("signed in")
    return _with_cookie(request, web.json_response({"ok": True}))


async def token(request):
    """Sign-in for a native client: password in, bearer token out (docs/API.md)."""
    if "json" not in request.headers.get("Content-Type", ""):
        return jerr("send JSON", 415)
    if not password_set():
        return jerr("No password has been set yet. Finish the setup in a browser first.", 409, setup_needed=True)
    body = await _body(request)
    if bad := await _guess(request, lambda: check_password(body.get("password"))):
        return bad
    client = "".join(c for c in str(body.get("client") or "App") if c.isprintable())[:60]
    t = new_login("token", client)
    log.info("app signed in")
    return web.json_response({"token": t, "token_type": "Bearer", "expires_at": entry(t)["until"], "id": _token_key(t)[:16]})


async def setup(request):
    """The first password, chosen in a browser that has the one-time setup code."""
    if password_set():
        return jerr("A password is already set. Sign in, then change it in Settings.", 409)
    body = await _body(request)
    code = body.get("code")

    def right():
        want = setup_code()
        return isinstance(code, str) and bool(want) and hmac.compare_digest(code.strip().encode(), want.encode())
    if bad := await _guess(request, right):
        return bad if bad.status == 429 else jerr("That setup code is not right.", 403)
    try:
        await asyncio.to_thread(set_password, body.get("password"))
    except ValueError as exc:
        return jerr(str(exc))
    log.info("first password set")
    return _with_cookie(request, web.json_response({"ok": True}))


async def change_password(request):
    body = await _body(request)
    if bad := await _guess(request, lambda: check_password(body.get("current"))):
        return bad
    kind = "token" if bearer(request) is not None else "browser"
    client = (entry(credential(request)) or {}).get("client", "")
    try:
        await asyncio.to_thread(set_password, body.get("new"))
    except ValueError as exc:
        return jerr(str(exc))
    log.info("password changed")
    if kind == "token":
        t = new_login("token", client)
        return web.json_response({"ok": True, "token": t, "expires_at": entry(t)["until"]})
    return _with_cookie(request, web.json_response({"ok": True}))


async def logout(request):
    forget(credential(request))
    resp = web.json_response({"ok": True})
    resp.del_cookie(COOKIE, path="/")
    return resp


async def devices(request):
    me = _token_key(credential(request) or "")
    rows = [{"id": k[:16], "client": v.get("client") or "Browser", "kind": v.get("kind", "browser"), "created": v.get("created"),
             "used": v.get("used"), "until": v["until"], "current": k == me} for k, v in _current(time.time()).items()]
    return web.json_response({"devices": sorted(rows, key=lambda r: r["used"] or 0, reverse=True)})


async def revoke(request):
    did = (await _body(request)).get("id")
    logins = _current(time.time())
    hit = next((k for k in logins if isinstance(did, str) and len(did) == 16 and k.startswith(did)), None)
    if not hit:
        return jerr("not found", 404)
    logins.pop(hit)
    _save(LOGINS_FILE, logins)
    return web.json_response({"ok": True})


def register(app: web.Application) -> None:
    app["login_tries"] = {"wrong": 0, "until": 0.0, "lock": asyncio.Lock()}
    r = app.router
    r.add_get("/login", login_page)
    r.add_get("/api/login", login_state)
    r.add_post("/api/login", login)
    r.add_post("/api/token", token)
    r.add_post("/api/setup", setup)
    r.add_post("/api/password", change_password)
    r.add_post("/api/logout", logout)
    r.add_get("/api/devices", devices)
    r.add_post("/api/devices/revoke", revoke)


def main(argv: list[str]) -> int:
    """`python -m server.auth` asks for a new password; `python -m server.auth setup-link` prints the first-run link."""
    import getpass
    if argv[1:] == ["setup-link"]:
        code = setup_code()
        print(f"http://127.0.0.1:{config.PORT}/login" + (f"#setup={code}" if code else ""))
        return 0
    print("\nChoose a password for Hermes Agent Manager.\nAnyone who has it can control your agents and this user account, so pick a "
          f"good one (at least {MIN_LENGTH} characters).\nNothing shows while you type.\n")
    while True:
        first = getpass.getpass("New password: ")
        if not MIN_LENGTH <= len(first) <= MAX_LENGTH:
            print(f"Please use at least {MIN_LENGTH} characters.\n")
            continue
        if getpass.getpass("Same password again: ") != first:
            print("Those two were different. Try again.\n")
            continue
        set_password(first)
        print("\nSaved. Every browser and app is signed out; sign in with the new password.")
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except (KeyboardInterrupt, EOFError):
        print("\nNothing was changed.")
        sys.exit(1)
