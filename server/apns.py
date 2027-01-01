"""Apple push: tells an iPhone whose app is closed what happened (docs/IOS-PUSH.md).

Only with a key from the developer account the app was built with. Settings, iPhone notifications (server/routes_settings.py) or
`./ham apple-push FILE` puts it into data/secrets/apns.json:
    {"key_id", "team_id", "app": <bundle id>, "key": <the text of the .p8 file>, "sandbox": true for Apple's test service}
The devices are in data/apns.json. Both files have mode 600. Apple can read the short preview it delivers; known secrets are
masked before (server/news.py, server/followup.py)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sys
import threading
import time
from pathlib import Path

from aiohttp import web
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from . import auth, config, redact
from .fsutil import atomic_write
from .push import b64
from .security import bearer

try:
    import httpx  # Apple only takes HTTP/2, which aiohttp does not have
except ImportError:
    httpx = None

log = logging.getLogger("ham.apns")
logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every address, and the device tokens are in them

HOST = {False: "https://api.push.apple.com", True: "https://api.sandbox.push.apple.com"}
TOKEN = re.compile(r"^[0-9a-f]{64,200}$")
APP = re.compile(r"^[A-Za-z0-9.-]{3,155}$")
ID = re.compile(r"^[A-Z0-9]{10}$")
MAX_DEVICES = 50
JWT_S = 40 * 60  # Apple wants a new one every 20 to 60 minutes
GONE = ("BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic", "ExpiredToken")
RETRY_S = 3
_jwt: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()  # around every change of the device list


# --------------------------------------------------------------------------------------------- the key

def _key_path() -> Path:
    return config.DATA_DIR / "secrets" / "apns.json"


def check_key(d) -> dict:
    """The key file, or ValueError in words for the owner."""
    if not isinstance(d, dict) or not ID.fullmatch(str(d.get("key_id"))) or not ID.fullmatch(str(d.get("team_id"))) or not APP.fullmatch(str(d.get("app"))):
        raise ValueError("the file needs key_id, team_id, app and key")
    try:
        key = serialization.load_pem_private_key(str(d.get("key")).encode(), None)
    except (ValueError, TypeError, UnsupportedAlgorithm):  # TypeError: it has a password
        raise ValueError("the key in the file cannot be read") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("this is not an Apple push key")
    return {**{k: d[k] for k in ("key_id", "team_id", "app", "key")}, "sandbox": d.get("sandbox") is True}


def key() -> dict | None:
    if httpx is None:
        return None
    try:
        return check_key(json.loads(_key_path().read_text("utf-8")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("the Apple push key cannot be used: %s", exc)
        return None


def read_file(text: str, key_id: str = "", team_id: str = "", app: str = "") -> dict:
    """A key file as text: ours (JSON), or Apple's own .p8 with the three values that are not in it."""
    text = text.lstrip("\ufeff").strip()
    if "PRIVATE KEY-----" in text and not text.startswith("{"):
        key_id, team_id, app = key_id.strip().upper(), team_id.strip().upper(), app.strip()
        if not ID.fullmatch(key_id) or not ID.fullmatch(team_id):
            raise ValueError("the key ID and the team ID each have 10 letters and digits")
        if not APP.fullmatch(app):
            raise ValueError("the bundle ID looks like com.example.app")
        return check_key({"key_id": key_id, "team_id": team_id, "app": app, "key": text + "\n"})
    try:
        d = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError("this is not a key file") from None
    return check_key(d)


def store(k: dict) -> None:
    """Counts from the next message on, without a restart. *k* comes from check_key."""
    if httpx is None:
        raise ValueError("a Python package for Apple push is missing on the server: run ./install.sh there")
    for line in k["key"].splitlines():
        if len(line) > 30 and "-----" not in line:
            redact.register_secret(line)  # masked in anything shown or logged, should it ever turn up
    _key_path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(_key_path(), json.dumps(k), mode=0o600)
    _jwt.clear()


def remove_key() -> None:
    _key_path().unlink(missing_ok=True)
    _jwt.clear()


def status() -> dict:
    """What Settings shows: whether there is a key, and for which app. Never the key."""
    k = key()
    return {"set": k is not None, "app": k["app"] if k else ""}


def authorization(k: dict) -> str:
    at, jwt = _jwt.get(k["key_id"], (0.0, ""))
    if time.time() - at > JWT_S:
        at = time.time()
        head = ".".join(b64(json.dumps(x).encode()) for x in ({"alg": "ES256", "kid": k["key_id"]}, {"iss": k["team_id"], "iat": int(at)}))
        signer = serialization.load_pem_private_key(k["key"].encode(), None)
        r, s = decode_dss_signature(signer.sign(head.encode(), ec.ECDSA(hashes.SHA256())))
        jwt = f"{head}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
        _jwt[k["key_id"]] = (at, jwt)
    return f"bearer {jwt}"


# --------------------------------------------------------------------------------------------- devices

def _path() -> Path:
    return config.DATA_DIR / "apns.json"


def load() -> list[dict]:
    try:
        rows = json.loads(_path().read_text("utf-8"))
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("token"), str)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(rows: list[dict]) -> None:
    _path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(_path(), json.dumps(rows), mode=0o600)


