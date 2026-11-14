"""Interfaces between the pipeline and the outside world.

Every external system sits behind one of these, with a local fake for building and testing
(see `shiur.fakes`). Signatures for adapters that arrive in later phases are first drafts and
may be refined in their phase; nothing implements them yet.
"""

from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
from typing import Any, Protocol

from .approval.policy import Envelope
from .models import RemoteVideo, Transcript


class DeviceSource(Protocol):
    """The iPhone (Phase 2)."""

    def list_videos(self) -> list[RemoteVideo]: ...

    def copy(self, video: RemoteVideo, dest: Path, resume_from: int = 0) -> None: ...


class Transcriber(Protocol):
    """Hebrew speech to text with word timestamps (Phase 3)."""

    def transcribe(self, wav_path: Path, out_json: Path) -> Transcript: ...


class LLM(Protocol):
    """Claude, asked for schema-checked JSON (Phases 4, 5b, 6, 10)."""

    def complete_json(self, prompt: str, schema: dict[str, Any], *, model: str | None = None) -> dict[str, Any]: ...


class ThumbnailProvider(Protocol):
    """Request and response are the JSON contract v1 from PLAN.md, section 2 (Phase 7)."""

    def generate(self, request: dict[str, Any]) -> dict[str, Any]: ...


class VideoHost(Protocol):
    """YouTube (Phase 8). Uploads are always private; publishing is a separate call."""

    def upload_private(self, lesson_code: str, path: Path) -> str:
        """The creating request itself must say private (YouTube defaults to public when the
        field is missing). The pipeline reads the privacy back afterwards, but that is only a
        second line of defence."""
        ...

    def find_by_code(self, lesson_code: str) -> str | None:
        """Video id of an earlier upload for this lesson, or None. Used to recover after a crash."""
        ...

    def privacy(self, video_id: str) -> str: ...

    def set_privacy(self, video_id: str, privacy: str) -> None: ...


class Mailbox(Protocol):
    """Gmail (Phase 9)."""

    def send(self, message: EmailMessage) -> bool:
        """Send once per Message-ID. Returns False if that Message-ID was already sent."""
        ...

    def has(self, message_id: str) -> bool: ...

    def fetch_new(self) -> list["Envelope"]:
        """Incoming mail not yet marked as read. Duplicates are harmless: the database refuses to
        process one Message-ID twice."""
        ...

    def mark_read(self, message_id: str) -> None: ...


class Archiver(Protocol):
    """OneDrive or another folder (Phase 15, optional)."""

    def store(self, src: Path, name: str) -> str: ...

    def verify(self, src: Path, name: str) -> bool: ...
