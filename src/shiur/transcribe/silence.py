"""Cut a long recording into pieces at pauses, so a cloud transcriber can take them one by one.

`detect` asks FFmpeg where the pauses are; `plan_pieces` (pure) picks the cut points; `cut_flac`
writes one piece as FLAC (mono 16 kHz, a lot smaller than the WAV it is cut from)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Sequence

from ..errors import PermanentError, RetryableError
from ..fsutil import replace_durably
from .audio import BELOW_NORMAL_PRIORITY_CLASS

_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_END = re.compile(r"silence_end:\s*(-?[\d.]+)")


def parse_silences(stderr: str, duration: float) -> list[tuple[float, float]]:
    """(start, end) pairs from FFmpeg's silencedetect log. A pause still open at the end of the
    audio runs to `duration`."""
    out: list[tuple[float, float]] = []
    start: float | None = None
    for line in stderr.splitlines():
        m = _START.search(line)
        if m:
            start = max(0.0, float(m.group(1)))
            continue
        m = _END.search(line)
        if m and start is not None:
            out.append((start, float(m.group(1))))
            start = None
    if start is not None:
        out.append((start, duration))
    return out


def plan_pieces(
    duration: float, silences: Sequence[tuple[float, float]], max_s: float, window_s: float = 60.0
) -> list[tuple[float, float]]:
    """Consecutive (start, end) pieces covering 0..duration, none longer than `max_s`. Each cut goes
    in the middle of the pause nearest below the limit (within `window_s` of it); with no pause
    there, a hard cut at the limit."""
    if max_s <= 0:
        raise ValueError("max_s must be positive")
    mids = sorted((a + b) / 2 for a, b in silences)
    pieces: list[tuple[float, float]] = []
    pos = 0.0
    while duration - pos > max_s:
        limit = pos + max_s
        near = [m for m in mids if limit - window_s <= m <= limit and m > pos + 1.0]
        cut = max(near) if near else limit
        pieces.append((pos, cut))
        pos = cut
    pieces.append((pos, duration))
    return pieces


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    flags = BELOW_NORMAL_PRIORITY_CLASS if os.name == "nt" else 0
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, creationflags=flags)


def _ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found is None:
        raise PermanentError("ffmpeg was not found; install FFmpeg, then retry the lesson")
    return found


def detect(wav: Path, duration: float, noise_db: float = -35.0, min_s: float = 0.5) -> list[tuple[float, float]]:
    proc = _run([_ffmpeg(), "-nostdin", "-hide_banner", "-nostats", "-i", str(wav),
                 "-af", f"silencedetect=noise={noise_db}dB:d={min_s}", "-f", "null", "-"])
    if proc.returncode != 0:
        raise RetryableError(f"ffmpeg silencedetect failed on {Path(wav).name}: {(proc.stderr or '').strip()[-200:]}")
    return parse_silences(proc.stderr or "", duration)


def cut_flac(wav: Path, start: float, end: float, out: Path) -> Path:
    """The `start`..`end` seconds of `wav` as FLAC (temp name, then rename)."""
    out = Path(out)
    if out.is_file() and out.stat().st_size > 0:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".tmp.flac")
    proc = _run([_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}",
                 "-t", f"{end - start:.3f}", "-i", str(wav), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "flac",
                 "-f", "flac", str(tmp)])
    if proc.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RetryableError(f"ffmpeg could not cut a piece of {Path(wav).name}: {(proc.stderr or '').strip()[-200:]}")
    replace_durably(tmp, out)
    return out
