"""File helpers that make re-running a step safe, and files durable before the database
claims they exist."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

_MOVEFILE_REPLACE_EXISTING = 0x1
_MOVEFILE_WRITE_THROUGH = 0x8


def replace_durably(src: Path, dst: Path) -> None:
    """Rename `src` over `dst` and do not return until the rename itself is on disk.

    A plain `os.replace` can return while the rename is still only in memory; after a power
    cut the database could then know about a file whose name never appeared.
    """
    if os.name == "nt":
        import ctypes

        if not ctypes.windll.kernel32.MoveFileExW(
            str(src), str(dst), _MOVEFILE_REPLACE_EXISTING | _MOVEFILE_WRITE_THROUGH
        ):
            raise ctypes.WinError()
        return
    os.replace(src, dst)
    fd = os.open(dst.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write via a temp file and rename, so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    replace_durably(tmp, path)


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def fsync_file(path: Path) -> None:
    """Best-effort flush of a finished file (for example FFmpeg output) to disk."""
    try:
        with open(path, "r+b") as f:
            os.fsync(f.fileno())
    except OSError:
        pass  # missing files are reported by hashing; read-only files were not written by us


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
