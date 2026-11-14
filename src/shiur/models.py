"""Plain data types shared by all modules."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping, Sequence


class State(StrEnum):
    DISCOVERED = "DISCOVERED"
    COPIED = "COPIED"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    TRANSCRIBED = "TRANSCRIBED"
    TRIM_PLANNED = "TRIM_PLANNED"
    EDITED = "EDITED"
    UPLOADED_PRIVATE = "UPLOADED_PRIVATE"
    READY_FOR_REVIEW = "READY_FOR_REVIEW"
    AWAITING_REPLY = "AWAITING_REPLY"
    REVISING = "REVISING"
    PUBLISH_APPROVED = "PUBLISH_APPROVED"
    PUBLISHED = "PUBLISHED"


@dataclass(frozen=True)
class Lesson:
    """One row of the `lessons` table.

    `state` is the last committed state. A failing step does not change it; the failure is
    recorded in `attempts` / `next_retry_at` / `last_error`, and `status` becomes
    "needs_attention" once retries are exhausted or the error is permanent.
    """

    id: int
    code: str
    state: State
    status: str
    archive_state: str
    youtube_video_id: str | None
    chosen_title: str | None
    playlist_id: str | None
    attempts: int
    next_retry_at: float | None
    last_error: str | None
    data: dict[str, Any]
    created_at: float
    updated_at: float

    @classmethod
    def from_row(cls, r: Mapping[str, Any]) -> "Lesson":
        return cls(
            id=r["id"],
            code=r["code"],
            state=State(r["state"]),
            status=r["status"],
            archive_state=r["archive_state"],
            youtube_video_id=r["youtube_video_id"],
            chosen_title=r["chosen_title"],
            playlist_id=r["playlist_id"],
            attempts=r["attempts"],
            next_retry_at=r["next_retry_at"],
            last_error=r["last_error"],
            data=json.loads(r["data"]),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )


@dataclass(frozen=True)
class ArtifactSpec:
    """A file a step produced. The hash is computed at commit time unless given."""

    kind: str
    path: Path
    revision: int = 1
    sha256: str | None = None


@dataclass(frozen=True)
class StepResult:
    """What a step returns. Nothing is recorded until the orchestrator commits it."""

    new_state: State
    artifacts: Sequence[ArtifactSpec] = ()
    updates: Mapping[str, Any] = field(default_factory=dict)
    data_updates: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RemoteVideo:
    """A video file on a source device (the iPhone)."""

    device_udid: str
    path: str
    size: int
    mtime: int


@dataclass(frozen=True)
class Transcript:
    language: str
    duration: float
    segments: tuple[dict[str, Any], ...]
