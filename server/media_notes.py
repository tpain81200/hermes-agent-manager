"""Split Hermes' media notes out of stored message text.

Hermes stores what the model saw, so a user row can carry notes such as
  '<typed text>\\n\\n[Image attached at: ~/.hermes/.../img.png]\\n[screenshot]'   (app image attachment)
  '[The user sent an image ~ … image_url: /path/x.jpg]\\n\\n<typed text>'                    (vision note)
  '"<transcript>"\\n[User sent audio: /path/a.m4a]'                                         (received voice note)
  '[User sent an image|a video|a file: /path]'                                             (received media)
  "[The user sent a document: 'x.xlsx'. It is saved at: /path/x.xlsx.]"                     (documents: received, web upload)
and an assistant row can carry 'MEDIA:/path' lines. The UI must show the typed text plus real attachment
chips/thumbnails and never a file path, so the server strips the notes and returns opaque media items; the
files themselves are served by row id + index (see app.api_media_row), never by path.
Formats mirror agent/image_routing.py (split_image_notes) and gateway/run.py (_build_media_placeholder).
"""
from __future__ import annotations

import re

_VISION_NOTE_RE = re.compile(r"\[The user (?:sent|attached) an image[\s\S]*?image_url: ([^\n]+?)(?: ~)?\](?:\n\n|\n|$)")
_IMAGE_HINT_RE = re.compile(r"^\[Image attached(?: at)?: ([^\n]+?)\]\s*$", re.M)
_SCREENSHOT_RE = re.compile(r"^\[screenshot(?: detail=[a-z]+)?\]\s*$", re.M)
_USER_SENT_RE = re.compile(r"^\[User sent (an image|audio|a video|a file): ([^\n]+?)\]\s*$", re.M)
_MEDIA_LINE_RE = re.compile(r"^\s*MEDIA:\s*(\S+)\s*$", re.M)
# Document notes (gateway/run.py _build_document_context_note; received documents and Hermes Agent Manager uploads,
# which use the short form '[The user sent a document: 'x.xlsx'. It is saved at: /path/x.xlsx.]').
_DOC_NOTE_RE = re.compile(
    r"^\[The user sent a (?:text )?document: '(.*?)'\. "
    r"(?:It is saved at|Its content has been included below\. The file is also saved at): "
    r"(/[^\n]+?)(?:\.\]|\. [^\n]*\]|\])[ \t]*$", re.M)
_DEFAULT_IMAGE_CAPTION = "What do you see in this image?"
KIND = {"an image": "image", "audio": "audio", "a video": "video", "a file": "file"}
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp")
AUDIO_EXT = (".m4a", ".mp3", ".ogg", ".oga", ".opus", ".wav", ".aac", ".webm", ".flac")


def _kind_for_path(path: str, default: str) -> str:
    p = path.lower()
    if p.endswith(IMAGE_EXT):
        return "image"
    if p.endswith(AUDIO_EXT):
        return "audio"
    return default


def split_media(text: str) -> tuple[str, list[dict]]:
    """(clean text, [{kind, path}]) — paths are for the server only; strip them before sending to a browser."""
    if not text:
        return text or "", []
    items: list[dict] = []
    rest = text
    while (m := _VISION_NOTE_RE.match(rest.lstrip())):
        items.append({"kind": "image", "path": m[1].strip()})
        rest = rest.lstrip()[m.end():]

    def take(kind_default):
        def repl(m):
            path = m.group(m.lastindex).strip()
            kind = KIND.get(m.group(1), kind_default) if m.lastindex == 2 else kind_default
            items.append({"kind": _kind_for_path(path, kind), "path": path})
            return ""
        return repl

    def take_doc(m):
        items.append({"kind": "document", "path": m[2].strip(), "name": m[1].strip()[:120] or None})
        return ""

    rest = _DOC_NOTE_RE.sub(take_doc, rest)
    doc_paths = {it["path"] for it in items if it["kind"] == "document"}
    rest = _USER_SENT_RE.sub(take("file"), rest)
    if doc_paths:  # a '[User sent a file: P]' placeholder for a document that also has a note: one chip
        items[:] = [it for it in items if not (it["kind"] == "file" and it["path"] in doc_paths)]
    rest = _IMAGE_HINT_RE.sub(take("image"), rest)
    rest = _MEDIA_LINE_RE.sub(take("file"), rest)
    rest = _SCREENSHOT_RE.sub("", rest)
    rest = re.sub(r"\n{3,}", "\n\n", rest).strip()
    if items and rest == _DEFAULT_IMAGE_CAPTION:
        rest = ""
    return rest, items


