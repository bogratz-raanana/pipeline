"""Picks the next runnable lesson and runs its step, one at a time.

A step is a plain function `(ctx, lesson) -> StepResult`. It does its work (writing files with
`atomic_write_*`, calling adapters through `ctx.actions.perform`) and returns what should be
recorded. Only the orchestrator commits, in one transaction. So a crash anywhere simply means
the step runs again from the last committed state, and every step must tolerate that.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Mapping

from . import faults
from .config import RetryConfig
from .context import Context
from .errors import InvalidTransition, PermanentError, StateConflict
from .guard import enforce_privacy
from .models import Lesson, State, StepResult

log = logging.getLogger("shiur")

Step = Callable[[Context, Lesson], StepResult]


class Orchestrator:
    def __init__(self, ctx: Context, steps: Mapping[State, Step], retry: RetryConfig) -> None:
        self.ctx = ctx
        self.steps = dict(steps)
        self.retry = retry

    def run_once(self) -> bool:
        """Process one runnable lesson. Returns False when nothing is runnable right now."""
        db = self.ctx.db
        runnable = db.runnable(self.ctx.clock(), self.steps.keys())
        if not runnable:
            return False
        lesson = runnable[0]
        step = self.steps[lesson.state]
        faults.set_current(lesson.state.value)
        faults.crash_point("before_step")
        try:
            result = step(self.ctx, lesson)
        except PermanentError as exc:
            self._failed(lesson, str(exc), retryable=False)
        except Exception as exc:  # noqa: BLE001 - any unexpected error is treated as retryable
            log.exception("step %s failed for %s", lesson.state.value, lesson.code)
            self._failed(lesson, f"{type(exc).__name__}: {exc}", retryable=True)
        else:
            faults.crash_point("before_commit")
            try:
                db.commit_step(lesson.id, lesson.state, result)
            except StateConflict as exc:
                log.warning("not committed, lesson changed meanwhile: %s", exc)
            except (InvalidTransition, ValueError) as exc:
                # A step returned something the state machine forbids: a bug, not bad luck.
                self._failed(lesson, f"invalid step result: {exc}", retryable=False)
            except Exception as exc:  # noqa: BLE001 - e.g. an artifact vanished before hashing
                log.exception("commit failed for %s", lesson.code)
                self._failed(lesson, f"commit failed: {type(exc).__name__}: {exc}", retryable=True)
            else:
                log.info("%s: %s -> %s", lesson.code, lesson.state.value, result.new_state.value)
            faults.crash_point("after_commit")
        finally:
            faults.set_current(None)
        return True

    def run_until_idle(self, max_steps: int = 100_000) -> int:
        """Run until no lesson is runnable (lessons waiting out a retry delay do not count)."""
        done = 0
        while done < max_steps and self.run_once():
            done += 1
        return done

    def run_guard(self) -> list[str]:
        """Repair any video that is public without being published. See `shiur.guard`."""
        try:
            return enforce_privacy(self.ctx)
        except Exception:  # noqa: BLE001 - the guard must never take the pipeline down
            log.exception("privacy guard failed; will try again")
            return []

    def run_forever(
        self, stop: threading.Event, poll_seconds: float = 2.0, guard_every_seconds: float = 60.0
    ) -> None:
        next_guard = 0.0
        while not stop.is_set():
            now = time.monotonic()
            if now >= next_guard:
                self.run_guard()
                next_guard = now + guard_every_seconds
            if not self.run_once():
                stop.wait(poll_seconds)

    def _failed(self, lesson: Lesson, message: str, *, retryable: bool) -> None:
        outcome = self.ctx.db.record_failure(
            lesson.id,
            lesson.state,
            message,
            retryable=retryable,
            max_attempts=self.retry.max_attempts,
            delay_for=self.retry.delay_for,
        )
        log.warning("%s: %s in %s: %s", lesson.code, outcome, lesson.state.value, message)
