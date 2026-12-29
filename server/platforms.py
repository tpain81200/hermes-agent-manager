"""Which Hermes session sources are chat apps, and what they are called. New ones work without a change here: any
source that is not one of Hermes' own surfaces counts as a chat app."""
from __future__ import annotations

import re

LABELS = {
    "ham": "App",
    "signal": "Signal", "telegram": "Telegram", "slack": "Slack", "discord": "Discord", "whatsapp": "WhatsApp",
    "whatsapp_cloud": "WhatsApp", "matrix": "Matrix", "mattermost": "Mattermost", "email": "Email", "sms": "SMS",
    "bluebubbles": "iMessage", "photon": "iMessage", "teams": "Teams", "msteams": "Teams", "line": "LINE", "weixin": "WeChat", "wecom": "WeCom",
    "qqbot": "QQ", "feishu": "Feishu", "dingtalk": "DingTalk", "google_chat": "Google Chat",
}
# Hermes' own surfaces and machine sources: never a chat app.
OWN = {"", "local", "unknown", "cli", "tui", "gui", "desktop", "webapp", "webui", "acp", "tool", "oneshot", "cron", "subagent",
       "a2a", "api", "api_server", "webhook", "msgraph_webhook", "kanban", "bot_room", "relay", "homeassistant", "background"}
# Own surfaces whose open conversations can be continued from here.
CONTINUABLE = {"local", "cli", "tui", "gui", "desktop", "webapp", "webui"}
NAME_RE = re.compile(r"^[a-z0-9_-]{1,40}$")


def is_chat(source) -> bool:
    return isinstance(source, str) and source not in OWN and bool(NAME_RE.match(source))


def label(source: str) -> str:
    return LABELS.get(source) or str(source or "").replace("_", " ").title()
