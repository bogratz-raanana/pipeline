"""Reject by length, then by an AI check on a short transcript sample.

Safety rules: a failing AI call or an unreadable answer is RETRYABLE, never a rejection (a real
lesson must not be thrown aside because a service hiccuped); rejected files are moved, never
deleted, and a sidecar says why.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .. import faults
from ..config import Config
from ..errors import RetryableError
from ..fsutil import atomic_write_text
from ..llm import load_prompt
from ..ports import LLM, Transcriber

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_lesson": {"type": "boolean"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason_he": {"type": "string"},
    },
    "required": ["is_lesson", "confidence", "reason_he"],
    "additionalProperties": False,
}


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    reason: str  # "ok", "too_short", "not_a_lesson", "low_confidence"
    confidence: float | None = None
    reason_he: str = ""


def _transcript_text(transcript) -> str:
    return " ".join(str(s.get("text", "")).strip() for s in transcript.segments).strip()


def _parse(raw: Any) -> tuple[bool, float, str]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as e:
            raise RetryableError(f"the AI did not answer with JSON: {e}") from e
    ok = (
        isinstance(raw, dict)
        and isinstance(raw.get("is_lesson"), bool)
        and isinstance(raw.get("confidence"), (int, float))
        and not isinstance(raw.get("confidence"), bool)
        and 0 <= raw["confidence"] <= 1
        and isinstance(raw.get("reason_he"), str)
    )
    if not ok:
        raise RetryableError("the AI gave an answer that does not match the schema")
    return raw["is_lesson"], float(raw["confidence"]), raw["reason_he"]


def classify(
    video: Path,
    duration_s: float,
    cfg: Config,
    transcriber: Transcriber,
    llm: LLM,
    extract: Callable[[Path, Path, float | None, float | None], Any] | None = None,
) -> Verdict:
    """`duration_s` comes from the stored capture profile (ffprobe). `extract(video, wav, start, end)`
    is `transcribe.audio.extract` (Phase 3); it is a parameter so this module can be tested
    without FFmpeg."""
    f = cfg.filter
    if duration_s < f.min_minutes * 60:
        return Verdict(False, "too_short")
    if extract is None:
        from ..transcribe.audio import extract  # Phase 3
    end = min(f.sample_end_s, duration_s)
    with tempfile.TemporaryDirectory(prefix="shiur-filter-") as tmp:
        wav, out = Path(tmp) / "sample.wav", Path(tmp) / "sample.json"
        extract(video, wav, f.sample_start_s, end)
        transcript = transcriber.transcribe(wav, out)
    prompt = load_prompt("is_lesson").replace(
        "{{TRANSCRIPT_JSON}}", json.dumps(_transcript_text(transcript), ensure_ascii=False)
    )
    try:
        raw = llm.complete_json(prompt, SCHEMA)
    except RetryableError:
        raise
    except Exception as e:  # noqa: BLE001 - never reject because the AI failed
        raise RetryableError(f"AI check failed: {type(e).__name__}: {e}") from e
    is_lesson, confidence, reason_he = _parse(raw)
    if not is_lesson:
        return Verdict(False, "not_a_lesson", confidence, reason_he)
    if confidence < f.min_confidence:
        return Verdict(False, "low_confidence", confidence, reason_he)
    return Verdict(True, "ok", confidence, reason_he)


def _relative_to_data(cfg: Config, path: Path) -> str:
    """Inside the data folder, a path is stored relative to it, so moving the folder breaks nothing."""
    try:
        return Path(path).relative_to(cfg.data_dir).as_posix()
    except ValueError:
        return str(path)


def _absolute_from_data(cfg: Config, stored: str) -> Path:
    p = Path(stored)
    return p if p.is_absolute() else cfg.data_dir / p


def reject_file(video: Path, cfg: Config, code: str, verdict: Verdict) -> Path:
    """Move `video` into rejected/<code>/ with `<name>.reason.json`. Safe to repeat."""
    dest_dir = cfg.rejected_dir / code
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / video.name
    if video.exists():
        shutil.move(str(video), str(dest))
    atomic_write_text(
        dest_dir / f"{video.name}.reason.json",
        json.dumps(
            {
                "reason": verdict.reason,
                "confidence": verdict.confidence,
                "reason_he": verdict.reason_he,
                "original_path": _relative_to_data(cfg, video),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return dest


def restore_rejected(cfg: Config, code: str) -> list[Path]:
    """Put a rejected lesson's files back where they came from (used by `shiur requeue`)."""
    restored: list[Path] = []
    folder = cfg.rejected_dir / code
    for sidecar in sorted(folder.glob("*.reason.json")) if folder.is_dir() else []:
        info = json.loads(sidecar.read_text(encoding="utf-8"))
        original = _absolute_from_data(cfg, info["original_path"])
        held = folder / original.name
        if held.exists():
            original.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(held), str(original))
            restored.append(original)
        sidecar.unlink()
    return restored


def step_copied(ctx, lesson):
    """The real COPIED step: accept, or reject and move the file aside."""
    from ..errors import PermanentError
    from ..models import ArtifactSpec, State, StepResult

    if ctx.transcriber is None or ctx.llm is None:
        raise PermanentError("filter needs a transcriber and an LLM")
    rows = ctx.db.recordings_for(lesson.id)
    profiles = ctx.db.profiles_for(lesson.id)
    if not rows or not profiles:
        raise PermanentError(f"{lesson.code}: no probed recording to filter")
    # the longest recording is the lesson itself; extra camera angles are not judged separately
    main = max(range(len(profiles)), key=lambda i: profiles[i].duration)
    video = ctx.cfg.work_dir / lesson.code / "raw" / Path(rows[main]["phone_path"]).name
    sidecar = ctx.cfg.rejected_dir / lesson.code / f"{video.name}.reason.json"
    if not video.exists() and sidecar.exists():
        # An earlier run rejected this video and moved it aside, then stopped before the database
        # recorded it. The decision is already made and written down: finish it, do not look again.
        return StepResult(State.REJECTED, [ArtifactSpec("filter_verdict", sidecar)])
    verdict = classify(video, profiles[main].duration, ctx.cfg, ctx.transcriber, ctx.llm)
    if verdict.accepted:
        path = ctx.cfg.work_dir / lesson.code / "filter_verdict.json"
        atomic_write_text(path, json.dumps({"accepted": True, "confidence": verdict.confidence}))
        return StepResult(State.ACCEPTED, [ArtifactSpec("filter_verdict", path)])
    for row in rows:
        reject_file(ctx.cfg.work_dir / lesson.code / "raw" / Path(row["phone_path"]).name, ctx.cfg, lesson.code, verdict)
    faults.crash_point("after_effect")  # the files are moved, the database does not know yet
    sidecar = ctx.cfg.rejected_dir / lesson.code / f"{video.name}.reason.json"
    return StepResult(State.REJECTED, [ArtifactSpec("filter_verdict", sidecar)])
