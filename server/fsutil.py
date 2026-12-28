"""Confined, atomic file writes with timestamped backups."""
from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

from . import config


class WriteError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def confined(path: Path, root: Path) -> Path:
    """Resolve *path* and require it to live inside *root* (symlinks resolved on both sides).

    A path whose resolved location leaves *root* (e.g. a skill directory that is a symlink to another
    repository) is refused, so nothing is ever written through a symlink to outside the root."""
    root_r = root.resolve(strict=True)
    path_r = path.resolve(strict=False)
    try:
        path_r.relative_to(root_r)
    except ValueError:
        raise WriteError("path is outside the allowed directory (symlinked or traversal)", 403)
    # Every existing component between root and the target must be a real directory, not a symlink.
    cur = path.absolute()
    while True:
        if cur.exists() and cur.is_symlink():
            raise WriteError("path goes through a symlink; refusing to write", 403)
        if cur.parent == cur or cur == root.absolute():
            break
        cur = cur.parent
    return path_r


def backup(src: Path, label: str) -> Path | None:
    if not src.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in label)[:150]
    dest_dir = config.BACKUP_DIR / stamp[:8]
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    dest = dest_dir / f"{stamp}-{safe}"
    n = 1
    while dest.exists():
        dest = dest_dir / f"{stamp}-{n}-{safe}"
        n += 1
    shutil.copy2(src, dest)
    os.chmod(dest, 0o600)
    return dest


def backup_name(dest: Path | None) -> str | None:
    """How a backup is called in answers: its path below the backups folder, which can be anywhere."""
    return f"backups/{dest.relative_to(config.BACKUP_DIR)}" if dest else None


def atomic_write(path: Path, text: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if mode is None:
        try:
            mode = path.stat().st_mode & 0o777
        except FileNotFoundError:
            mode = 0o644
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".ham-tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def move_to_backup(path: Path, label: str) -> Path:
    """'Delete' by moving into the backups folder (nothing is ever destroyed)."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest_dir = config.BACKUP_DIR / stamp[:8] / f"{stamp}-deleted-{label}"
    dest_dir.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.move(str(path), str(dest_dir))
    return dest_dir
