"""Shorts contract, version 1: the doorway for a separate Shorts system.

The Shorts system is its own project. It is given everything this pipeline knows about a finished
lesson and returns the clips it made; this pipeline never cuts or uploads a Short itself (yet).

  request.json   {"contract": 1, "request_id", "lesson_code", "title", "video_path", "raw_video_path",
                  "transcript_path", "intro_seconds", "cut_start", "cut_end", "moments": [...],
                  "rabbi", "series", "output_dir", "outro_path"}
  response.json  {"contract": 1, "request_id", "status": "ok" | "error",
                  "clips": [{"path", "title", "start", "end"}], "error": "message or null"}

Times: `video_path` is the finished video (intro + the lesson + outro); `raw_video_path` is the recording
as it came from the phone and `transcript_path` is the word-timed transcript of THAT recording
(`transcript.json`: segments with words, on the raw timeline). A moment has both timelines:
`start`/`end` on the finished video and `raw_start`/`raw_end` on the recording
(raw = finished - intro_seconds + cut_start). `moments` are only the AI's suggestions: the Shorts system
may ignore them and choose by itself from the transcript. `outro_path` (absolute, or null) is the vertical
clip to put at the end of every Short (`[shorts] outro_path` in config.toml).

An accepted clip is a real file inside `output_dir`. Anything else becomes a `ShortsError` VALUE:
a Shorts problem never touches the lesson.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping

CONTRACT_VERSION = 1
MAX_CLIPS = 10
CLIP_SUFFIXES = {".mp4", ".mov", ".m4v"}


@dataclass(frozen=True)
class Moment:
    start: float  # on the finished video
    end: float
    raw_start: float  # on the recording
    raw_end: float
    title: str = ""
    why: str = ""


@dataclass(frozen=True)
class ShortsRequest:
    request_id: str
    lesson_code: str
    title: str | None
    video_path: str
    raw_video_path: str | None
    transcript_path: str | None
    intro_seconds: float
    cut_start: float
    cut_end: float
    output_dir: str
    moments: tuple[Moment, ...] = ()
    rabbi: str | None = None
    series: str | None = None
    outro_path: str | None = None  # the closing clip of every Short; None = none

    def to_json(self) -> str:
        data = asdict(self)
        data["moments"] = [asdict(m) for m in self.moments]
        return json.dumps({"contract": CONTRACT_VERSION, **data}, ensure_ascii=False, indent=2)


@dataclass(frozen=True)
class Clip:
    path: Path
    title: str
    start: float | None = None  # on the finished video, when the system says where the clip came from
    end: float | None = None


@dataclass(frozen=True)
class ShortsResult:
    request_id: str
    clips: tuple[Clip, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ShortsError:
    request_id: str
    message: str


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def validate_response(raw: Any, request: ShortsRequest) -> ShortsResult | ShortsError:
    """Check a response.json against the request. Never raises."""
    rid = request.request_id

    def fail(message: str) -> ShortsError:
        return ShortsError(rid, message)

    if not isinstance(raw, Mapping):
        return fail("response is not an object")
    if raw.get("contract") != CONTRACT_VERSION:
        return fail(f"unsupported contract version {raw.get('contract')!r}")
    if raw.get("request_id") != rid:
        return fail("response is for a different request")
    if raw.get("status") == "error":
        return fail(str(raw.get("error") or "the Shorts system reported an error"))
    if raw.get("status") != "ok":
        return fail(f"unknown status {raw.get('status')!r}")
    items = raw.get("clips")
    if not isinstance(items, list):
        return fail("no clips list")
    if len(items) > MAX_CLIPS:
        return fail(f"too many clips ({len(items)}; at most {MAX_CLIPS})")
    try:
        folder = Path(request.output_dir).resolve()
    except OSError as exc:
        return fail(f"bad output folder: {exc}")
    clips: list[Clip] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str) or not item["path"]:
            return fail(f"clip {index} has no path")
        try:
            path = Path(item["path"]).resolve()
            if folder not in path.parents:
                return fail(f"clip {index} is outside the output folder")
            if path.suffix.lower() not in CLIP_SUFFIXES:
                return fail(f"clip {index} is not a video file ({path.suffix or 'no extension'})")
            if not path.is_file() or path.stat().st_size == 0:
                return fail(f"clip {index} does not exist or is empty")
        except OSError as exc:
            return fail(f"clip {index} is unreadable: {exc}")
        title = item.get("title")
        clips.append(Clip(path, title.strip() if isinstance(title, str) else "", _number(item.get("start")), _number(item.get("end"))))
    return ShortsResult(rid, tuple(clips))
