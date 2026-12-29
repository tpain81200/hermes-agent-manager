"""The app (Hermes Agent Manager) as a chat platform of Hermes. Copied into an agent's plugins folder by `./ham platform on`.

What the agent sends to its owner (replies, reports, files, "back online") is kept as one small file each in this plugin's
data folder, so nothing is lost while the app is stopped; the app picks it up there (server/platform.py, docs/PLATFORM.md).
There is one chat, `owner`. Any other target is refused.

Nothing can be said to the agent through this plugin: what the owner writes goes through the app, its sign-in and the
Hermes gateway. The only thing it ever hands to Hermes is the fixed OPENING below. Hermes returns results of background
work only to a conversation that was opened through its platform. The opening does that; no model sees it.
"""
import asyncio
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from hermes_sdk import Plugin, turn
from hermes_sdk.hooks import BlockTurn
from hermes_sdk.platform import ChatInfo, Inbound, Platform, PlatformTraits, Receipt

NAME, OWNER = "ham", "owner"
OPENING = "[Hermes Agent Manager opened this conversation]"
OPENED = "This conversation is now in the app."
KEEP_S = 30 * 86400          # what was sent stays this long
LOOK_S = 1.0
MAX_FILE = 200 * 1024 * 1024

plugin = Plugin()


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _keep_file(root: Path, uid: str, media) -> dict:
    """A copy, because agents often clean up what they made."""
    if media.kind.endswith("_url"):
        return {"kind": "image", "url": media.source, "name": media.filename or "image"}
    src = Path(media.source)
    name = (media.filename or src.name).replace("/", "_")[-120:]
    if src.stat().st_size > MAX_FILE:
        raise ValueError("the file is larger than 200 MB")
    folder = root / "files" / uid
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copyfile(src, folder / name)
    os.chmod(folder / name, 0o600)
    return {"kind": "voice" if media.is_voice else media.kind, "name": name, "file": f"{uid}/{name}", "source": str(src)}


def _prune(root: Path) -> None:
    old = time.time() - KEEP_S
    for p in [*(root / "outbox").glob("*.json"), *(root / "files").glob("*")]:
        try:
            if p.stat().st_mtime < old:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass


def deliver(root: Path, m) -> Receipt:
    if m.chat_id != OWNER:
        return Receipt(success=False, error="not sent: this agent only reaches its owner, through the app")
    uid = uuid.uuid4().hex
    meta = dict(m.metadata or {})
    ask = bool(meta.get("is_approval_prompt"))
    if m.interim and not ask or m.text.strip() in ("", OPENED) and m.payload is None:
        return Receipt(success=True, message_id=uid)  # the app shows progress itself, live
    try:
        item = {"id": uid, "at": time.time(), "text": m.text, "reply_to": m.reply_to, "job_id": meta.get("job_id"),
                "ask": ask, "session_id": m.origin_session_id}
        if m.payload is not None:
            item["file"] = _keep_file(root, uid, m.payload)
        _write(root / "outbox" / f"{time.time_ns():020d}-{uid}.json", item)
    except (OSError, ValueError) as exc:
        return Receipt(success=False, error=f"not kept for the app: {exc}")
    return Receipt(success=True, message_id=uid)


class App:
    def __init__(self, services):
        self.root, self.task = Path(services.data_dir), None

    async def connect(self, dispatch, *, report_failure, is_reconnect):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        await asyncio.to_thread(_prune, self.root)
        self.task = asyncio.create_task(self._openings(dispatch))
        return True

    async def _openings(self, dispatch):
        """The app asks for an opening by leaving an empty file `open` (what is in it does not matter)."""
        ask = self.root / "open"
        while True:
            if ask.exists():
                ask.unlink(missing_ok=True)
                await dispatch(Inbound(chat_id=OWNER, user_id=OWNER, chat_name="App", user_name="Owner", text=OPENING,
                                       message_id=uuid.uuid4().hex, allow_gateway_control=False))
            await asyncio.sleep(LOOK_S)

    async def disconnect(self):
        if self.task:
            self.task.cancel()

    async def send(self, m):
        return await asyncio.to_thread(deliver, self.root, m)

    async def get_chat_info(self, chat_id):
        return ChatInfo(name="App", kind="dm")


@plugin.on(turn.before_start)
def opened(ctx, event):
    if event.platform == NAME and isinstance(event.user_message, str) and event.user_message.strip().endswith(OPENING):
        return BlockTurn(OPENED)
    return None


def configured(services) -> bool:
    """The main profile can have this plugin only so that Hermes knows the platform when it starts; then it has no chat here."""
    try:
        lines = (Path(services.profile_home) / ".env").read_text("utf-8").splitlines()
    except OSError:
        return False
    return any(x.strip().removeprefix("export ").startswith("HAM_HOME_CHANNEL=") for x in lines)


async def standalone(services, m):  # a scheduled job or `hermes send` while the gateway is down
    return await asyncio.to_thread(deliver, Path(services.data_dir), m)


plugin.platform(Platform(
    name=NAME, label="App", available=lambda: True, configured=configured, create=App, standalone_send=standalone,
    parse_target=lambda t: (OWNER, None) if t.strip().lower() in (OWNER, "me") else None,
    home_channel_env="HAM_HOME_CHANNEL", allowed_users_env="HAM_ALLOWED_USERS", allowlist_suppresses_pairing=True,
    env_enable_credentials=("HAM_HOME_CHANNEL",),
    traits=PlatformTraits(
        display_tier="minimal", supports_message_editing=False, supports_code_blocks=True, pii_safe=True,
        platform_hint="You are talking with your owner in the Hermes Agent Manager app, on a phone or a computer. Markdown is "
                      "shown, code blocks too. To hand over a file, picture or sound, put MEDIA:/absolute/path on a line of its own.")))
