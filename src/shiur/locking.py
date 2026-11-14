"""One orchestrator per data folder.

The action log and the compare-and-set commits assume a single worker. Two `shiur run`
processes (or a run alongside the Windows service) could otherwise both upload or send the same
email. The lock is held by the operating system, so it disappears by itself if the process dies.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import IO

from .errors import InstanceLocked


class InstanceLock:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._file: IO[bytes] | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if f.tell() == 0 and self.path.stat().st_size == 0:
                f.write(b"shiur lock\n")
                f.flush()
            f.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            f.close()
            raise InstanceLocked(
                f"another shiur process is already running on this data folder ({self.path})"
            ) from exc
        self._file = f

    def release(self) -> None:
        if self._file is None:
            return
        f, self._file = self._file, None
        try:
            f.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        finally:
            f.close()

    def __enter__(self) -> "InstanceLock":
        self.acquire()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()
