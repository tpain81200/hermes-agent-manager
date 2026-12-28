"""Web Push (RFC 8030, 8291, 8292): tells a browser that is closed or asleep that an agent has finished.

No account and no extra service of ours: the browser gives an address at its own maker's push service (Google, Mozilla,
Apple, Microsoft) and a key. The message is encrypted for that browser with that key, so the push service cannot read it.
The server's own signing key is data/secrets/vapid.pem, the addresses are in data/push.json (both mode 600)."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import struct
import time
from urllib.parse import urlsplit

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import auth, config
from .fsutil import atomic_write

log = logging.getLogger("ham.push")

# Only the browser makers' push services: the address comes from a client, and the server will send requests to it.
HOSTS = re.compile(r"^(fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com|[a-z0-9.-]+\.push\.apple\.com|"
                   r"[a-z0-9.-]+\.notify\.windows\.com)$")
MAX_SUBSCRIPTIONS = 50
CONTACT = "https://github.com/hermes-agent-manager"  # the standard wants a contact; no personal address is sent
_X962 = (serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _key() -> ec.EllipticCurvePrivateKey:
    path = config.DATA_DIR / "secrets" / "vapid.pem"
    try:
        return serialization.load_pem_private_key(path.read_bytes(), None)
    except (OSError, ValueError):
        key = ec.generate_private_key(ec.SECP256R1())
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        atomic_write(path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()).decode(), mode=0o600)
        return key


def public_key() -> str:
    return b64(_key().public_key().public_bytes(*_X962))


def _hkdf(salt: bytes, secret: bytes, info: bytes, length: int) -> bytes:
    return HKDF(hashes.SHA256(), length, salt, info).derive(secret)


def encrypt(message: bytes, p256dh: bytes, auth_secret: bytes) -> bytes:
    """One aes128gcm record that only the browser holding the key can open."""
    ours, salt = ec.generate_private_key(ec.SECP256R1()), os.urandom(16)
    theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    pub = ours.public_key().public_bytes(*_X962)
    ikm = _hkdf(auth_secret, ours.exchange(ec.ECDH(), theirs), b"WebPush: info\0" + p256dh + pub, 32)
    key = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", 4096, len(pub)) + pub + AESGCM(key).encrypt(nonce, message + b"\2", None)


def authorization(endpoint: str) -> str:
    u = urlsplit(endpoint)
    head, claims = (b64(json.dumps(x).encode()) for x in (
        {"typ": "JWT", "alg": "ES256"}, {"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600, "sub": CONTACT}))
    key = _key()
    r, s = decode_dss_signature(key.sign(f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={head}.{claims}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={public_key()}"


# --------------------------------------------------------------------------------------------- addresses

def _path():
    return config.DATA_DIR / "push.json"


def load() -> list[dict]:
    try:
        rows = json.loads(_path().read_text("utf-8"))
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("endpoint"), str)] if isinstance(rows, list) else []
    except (OSError, ValueError):
        return []


def _save(rows: list[dict]) -> None:
    _path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(_path(), json.dumps(rows), mode=0o600)


def subscribe(sub, login: str) -> bool:
    """Remember a browser. *login* is the hash of its sign-in: signing out ends the notifications too."""
    try:
        endpoint, keys = sub["endpoint"], sub["keys"]
        u = urlsplit(endpoint)
        ok = (u.scheme == "https" and HOSTS.match(u.hostname or "") and u.port in (None, 443) and "@" not in u.netloc
              and len(endpoint) < 2000 and len(unb64(keys["auth"])) == 16)
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(keys["p256dh"]))
    except (KeyError, TypeError, ValueError):
        return False
    if not ok:
        return False
    rows = [r for r in load() if r["endpoint"] != endpoint][-(MAX_SUBSCRIPTIONS - 1):]
    _save([*rows, {"endpoint": endpoint, "p256dh": keys["p256dh"], "auth": keys["auth"], "login": login}])
    return True


def unsubscribe(endpoint) -> None:
    _save([r for r in load() if r["endpoint"] != endpoint])


async def send_all(message: dict) -> int:
    """Send to every browser that is still signed in; forget the ones that are gone. Never raises."""
    rows = await asyncio.to_thread(load)
    alive = [r for r in rows if auth.login_alive(r.get("login"))]
    gone = {r["endpoint"] for r in rows} - {r["endpoint"] for r in alive}
    sent = 0
    body = json.dumps(message, ensure_ascii=False).encode()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
        async def one(r):
            nonlocal sent
            try:
                async with http.post(r["endpoint"], data=encrypt(body, unb64(r["p256dh"]), unb64(r["auth"])), allow_redirects=False,
                                     headers={"Authorization": authorization(r["endpoint"]), "Content-Encoding": "aes128gcm",
                                              "Content-Type": "application/octet-stream", "TTL": "86400", "Urgency": "high"}) as resp:
                    if resp.status in (404, 410):
                        gone.add(r["endpoint"])
                    elif resp.status < 300:
                        sent += 1
                    else:
                        log.warning("push service answered %d", resp.status)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                log.warning("push failed: %s", type(exc).__name__)
        await asyncio.gather(*(one(r) for r in alive))
    if gone:
        await asyncio.to_thread(lambda: _save([r for r in load() if r["endpoint"] not in gone]))
    return sent
