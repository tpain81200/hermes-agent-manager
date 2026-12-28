"""Redaction for anything that may contain secrets (logs, config) before it is shown in the UI."""
from __future__ import annotations

import logging
import re
import time

SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|apikey|token|secret|password|passwd|pwd|credential|auth|bearer|private[_-]?key|"
    r"client[_-]?secret|session[_-]?key|cookie|signing|webhook[_-]?url|dsn|access[_-]?key)",
    re.I,
)

_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{12,}"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)([?&](?:token|ticket|key|api_key|access_token|internal|signature|sig)=)[^&\s\"']+"),
     r"\1[REDACTED]"),
    (re.compile(r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|KEY|PASSWORD|PASS|AUTH)[A-Z0-9_]*)\s*[=:]\s*[^\s,;\"']+"),
     r"\1=[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), "sk-[REDACTED]"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}"), "sk-ant-[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "gh_[REDACTED]"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "xox-[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AKIA[REDACTED]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), "AIza[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[REDACTED-JWT]"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"), "[REDACTED-BOT-TOKEN]"),
    # Phone numbers in E.164 or common US formats.
    (re.compile(r"\+\d{7,15}\b"), "+[PHONE]"),
    (re.compile(r"\(?\b\d{3}\)?[ .-]\d{3}[ .-]\d{4}\b"), "[PHONE]"),
    # Long opaque high-entropy strings (base64/hex blobs >= 40 chars) — likely keys.
    (re.compile(r"\b[A-Za-z0-9_-]{43}\b(?=[^A-Za-z0-9_-]|$)"), "[REDACTED-43]"),
    (re.compile(r"\b[a-f0-9]{40,}\b"), "[REDACTED-HEX]"),
]


# Secrets registered while the app runs. They are held here, in this process's
# memory only, for a short while so that anything this app shows or logs masks them even if one leaked into a
# log line, a transcript or a tool output. Never persisted, never returned.
_LIVE_SECRETS: dict[str, float] = {}
LIVE_SECRET_TTL = 900.0
LIVE_MASK = "[REDACTED]"


def register_secret(value: str, ttl: float = LIVE_SECRET_TTL) -> None:
    if isinstance(value, str) and len(value) >= 3:
        _LIVE_SECRETS[value] = time.monotonic() + ttl
    _expire_secrets()


def _expire_secrets() -> None:
    now = time.monotonic()
    for k in [k for k, t in _LIVE_SECRETS.items() if t < now]:
        _LIVE_SECRETS.pop(k, None)


def mask_live_secrets(text: str) -> str:
    if not _LIVE_SECRETS or not isinstance(text, str):
        return text
    _expire_secrets()
    for value in sorted(_LIVE_SECRETS, key=len, reverse=True):
        if value in text:
            text = text.replace(value, LIVE_MASK)
    return text


def mask_live_tree(value):
    """mask_live_secrets over every string of a JSON-like structure (no-op, same object, when none are live)."""
    if not _LIVE_SECRETS:
        return value
    if isinstance(value, str):
        return mask_live_secrets(value)
    if isinstance(value, dict):
        return {k: mask_live_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_live_tree(v) for v in value]
    return value


def redact_text(text: str) -> str:
    text = mask_live_secrets(text)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class SecretLogFilter(logging.Filter):
    """Masks registered secrets in any log record (message and formatted arguments) before it is emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        if _LIVE_SECRETS:
            try:
                msg = record.getMessage()
            except Exception:  # noqa: BLE001
                return True
            masked = mask_live_secrets(msg)
            if masked != msg:
                record.msg, record.args = masked, None
            if record.exc_text:
                record.exc_text = mask_live_secrets(record.exc_text)
        return True


def install_log_filter() -> None:
    """Attach SecretLogFilter to every root handler (call after logging.basicConfig)."""
    root = logging.getLogger()
    for h in root.handlers:
        if not any(isinstance(f, SecretLogFilter) for f in h.filters):
            h.addFilter(SecretLogFilter())


def redact_tree(value, key: str = ""):
    """Return a copy of a parsed config tree with secret-looking keys and values replaced."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            ks = str(k)
            if SECRET_KEY_RE.search(ks) and not isinstance(v, (dict, list, bool)) and v not in (None, ""):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_tree(v, ks)
        return out
    if isinstance(value, list):
        return [redact_tree(v, key) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value
