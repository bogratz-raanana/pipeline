"""A folder standing in for the phone.

Used by tests and by `--fake` style runs, and handy for importing files copied by hand. It follows
the same `DeviceSource` rules as the real phone: read-only, paths are relative to the root,
copying can resume from a byte offset.
"""

from __future__ import annotations

import os
from pathlib import Path

from ..errors import RetryableError
from ..models import RemoteVideo

VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v"}
_CHUNK = 4 * 1024 * 1024


class FolderDevice:
    def __init__(self, root: Path, udid: str = "FOLDER-DEVICE") -> None:
        self.root = Path(root)
        self.udid = udid

    def connected(self) -> bool:
        """Like a phone being plugged in: the folder exists."""
        return self.root.is_dir()

    def list_videos(self) -> list[RemoteVideo]:
        if not self.root.is_dir():
            raise RetryableError(f"device folder not available: {self.root}")
        found: list[RemoteVideo] = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS:
                st = p.stat()
                found.append(
                    RemoteVideo(self.udid, p.relative_to(self.root).as_posix(), st.st_size, int(st.st_mtime))
                )
        return found

    def copy(self, video: RemoteVideo, dest: Path, resume_from: int = 0) -> None:
        """Append the bytes of `video` from `resume_from` onward to `dest`."""
        src = self.root / video.path
        try:
            with open(src, "rb") as fin, open(dest, "ab" if resume_from else "wb") as fout:
                if resume_from:
                    fout.truncate(resume_from)  # never trust bytes past the offset we agreed on
                    fout.seek(resume_from)
                    fin.seek(resume_from)
                while chunk := fin.read(_CHUNK):
                    fout.write(chunk)
                fout.flush()
                os.fsync(fout.fileno())
        except FileNotFoundError as e:
            raise RetryableError(f"{video.path} is no longer on the device") from e