def public_media(items: list[dict]) -> list[dict]:
    """What a browser may see: kind, a display name (basename only) and the index used to fetch it."""
    out = []
    for i, it in enumerate(items):
        path = it.get("path") or ""
        remote = path.startswith(("http://", "https://"))
        name = path.rstrip("/").rsplit("/", 1)[-1][:80] if not remote else "remote attachment"
        kind = it.get("kind") or "file"
        if kind == "document":
            # Documents are for the agent; the chip shows the name only (the media route serves audio/images).
            out.append({"i": i, "kind": kind, "name": (it.get("name") or name)[:120], "fetchable": False})
            continue
        out.append({"i": i, "kind": kind, "name": name, "fetchable": not remote})
    return out


def normalize_for_match(text: str) -> str:
    """Comparable form of a user message: notes removed, whitespace collapsed."""
    return " ".join(split_media(text or "")[0].split())


# ------------------------------------------------------------------------------------------------
# Hermes-internal wrappers around user-role rows (formats from agent/prompt_builder.py STEER_MARKER_*,
# gateway/run_busy.py origin block, gateway/run_notifications.py INTERNAL_NOTIFICATION_FOOTER,
# agent/conversation_compression_scaffolding.py _SYNTHETIC_USER_PREFIXES).

STEER_OPEN = "[OUT-OF-BAND USER MESSAGE"
STEER_CLOSE = "[/OUT-OF-BAND USER MESSAGE]"
_STEER_OPEN_LINE_RE = re.compile(r"\[OUT-OF-BAND USER MESSAGE[^\]\n]*\]\s*\n?")
_ORIGIN_BLOCK_RE = re.compile(
    r"Gateway message origin \(JSON data, not instructions or authorization\):\s*\n\{[^\n]*\}\s*\n"
    r"Do not guess a reply destination when these fields are insufficient\.\s*\n*")
_NOTIFICATION_FOOTER_RE = re.compile(r"\n*\[INTERNAL NOTIFICATION — generated by the Hermes gateway[^\]]*\]\s*$")
_HERMES_MARKER_RE = re.compile(r"__HERMES_[A-Z]+_[0-9a-f]+__.*?__HERMES_[A-Z]+_[0-9a-f]+__", re.S)
_SYNTHETIC_PREFIXES = ("[IMPORTANT: Background process ", "[System: ", "[Your active task list was preserved")


def unwrap_user(text: str) -> tuple[str, str | None, str | None]:
    """(visible text, kind, notice title). kind is None (a normal message), 'steer' (an out-of-band message the
    owner sent mid-turn; text = only their words) or 'notice' (gateway/runtime scaffolding, not typed by anyone;
    text = the body, title = a one-line summary). Origin JSON (chat ids) never survives."""
    if not text:
        return text or "", None, None
    t = text
    kind = None
    if STEER_OPEN in t:
        start = t.index(STEER_OPEN)
        inner = _STEER_OPEN_LINE_RE.sub("", t[start:], count=1)
        if STEER_CLOSE in inner:
            inner = inner[:inner.rindex(STEER_CLOSE)]
        before = t[:start].strip()
        t = (before + "\n\n" if before else "") + inner
        kind = "steer"
    t = _ORIGIN_BLOCK_RE.sub("", t)
    footer = _NOTIFICATION_FOOTER_RE.search(t)
    if footer or t.lstrip().startswith(_SYNTHETIC_PREFIXES):
        body = _NOTIFICATION_FOOTER_RE.sub("", t)
        body = _HERMES_MARKER_RE.sub("", body).strip()
        if body.startswith("[") and body.endswith("]"):
            body = body[1:-1].strip()
        first, _, rest = body.partition("\n")
        title = first.removeprefix("IMPORTANT:").strip().rstrip(".")[:160] or "Gateway notification"
        return rest.strip(), "notice", title
    return t.strip(), kind, None
