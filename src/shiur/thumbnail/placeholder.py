"""Stand-in thumbnail until the real thumbnail system exists.

With FFmpeg available it grabs a frame from the video; otherwise (or if that fails) it writes a
plain 1280x720 PNG. Either way the result passes the same contract checks as a real thumbnail, and
the approval email labels it as a placeholder.
"""

from __future__ import annotations

import struct
import subprocess
import zlib
from pathlib import Path

from .contract import REQUIRED_SIZE, ThumbnailError, ThumbnailRequest, ThumbnailResult, image_info


def solid_png(width: int, height: int, rgb: tuple[int, int, int] = (32, 48, 80)) -> bytes:
    """A valid single-colour PNG made with the standard library only."""
    row = b"\x00" + bytes(rgb) * width
    raw = row * height

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def frame_grab_command(ffmpeg: str, video: str, seconds: float, out_path: str) -> list[str]:
    """One frame at `seconds`, scaled and padded to exactly 1280x720."""
    width, height = REQUIRED_SIZE
    fit = f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{seconds:.2f}", "-i", video,
            "-frames:v", "1", "-vf", fit, out_path]


class PlaceholderThumbnailProvider:
    def __init__(self, ffmpeg: str | None = None, frame_at_seconds: float = 120.0) -> None:
        self.ffmpeg = ffmpeg
        self.frame_at_seconds = frame_at_seconds

    def generate(self, request: ThumbnailRequest) -> ThumbnailResult | ThumbnailError:
        folder = Path(request.output_dir)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"placeholder_r{request.revision}.png"
            if self.ffmpeg and Path(request.video_path).is_file():
                grabbed = subprocess.run(
                    frame_grab_command(self.ffmpeg, request.video_path, self.frame_at_seconds, str(target)),
                    capture_output=True, timeout=120,
                )
                if grabbed.returncode == 0 and target.exists():
                    kind, width, height = image_info(target)
                    if (width, height) == REQUIRED_SIZE:
                        return ThumbnailResult(request.request_id, target, kind)
            target.write_bytes(solid_png(*REQUIRED_SIZE))
            return ThumbnailResult(request.request_id, target, "png")
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return ThumbnailError(request.request_id, f"placeholder failed: {exc}")
