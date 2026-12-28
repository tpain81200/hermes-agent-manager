"""Web document uploads (spreadsheets, PDFs, Office files, plain text) for Hermes chats.

The gateway's prompt.submit only admits image attachments, so documents take the route Hermes' own messaging
adapters use for a document: the bytes are saved in the target profile's document cache
(<profile home>/cache/documents/native-inputs/<random 64-hex dir>/<sanitised name>) and the message text carries
the document note Hermes writes for a received document (gateway/run.py _build_document_context_note), reduced to
its name + path sentence:

    [The user sent a document: 'Q3 plan.xlsx'. It is saved at: ~/.hermes/cache/documents/native-inputs/<hex>/Q3 plan.xlsx.]

(text formats say "a text document", as Hermes does for text/* MIME types). The note never carries instructions;
the agent reads the file with its own tools. Nothing here opens, parses or executes the file: it is decoded from
base64, checked against an extension whitelist, a size cap and (for zip/PDF formats) the leading magic bytes,
and written once with O_EXCL under the profile's native-inputs folder.
"""
from __future__ import annotations

import os
import re
import secrets
from pathlib import Path

from . import config

MAX_DOC_BYTES = 25 * 1024 * 1024
# base64 inflates by 4/3; plus the JSON envelope (profile, filename, ...).
MAX_DOC_REQUEST = MAX_DOC_BYTES * 4 // 3 + 64 * 1024
NAME_MAX = 120

# extension -> (label used in the note, required leading bytes or None)
_ZIP = (b"PK\x03\x04",)
DOC_TYPES: dict[str, tuple[str, tuple[bytes, ...] | None]] = {
    ".xlsx": ("document", _ZIP), ".xlsm": ("document", _ZIP), ".ods": ("document", _ZIP),
    ".docx": ("document", _ZIP), ".pptx": ("document", _ZIP),
    ".xls": ("document", None),   # BIFF/OLE2, but bank/web exports are often HTML or XML named .xls
    ".pdf": ("document", (b"%PDF",)),
    ".csv": ("text document", None), ".tsv": ("text document", None), ".txt": ("text document", None),
    ".md": ("text document", None), ".json": ("text document", None),
}
DOC_EXTS = tuple(sorted(DOC_TYPES))

_UNSAFE_CHARS = re.compile(r"[^\w.\- ]")  # same character class Hermes uses for document display names
HEX_DIR_RE = re.compile(r"^[0-9a-f]{64}$")


class DocumentError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def sanitize_filename(raw: str) -> str:
    """A safe basename: no directory parts, no control/odd characters, no leading dots, length-capped,
    extension preserved. Raises DocumentError if nothing usable is left or the extension is not allowed."""
    if not isinstance(raw, str):
        raise DocumentError("invalid file name")
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]      # drop any path the browser (or anyone) put in
    name = "".join(ch for ch in name if ch.isprintable())
    name = _UNSAFE_CHARS.sub("_", name).strip(" .")      # trailing dots/spaces too (Windows-made names)
    name = name.lstrip(".-_ ")
    stem, dot, ext = name.rpartition(".")
    ext = ("." + ext).lower() if dot else ""
    if ext not in DOC_TYPES:
        raise DocumentError(f"file type not allowed (allowed: {', '.join(DOC_EXTS)})", 415)
    stem = re.sub(r"\s+", " ", stem).strip(" .") or "document"
    stem = stem[: max(1, NAME_MAX - len(ext))].rstrip(" .") or "document"
    return stem + ext


def native_inputs_dir(profile: str) -> Path:
    return config.profile_home(profile) / "cache" / "documents" / "native-inputs"


def attachment_line(label: str, name: str, path: str) -> str:
    return f"[The user sent a {label}: '{name}'. It is saved at: {path}.]"


def save_document(profile: str, filename: str, data: bytes) -> dict:
    """Write *data* to <profile>/cache/documents/native-inputs/<random>/<name>; returns
    {name, size, line} (the line holds the server path and goes into the message text)."""
    if profile not in config.PROFILES and profile not in config.AGENT_PROFILES:
        raise DocumentError("unknown profile")
    name = sanitize_filename(filename)
    ext = "." + name.rsplit(".", 1)[-1].lower()
    label, magic = DOC_TYPES[ext]
    if not data:
        raise DocumentError("the file is empty")
    if len(data) > MAX_DOC_BYTES:
        raise DocumentError(f"file too large ({MAX_DOC_BYTES // (1024 * 1024)} MB max)", 413)
    if magic and not data.startswith(magic):
        raise DocumentError(f"this does not look like a real {ext} file", 415)
    home = config.profile_home(profile)
    if not home.is_dir():
        raise DocumentError("profile has no Hermes home", 404)
    root = native_inputs_dir(profile)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    real_root = root.resolve(strict=True)
    # The store must really be this profile's own folder (no symlink planted to elsewhere).
    if real_root != (home.resolve() / "cache" / "documents" / "native-inputs"):
        raise DocumentError("document cache is not where it should be", 500)
    for _ in range(5):
        hexdir = secrets.token_hex(32)
        target_dir = real_root / hexdir
        try:
            target_dir.mkdir(mode=0o700)
            break
        except FileExistsError:
            continue
    else:
        raise DocumentError("could not allocate a folder", 500)
    target = target_dir / name
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        target_dir.rmdir()
        raise
    # The note names the path as the profile spells it (unresolved), like Hermes' own notes do.
    shown = native_inputs_dir(profile) / hexdir / name
    return {"name": name, "size": len(data), "kind": label, "line": attachment_line(label, name, str(shown))}
