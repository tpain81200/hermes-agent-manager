"""A picture for each agent, chosen by the owner and shown wherever the agent appears.

    GET  /api/agents/picture ?profile=&v=            the picture (v only makes a new one a new address)
    POST /api/agents/picture {profile, data_b64}     PNG, JPEG or WebP, 3 MB and 2048 x 2048 at most
    POST /api/agents/picture/remove {profile}        back to the coloured initials

Kept in data/pictures/. What a file claims to be does not count: the type is read from its first bytes, only these three
types exist here, and the answer is sent as exactly that type. The clients cut pictures square and draw them again
before sending, so place and camera details in a photo do not get here.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import tempfile

from aiohttp import web

from . import config

log = logging.getLogger("ham.pictures")

MAX_BYTES = 3 * 1024 * 1024
MAX_SIDE = 2048
TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}


class PictureError(ValueError):
    pass


def folder():
    return config.DATA_DIR / "pictures"


def _int(b: bytes, order="big") -> int:
    return int.from_bytes(b, order)


def _jpeg_size(d: bytes) -> tuple[int, int]:
    i = 2
    while i + 9 < len(d):
        if d[i] != 0xFF:
            break
        marker = d[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return _int(d[i + 7:i + 9]), _int(d[i + 5:i + 7])
        i += 2 + _int(d[i + 2:i + 4])
    return 0, 0


def _webp_size(d: bytes) -> tuple[int, int]:
    kind = d[12:16]
    if kind == b"VP8X":
        return _int(d[24:27], "little") + 1, _int(d[27:30], "little") + 1
    if kind == b"VP8L" and d[20:21] == b"\x2f":
        bits = _int(d[21:25], "little")
        return (bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1
    if kind == b"VP8 " and d[23:26] == b"\x9d\x01\x2a":
        return _int(d[26:28], "little") & 0x3FFF, _int(d[28:30], "little") & 0x3FFF
    return 0, 0


def check(d: bytes) -> str:
    """The file ending for this picture; raises PictureError when it is not one we take."""
    if len(d) > MAX_BYTES:
        raise PictureError("That picture is too large (3 MB at most).")
    if d[:8] == b"\x89PNG\r\n\x1a\n" and d[12:16] == b"IHDR":
        ext, size = "png", (_int(d[16:20]), _int(d[20:24]))
    elif d[:3] == b"\xff\xd8\xff":
        ext, size = "jpg", _jpeg_size(d)
    elif d[:4] == b"RIFF" and d[8:12] == b"WEBP":
        ext, size = "webp", _webp_size(d)
    else:
        raise PictureError("Use a PNG, JPEG or WebP picture.")
    if min(size) < 1:
        raise PictureError("That picture cannot be read.")
    if max(size) > MAX_SIDE:
        raise PictureError(f"That picture is too large ({MAX_SIDE} x {MAX_SIDE} at most).")
    return ext


def find(profile: str):
    for ext, mime in TYPES.items():
        p = folder() / f"{profile}.{ext}"
        if p.is_file() and not p.is_symlink():
            return p, mime
    return None


def version(profile: str) -> str:
    """Changes with the picture; "" when there is none."""
    hit = find(profile)
    try:
        return format(hit[0].stat().st_mtime_ns, "x") if hit else ""
    except OSError:
        return ""


def remove(profile: str) -> None:
    for ext in TYPES:
        (folder() / f"{profile}.{ext}").unlink(missing_ok=True)


def store(profile: str, data: bytes) -> None:
    ext = check(data)
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder(), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        remove(profile)
        os.replace(tmp, folder() / f"{profile}.{ext}")
    except BaseException:
        os.unlink(tmp)
        raise


def jerr(message, status=400):
    return web.json_response({"error": message}, status=status)


async def get(request):
    p = request.query.get("profile", "")
    hit = await asyncio.to_thread(find, p) if p in config.PROFILES else None
    if not hit:
        return jerr("no picture", 404)
    return web.FileResponse(hit[0], headers={"Content-Type": hit[1], "Cache-Control": "private, max-age=604800"})


async def _change(request, fn):
    if not config.ALLOW_WRITES:
        return jerr("changes are disabled on this deployment", 403)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict) or body.get("profile") not in config.PROFILES:
        return jerr("unknown profile")
    try:
        await asyncio.to_thread(fn, body)
    except PictureError as exc:
        return jerr(str(exc))
    log.info("picture of %s changed", body["profile"])
    await request.app["broadcast"](request.app, {"type": "settings"})
    return web.json_response({"ok": True, "picture": version(body["profile"])})


async def post(request):
    def save(body):
        data = body.get("data_b64")
        if not isinstance(data, str) or not data:
            raise PictureError("no picture")
        if len(data) > MAX_BYTES * 4 // 3 + 4:
            raise PictureError("That picture is too large (3 MB at most).")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError:
            raise PictureError("That picture cannot be read.") from None
        store(body["profile"], raw)
    return await _change(request, save)


async def delete(request):
    return await _change(request, lambda body: remove(body["profile"]))


def register(app: web.Application) -> None:
    app.router.add_get("/api/agents/picture", get)
    app.router.add_post("/api/agents/picture", post)
    app.router.add_post("/api/agents/picture/remove", delete)
