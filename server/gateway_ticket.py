"""Single-use tickets for the Hermes gateway on this machine.

The gateway has a control socket (~/.hermes/gateway.sock) that only this user can open. It tells where the gateway's
private loopback listener is (the port can change at every start) and mints tickets: 'interactive' for the session
WebSocket, 'native-http' for one REST request. A ticket lives 30 seconds, works once and is good for ONE profile, so
there is no token to store and the Hermes configuration needs no change.

One gateway can serve several profiles. A profile that runs its own separate gateway has its own socket in its home.
"""
from __future__ import annotations

import json
import os
import re
import socket
import stat

from . import config

WS_PROTOCOL = "hermes-gateway-v1"
WS_TICKET_PREFIX = "hermes-gateway-ticket."
HTTP_HEADER = "X-Hermes-Gateway-Ticket"
MAX_REPLY = 512 * 1024


class TicketError(Exception):
    pass


def _socket_path(home=None):
    path = (home or config.HERMES_HOME) / "gateway.sock"
    st = path.lstat()
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise TicketError("the Hermes control socket is not private to this user")
    return path


def available() -> bool:
    try:
        _socket_path()
        return True
    except (OSError, TicketError):
        return False


def _ask(verb: str, params: dict | None = None, home=None) -> dict:
    req = {"protocol": 1, "id": 1, "verb": verb, **({"params": params} if params else {})}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(8)
        s.connect(str(_socket_path(home)))
        s.sendall(json.dumps(req).encode() + b"\n")
        data = b""
        while b"\n" not in data:
            chunk = s.recv(65536)
            if not chunk or len(data) > MAX_REPLY:
                raise TicketError("the Hermes gateway gave no complete answer")
            data += chunk
    reply = json.loads(data.split(b"\n", 1)[0])
    if not isinstance(reply, dict) or reply.get("ok") is not True or not isinstance(reply.get("result"), dict):
        raise TicketError("the Hermes gateway refused the request")
    return reply["result"]


def _serves(who: dict, home: str) -> bool:
    rows = who.get("served_profiles")
    return not isinstance(rows, list) or any(home in (r, r.get("home") if isinstance(r, dict) else None,
                                                      r.get("profile_id") if isinstance(r, dict) else None) for r in rows)


def _gateway_for(profile: str) -> tuple[dict, object]:
    """(identity, home of the socket) of the gateway that serves *profile*."""
    own = config.profile_home(profile)
    want = str(own.resolve())
    problem = None
    for home in dict.fromkeys([config.HERMES_HOME, own]):
        try:
            who = _ask("identify", home=home)
            if _serves(who, want) or home == own:
                return who, home
        except (OSError, ValueError, TicketError) as exc:
            problem = problem or exc
    if problem:
        raise problem
    raise TicketError("the running Hermes gateway does not serve this agent")


def mint(purpose: str, profile: str = "default") -> tuple[str, str]:
    """(http://127.0.0.1:<port>, ticket) for one profile"""
    try:
        who, home = _gateway_for(profile)
        origin = str(who.get("api_origin") or "")
        if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", origin):
            raise TicketError("the Hermes gateway is still starting")
        got = _ask("session-ticket", {"profile_id": str(config.profile_home(profile).resolve()),
                                      "instance_id": who.get("instance_id"), "purpose": purpose}, home=home)
    except (OSError, ValueError) as exc:
        raise TicketError(f"the Hermes gateway is not running ({type(exc).__name__})") from None
    ticket = got.get("ticket")
    if not isinstance(ticket, str) or not ticket:
        raise TicketError("the Hermes gateway gave no ticket")
    return origin, ticket
