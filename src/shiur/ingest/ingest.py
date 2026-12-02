"""Detect new videos, copy each one exactly once, verify it, and record how it was shot."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable

from .. import faults
from ..capture import CaptureProfile, plan_normalization, target_for
from ..context import Context
from ..errors import DeviceGone, PermanentError, RetryableError
from ..fsutil import replace_durably, sha256_file
from ..models import ArtifactSpec, Lesson, RemoteVideo, State, StepResult
from ..ports import DeviceSource


class DeviceLocked(DeviceGone):
    """The phone is locked or does not trust this PC. The caller shows one toast, not an error loop."""


# When a copy is resumed, this many bytes at the end of the `.part` file are copied again. After a
# power cut the last bytes on disk can be missing or wrong even though the file has the right
# length, and an iPhone gives no hash to catch that afterwards, so the tail is never trusted.
RESUME_REDO_BYTES = 8 * 1024 * 1024


def discover(
    db,
    device: DeviceSource,
    now: Callable[[], float] = time.time,
    stable_seconds: float = 60.0,
    recheck_seconds: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    on_locked: Callable[[str], None] | None = None,
) -> int:
    """Register videos that are finished. Returns how many new lessons were created.

    A file still being recorded is skipped: it must be older than `stable_seconds` and keep the
    same size and time across two listings `recheck_seconds` apart.
    """
    try:
        first = [v for v in device.list_videos() if now() - v.mtime >= stable_seconds]
        if first:
            sleep(recheck_seconds)
        second = {(v.path, v.size, v.mtime) for v in device.list_videos()}
    except DeviceLocked as e:
        if on_locked:
            on_locked(str(e))
            return 0
        raise
    created = 0
    for v in first:
        if (v.path, v.size, v.mtime) in second:
            _, is_new = db.register_recording(v.device_udid, v.path, v.size, v.mtime)
            created += int(is_new)
    return created


def copy_verified(device: DeviceSource, video: RemoteVideo, dest: Path, redo_bytes: int = RESUME_REDO_BYTES) -> str:
    """Copy to `dest` and return its sha256. Size must match exactly.

    A cut-off transfer (cable pulled, PC slept) leaves a `.part` file; the next call carries on
    from where it stopped instead of starting over. If the phone is gone, raises DeviceGone with
    the `.part` file kept."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size == video.size:
        return sha256_file(dest)
    part = dest.with_name(dest.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > video.size:  # cannot be a prefix of this file
        part.unlink()
        have = 0
    have = max(0, have - redo_bytes)  # do not trust the tail written just before the cut
    try:
        device.copy(video, part, resume_from=have)
    except DeviceGone:
        raise
    except RetryableError:
        raise
    except OSError as e:  # the cable came out in the middle of a read
        done = part.stat().st_size if part.exists() else 0
        raise DeviceGone(
            f"{video.path}: the transfer was cut off ({e}); it will continue from where it stopped",
            done=done, total=video.size,
        ) from e
    got = part.stat().st_size
    if got != video.size:
        if got > video.size:
            part.unlink()
        if got < video.size:  # stopped early with no error: the phone went away; keep the .part
            raise DeviceGone(f"{video.path}: copied {got} of {video.size} bytes; it will continue from there", done=got, total=video.size)
        raise RetryableError(f"{video.path}: copied {got} of {video.size} bytes")
    digest = sha256_file(part)
    source_hash = getattr(device, "sha256", None)
    if callable(source_hash) and source_hash(video) != digest:
        part.unlink()
        raise RetryableError(f"{video.path}: hash differs from the source; copying again")
    replace_durably(part, dest)
    return digest


def run_ffprobe(path: Path) -> dict:
    exe = shutil.which("ffprobe")
    if exe is None:
        raise PermanentError("ffprobe was not found; install FFmpeg, then requeue the lesson")
    out = subprocess.run(
        [exe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if out.returncode != 0:
        raise PermanentError(f"ffprobe could not read {path.name}: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def step_discovered(ctx: Context, lesson: Lesson) -> StepResult:
    """Copy each recording of the lesson, probe it, store its profile. A file with no video
    stream is a permanent error (CaptureProfile raises ProbeError)."""
    if ctx.device is None:
        raise PermanentError("no device configured for ingest")
    probe = ctx.ffprobe or run_ffprobe
    artifacts: list[ArtifactSpec] = []
    profiles: list[CaptureProfile] = []
    for i, row in enumerate(ctx.db.recordings_for(lesson.id), start=1):
        video = RemoteVideo(row["device_udid"], row["phone_path"], row["size"], row["mtime"])
        dest = ctx.cfg.work_dir / lesson.code / "raw" / Path(video.path).name
        digest = copy_verified(ctx.device, video, dest)
        faults.crash_point("after_effect")
        profile = CaptureProfile.from_ffprobe(probe(dest), size_bytes=video.size)
        ctx.db.set_recording_profile(row["id"], profile)
        profiles.append(profile)
        artifacts.append(ArtifactSpec("raw", dest, revision=i, sha256=digest))
    edit = ctx.cfg.edit
    plans = [plan_normalization(p, target_for(p, edit.fps, edit.max_fps)) for p in profiles]
    data = {
        "shooting": [p.label for p in profiles],
        "warnings": sorted({c for plan in plans for c in plan.warnings}),
        "work_factor": max((plan.work_factor for plan in plans), default=1.0),
    }
    return StepResult(State.COPIED, artifacts, data_updates=data)
