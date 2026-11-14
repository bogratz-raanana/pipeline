"""Fake YouTube: one JSON file per video in a folder.

Each file keeps a `history` of privacy values, so tests can prove that a video was uploaded once
and made public once, however many times the process was killed in between.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from ..fsutil import atomic_write_text


class FakeVideoHost:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, video_id: str) -> Path:
        return self.root / f"{video_id}.json"

    def _load(self, video_id: str) -> dict:
        return json.loads(self._path(video_id).read_text(encoding="utf-8"))

    def _save(self, video_id: str, record: dict) -> None:
        atomic_write_text(self._path(video_id), json.dumps(record, indent=2, sort_keys=True))

    def upload_private(self, lesson_code: str, path: Path) -> str:
        video_id = uuid.uuid4().hex[:12]
        self._save(
            video_id,
            {"code": lesson_code, "source": str(path), "history": ["private"]},
        )
        return video_id

    def find_by_code(self, lesson_code: str) -> str | None:
        for file in sorted(self.root.glob("*.json")):
            if json.loads(file.read_text(encoding="utf-8"))["code"] == lesson_code:
                return file.stem
        return None

    def privacy(self, video_id: str) -> str:
        return self._load(video_id)["history"][-1]

    def set_privacy(self, video_id: str, privacy: str) -> None:
        record = self._load(video_id)
        if record["history"][-1] != privacy:
            record["history"].append(privacy)
            self._save(video_id, record)
