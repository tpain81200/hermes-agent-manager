"""Host / Origin checks (DNS-rebinding and cross-site request defence) and security headers.

The password is checked in auth.py. This module guarantees that:
  * every request names an allowed Host (a published name, the bind address, localhost/127.0.0.1:<port>);
  * every browser state-changing request (POST/PUT/PATCH/DELETE) and every WebSocket upgrade carries an Origin
    whose host is one of the allowed hosts (same-origin only);
  * state-changing requests also carry the custom header X-HAM-Request: 1 (forces a CORS preflight
    for any cross-site attempt, belt and braces with the Origin check).
A request that carries `Authorization: Bearer` (a native client, see docs/API.md) skips the last two: a browser never
adds that header by itself, so there is nothing to forge.
"""
from __future__ import annotations

from urllib.parse import urlsplit

from aiohttp import web

from . import config

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _own_address(port: int) -> str | None:
    """host:port of the configured bind address when it is a real one (not loopback, not "everything")."""
    h = config.HOST
    return f"[{h}]:{port}" if ":" in h and h not in ("::", "::1") else f"{h}:{port}" if h not in ("", "0.0.0.0", "::", "::1", "127.0.0.1", "localhost") else None


def allowed_hosts(port: int | None = None) -> set[str]:
    port = port or config.PORT
    hosts = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
    if _own_address(port):
        hosts.add(_own_address(port).lower())
    for name in config.public_hosts():
        hosts |= {name} if ":" in name else {name, f"{name}:443"}
    return hosts


def host_ok(host: str | None, port: int | None = None) -> bool:
    if not host:
        return False
    return host.strip().lower() in allowed_hosts(port)


def origin_ok(origin: str | None, port: int | None = None, host: str | None = None) -> bool:
    """Same-origin only: the Origin's host[:port] must equal the request's own (allowed) Host.
    The public hostname is only accepted over https."""
    if not origin or origin == "null" or not host_ok(host, port):
        return False
    try:
        parts = urlsplit(origin)
        _ = parts.port  # raises on a malformed port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return False
    netloc = parts.netloc.lower()
    if parts.scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]
    if parts.scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    req_host = host.strip().lower()
    if req_host.endswith(":443"):
        req_host = req_host[:-4]
    public = config.public_hosts()
    if netloc != req_host:
        # A reverse proxy that rewrites Host to the address it connects to still serves the public origin.
        return parts.scheme == "https" and netloc in public
    if netloc in public:
        return parts.scheme == "https"
    return True


def bearer(request) -> str | None:
    """The token of a native client: the Authorization header, or the WebSocket sub-protocol `ham.token.<token>`."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() == "bearer":
        return token.strip()
    if request.path == "/ws":
        for proto in request.headers.get("Sec-WebSocket-Protocol", "").split(","):
            if proto.strip().startswith("ham.token."):
                return proto.strip()[len("ham.token."):]
    return None


CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "media-src 'self' blob:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'self'")


@web.middleware
async def guard(request: web.Request, handler):
    port = request.app.get("port")
    if not host_ok(request.headers.get("Host"), port):
        return web.Response(status=421, text=(
            "This address is not allowed yet. Open Hermes Agent Manager on the computer it runs on and add the address "
            "under Settings, Server (or set HAM_PUBLIC_HOST).\n"))
    upgrade = request.headers.get("Upgrade", "").lower() == "websocket"
    native = request.path == "/api/token" or bearer(request) is not None
    if (request.method not in SAFE_METHODS or upgrade) and not native:
        if not origin_ok(request.headers.get("Origin"), port, request.headers.get("Host")):
            return web.json_response({"error": "origin not allowed"}, status=403)
        if not upgrade and request.headers.get("X-HAM-Request") != "1":
            return web.json_response({"error": "missing X-HAM-Request header"}, status=403)
    resp = await handler(request)
    resp.headers.setdefault("Content-Security-Policy", CSP)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    resp.headers.setdefault("Permissions-Policy", "camera=(), geolocation=(), microphone=(self)")
    if request.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp
