"""Whether to transcribe a video is the owner's choice, made each time a recording arrives.

Transcribing a whole lesson is the slowest step (about three quarters of the video's length on the
laptop). Skipping it means: no automatic trim, no AI titles, chapters or Shorts; the approval
email then asks the owner to write the title. "Edges" is in between: only the first
`[trim] head_minutes` and the last `tail_minutes` are transcribed (all the trim planner reads), so
the talk before and after the lesson is still cut, but there are no AI titles, chapters or Shorts.
The short sample the filter reads (about two minutes of audio) is transcribed either way, because
it is how a non-lesson is recognised.

`mode` in `[transcribe]`:
  "popup" (default)  a window opens each time new videos arrive; nothing ticked, no answer or a
                     closed window all mean No (see `ingest.watcher`);
  "wait"             each accepted lesson waits until `shiur choose` answers (gate + toast);
  "always" / "never" / "edges"  no question: full / skip / only the start and the end.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable

from ..config import Config, TranscribeConfig
from ..db import Database
from ..models import Lesson, State

log = logging.getLogger("shiur")
FULL, SKIP, EDGES = "full", "skip", "edges"
CHOICES = (FULL, SKIP, EDGES)
RATIO_KEY = "transcribe_ratio"


def effective_choice(lesson: Lesson, cfg: TranscribeConfig) -> str | None:
    """"full", "skip", "edges", or None while the owner has not answered (only in "wait" mode)."""
    chosen = lesson.data.get("transcribe")
    if chosen in CHOICES:
        return chosen
    # popup: the window had its chance, and no answer is No. wait: the owner has not answered yet.
    return {"always": FULL, "never": SKIP, "popup": SKIP, "edges": EDGES}.get(cfg.mode)


def can_plan_trim(lesson: Lesson) -> bool:
    """The start and the end of the lesson were transcribed (full or edges), so a cut can be planned.
    A lesson from before the choice existed (no value) was transcribed in full."""
    return lesson.data.get("transcribe") != SKIP


def has_full_transcript(lesson: Lesson) -> bool:
    """The whole lesson was transcribed, so the AI can write titles, chapters and Shorts."""
    return lesson.data.get("transcribe") not in (SKIP, EDGES)


def ratio(db: Database, cfg: TranscribeConfig) -> float:
    """Seconds of work per second of audio: what this PC actually did last, else the configured guess.
    With the cloud engine the PC does no work, so the configured waiting time is shown instead."""
    if cfg.engine == "google":
        return cfg.google.speed_ratio
    stored = db.meta_get(RATIO_KEY)
    try:
        return float(stored) if stored else cfg.speed_ratio
    except ValueError:
        return cfg.speed_ratio


def record_ratio(db: Database, elapsed_s: float, audio_s: float) -> None:
    """Learn from a real run (a smoothed average, so one odd run does not swing it)."""
    if audio_s < 60 or elapsed_s <= 0:
        return  # too short to say anything: model loading dominates
    seen = elapsed_s / audio_s
    old = db.meta_get(RATIO_KEY)
    db.meta_set(RATIO_KEY, f"{(float(old) + seen) / 2 if old else seen:.4f}")


def estimate_seconds(duration_s: float, r: float) -> float:
    return duration_s * r


def describe(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 90:
        return f"about {minutes} min"
    return f"about {seconds / 3600:.1f} hours"


@dataclass(frozen=True)
class Pending:
    code: str
    duration_s: float
    estimate_s: float


def pending(db: Database, cfg: Config) -> list[Pending]:
    """Accepted lessons still waiting for the owner's answer."""
    r = ratio(db, cfg.transcribe)
    out = []
    for lesson in db.list_lessons(states=[State.ACCEPTED], status="active"):
        if effective_choice(lesson, cfg.transcribe) is not None:
            continue
        profiles = db.profiles_for(lesson.id)
        duration = max((p.duration for p in profiles), default=0.0)
        out.append(Pending(lesson.code, duration, estimate_seconds(duration, r)))
    return out


def set_choice(db: Database, code: str, choice: str) -> None:
    if choice not in CHOICES:
        raise ValueError("choice must be 'full', 'skip' or 'edges'")
    db.set_lesson_data(code, {"transcribe": choice}, expected=State.ACCEPTED)


class TranscribeChoiceGate:
    """Holds an accepted lesson back (other lessons carry on) until it has a choice."""

    def __init__(self, cfg: Config, db: Database, notify: Callable[[str, str], object] | None = None) -> None:
        self.cfg, self.db, self.notify = cfg, db, notify
        self._told: set[str] = set()

    def blocked_states(self) -> frozenset[State]:
        return frozenset()

    def holds(self, lesson: Lesson) -> bool:
        if lesson.state != State.ACCEPTED or effective_choice(lesson, self.cfg.transcribe) is not None:
            return False
        if self.notify and lesson.code not in self._told:
            self._told.add(lesson.code)
            durations = [p.duration for p in self.db.profiles_for(lesson.id)]
            minutes = round(estimate_seconds(max(durations, default=0.0), ratio(self.db, self.cfg.transcribe)) / 60)
            try:
                self.notify("שיעור חדש ממתין", f"{lesson.code}: לתמלל? התמלול ייקח בערך {minutes} דקות. להחלטה הריצו: shiur choose")
            except Exception:  # noqa: BLE001 - a failed toast must never stop the pipeline
                log.exception("could not show the transcription toast")
        return True
