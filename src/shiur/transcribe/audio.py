"""Pull 16 kHz mono audio out of a video with FFmpeg, safely and at low priority."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Iterator

from ..errors import PermanentError, RetryableError
from ..fsutil import replace_durably

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
_WAV_HEADER = 44


def build_command(ffmpeg: str, video: Path, out: Path, start: float | None, end: float | None) -> list[str]:
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]  # before -i: fast seek
    cmd += ["-i", str(video)]
    if end is not None:
        cmd += ["-t", f"{end - (start or 0.0):.3f}"]
    return cmd + ["-vn", "-sn", "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(out)]


@contextlib.contextmanager
def below_normal_priority() -> Iterator[None]:
    """Lower this process's priority for the duration (Windows); a no-op elsewhere."""
    if os.name != "nt":
        yield
        return
    import ctypes

    kernel = ctypes.windll.kernel32
    handle = kernel.GetCurrentProcess()
    old = kernel.GetPriorityClass(handle)
    kernel.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS)
    try:
        yield
    finally:
        if old:
            kernel.SetPriorityClass(handle, old)


def extract(video_path: Path, out_wav: Path, start: float | None = None, end: float | None = None) -> Path:
    """Write the audio (or the `start`..`end` seconds of it) to `out_wav`. Does no work if a
    finished file is already there; a crash leaves no partial `out_wav` (temp name, then rename)."""
    video_path, out_wav = Path(video_path), Path(out_wav)
    if start is not None and start < 0 or (end is not None and end <= (start or 0.0)):
        raise ValueError("extract: need 0 <= start < end")
    if out_wav.is_file() and out_wav.stat().st_size > _WAV_HEADER:
        return out_wav
    if not video_path.is_file():
        raise PermanentError(f"video not found: {video_path}")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise PermanentError("ffmpeg was not found; install FFmpeg, then retry the lesson")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_wav.with_name(out_wav.stem + ".tmp.wav")
    flags = BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    proc = subprocess.run(
        build_command(ffmpeg, video_path, tmp, start, end),
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, creationflags=flags,
    )
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size <= _WAV_HEADER:
        tmp.unlink(missing_ok=True)
        message = (proc.stderr or "").strip()[-300:]
        # The wording differs between FFmpeg versions; FFmpeg 9 says "Failed to set value '0:a:0' for option 'map'".
        if any(t in message for t in ("does not contain any stream", "matches no streams", "'0:a:0'")):
            raise PermanentError(f"{video_path.name} has no audio track")
        raise RetryableError(f"ffmpeg could not extract audio from {video_path.name}: {message}")
    replace_durably(tmp, out_wav)
    return out_wav
