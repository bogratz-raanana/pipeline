"""Thumbnail contract, version 1.

The thumbnail system (a separate project, Canva-based) receives a request and returns a response:

  request.json   {"contract": 1, "request_id", "lesson_code", "video_path", "transcript_path",
                  "rabbi", "series", "output_dir", "revision", "feedback"}
  response.json  {"contract": 1, "request_id", "status": "ok" | "error",
                  "thumbnail_path": "...jpg|png", "error": "message or null"}

An accepted image is a real JPEG or PNG, exactly 1280x720, inside `output_dir`, under the size
limit. Anything else becomes a `ThumbnailError` VALUE: a thumbnail problem never stops a lesson,
the placeholder is used and the approval email says so.
"""

from __future__ import annotations

import json
import struct
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping

CONTRACT_VERSION = 1
REQUIRED_SIZE = (1280, 720)
MAX_BYTES = 2 * 1024 * 1024  # conservative; YouTube's own limit is larger


@dataclass(frozen=True)
class ThumbnailRequest:
    request_id: str
    lesson_code: str
    video_path: str
    transcript_path: str | None
    rabbi: str | None
    series: str | None
    output_dir: str
    revision: int = 1
    feedback: str | None = None  # why the previous thumbnail was rejected, in the owner's words

    def to_json(self) -> str:
        return json.dumps({"contract": CONTRACT_VERSION, **asdict(self)}, ensure_ascii=False, indent=2)


@dataclass(frozen=True)
class ThumbnailResult:
    request_id: str
    path: Path
    kind: str  # "jpeg" or "png"


@dataclass(frozen=True)
class ThumbnailError:
    request_id: str
    message: str


def image_info(path: Path) -> tuple[str, int, int]:
    """(kind, width, height) read from the file's own header. Raises ValueError if it is neither a
    PNG nor a JPEG: the extension is never trusted."""
    data = Path(path).read_bytes()
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return "png", width, height
    if data[:2] == b"\xff\xd8":
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker == 0xFF:  # fill byte
                index += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # markers without a length
                index += 2
                continue
            (length,) = struct.unpack(">H", data[index + 2 : index + 4])
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start-of-frame
                height, width = struct.unpack(">HH", data[index + 5 : index + 9])
                return "jpeg", width, height
            index += 2 + length
    raise ValueError("not a PNG or JPEG image")


def validate_response(raw: Any, request: ThumbnailRequest) -> ThumbnailResult | ThumbnailError:
    """Check a response.json against the request. Never raises."""
    rid = request.request_id

    def fail(message: str) -> ThumbnailError:
        return ThumbnailError(rid, message)

    if not isinstance(raw, Mapping):
        return fail("response is not an object")
    if raw.get("contract") != CONTRACT_VERSION:
        return fail(f"unsupported contract version {raw.get('contract')!r}")
    if raw.get("request_id") != rid:
        return fail("response is for a different request")
    if raw.get("status") == "error":
        return fail(str(raw.get("error") or "the thumbnail system reported an error"))
    if raw.get("status") != "ok":
        return fail(f"unknown status {raw.get('status')!r}")
    value = raw.get("thumbnail_path")
    if not isinstance(value, str) or not value:
        return fail("no thumbnail_path")
    try:
        path = Path(value).resolve()
        folder = Path(request.output_dir).resolve()
        if folder not in path.parents:
            return fail("the thumbnail is outside the output folder")
        if not path.is_file():
            return fail("the thumbnail file does not exist")
        size = path.stat().st_size
        if size > MAX_BYTES:
            return fail(f"the thumbnail is too large ({size} bytes)")
        kind, width, height = image_info(path)
    except (OSError, ValueError) as exc:
        return fail(f"unreadable thumbnail: {exc}")
    if (width, height) != REQUIRED_SIZE:
        return fail(f"the thumbnail is {width}x{height}, not {REQUIRED_SIZE[0]}x{REQUIRED_SIZE[1]}")
    return ThumbnailResult(rid, path, kind)