def add(body: dict, login: str) -> bool:
    """Remember a device. *login* is the hash of its sign-in: signing out ends the notifications too."""
    token, app = body.get("token"), body.get("app")
    if not (isinstance(token, str) and TOKEN.match(token) and isinstance(app, str) and APP.match(app)):
        return False
    with _lock:
        rows = [r for r in load() if r["token"] != token and r.get("login") != login][-(MAX_DEVICES - 1):]
        _save([*rows, {"token": token, "app": app, "sandbox": body.get("sandbox") is True, "news": body.get("news") is True,
                       "calls": body.get("calls") is True, "login": login}])
    return True


def remove(login: str) -> None:
    with _lock:
        _save([r for r in load() if r.get("login") != login])


def _forget(gone: set) -> None:
    """*gone*: (token, login). The same phone may have signed in again in the meantime."""
    with _lock:
        _save([r for r in load() if (r["token"], r.get("login")) not in gone])


def _reaches(k: dict | None, device: dict) -> bool:
    return bool(k and k["app"] == device.get("app") and k["sandbox"] == (device.get("sandbox") is True))


# --------------------------------------------------------------------------------------------- sending

def _message(n: dict) -> tuple[dict, str]:
    """(what Apple gets, at most 4096 bytes; the name under which a newer one replaces an older one)"""
    from .news import chat_page
    page = n.get("page") or chat_page(str(n.get("profile") or ""), str(n.get("session_id") or ""))
    tag = n.get("tag") or f"{n.get('profile')}:{n.get('session_id')}"
    return ({"aps": {"alert": {"title": str(n.get("title") or "")[:200], "body": str(n.get("text") or "")[:300]}, "sound": "default",
                     "thread-id": str(n.get("profile") or "")}, "page": page}, hashlib.sha256(tag.encode()).hexdigest())


async def send_all(n: dict, what: str, transport=None) -> int:
    """Send to every device that is still signed in and wants *what* (`news` or `calls`); forget the ones that are gone. Never raises."""
    try:
        return await _send_all(n, what, transport)
    except Exception:  # noqa: BLE001
        log.exception("Apple push failed")
        return 0


async def _send_all(n: dict, what: str, transport) -> int:
    rows = await asyncio.to_thread(load)
    if not rows or not (k := await asyncio.to_thread(key)):
        return 0
    gone = {(r["token"], r.get("login")) for r in rows if not auth.login_alive(r.get("login"))}
    message, tag = _message(n)
    sent = 0
    async with httpx.AsyncClient(http2=True, timeout=20, transport=transport) as http:
        async def one(r, again=True):
            nonlocal sent
            try:
                resp = await http.post(f"{HOST[k['sandbox']]}/3/device/{r['token']}", json=message, headers={
                    "authorization": authorization(k), "apns-topic": k["app"], "apns-push-type": "alert", "apns-priority": "10",
                    "apns-expiration": str(int(time.time()) + 86400), "apns-collapse-id": tag})
            except httpx.HTTPError as exc:
                log.warning("Apple push failed: %s", type(exc).__name__)
                if again:
                    await asyncio.sleep(RETRY_S)
                    await one(r, again=False)
                return
            if resp.status_code == 200:
                sent += 1
                return
            try:
                reason = str(resp.json().get("reason"))
            except (ValueError, AttributeError):
                reason = ""
            if reason in GONE:
                gone.add((r["token"], r.get("login")))
            else:
                if resp.status_code == 403:
                    _jwt.pop(k["key_id"], None)
                log.warning("Apple push answered %d %s", resp.status_code, reason)
                if again and (resp.status_code in (403, 429) or resp.status_code >= 500):
                    await asyncio.sleep(RETRY_S)
                    await one(r, again=False)
        await asyncio.gather(*(one(r) for r in rows if (r["token"], r.get("login")) not in gone and _reaches(k, r) and r.get(what)))
    if gone:
        await asyncio.to_thread(_forget, gone)
    return sent


# --------------------------------------------------------------------------------------------- routes

async def register_device(request):
    """`on` says whether this server can reach the app when it is closed; if not, the app tells what it can itself."""
    if bearer(request) is None:
        return web.json_response({"ok": False, "error": "only for the app"}, status=400)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not await asyncio.to_thread(add, body, auth.login_id(auth.credential(request))):
        return web.json_response({"ok": False, "error": "invalid device"}, status=400)
    k = await asyncio.to_thread(key)
    return web.json_response({"ok": True, "on": _reaches(k, body)})


async def remove_device(request):
    await asyncio.to_thread(remove, auth.login_id(auth.credential(request)))
    return web.json_response({"ok": True})


def register(app: web.Application) -> None:
    app.router.add_post("/api/push/apple", register_device)
    app.router.add_post("/api/push/apple/remove", remove_device)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("Usage: ./ham apple-push FILE | off   (docs/IOS-PUSH.md)", file=sys.stderr)
        return 2
    if argv[0] == "off":
        remove_key()
        print("The Apple push key is removed.")
        return 0
    try:
        k = read_file(Path(argv[0]).read_text("utf-8"))
        store(k)
    except (OSError, ValueError) as exc:
        print(f"Not taken over: {exc}", file=sys.stderr)
        return 1
    print(f"Ready. iPhones with the app {k['app']} are told about news when the app is closed. Open the app once on each.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
