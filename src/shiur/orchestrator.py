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
from typing import Callable, Mapping, Protocol, Sequence

from . import faults
from .config import RetryConfig
from .context import Context
from .errors import DeviceGone, InvalidTransition, NetworkDown, PermanentError, QuotaExceeded, StateConflict, StillProcessing
from .guard import enforce_privacy
from .models import Lesson, State, StepResult

log = logging.getLogger("shiur")

Step = Callable[[Context, Lesson], StepResult]

# While the PC is offline a lesson looks again after 30 s, then 60, 120, 240, then every 5 minutes.
NETWORK_FIRST_WAIT_S = 30.0
NETWORK_MAX_WAIT_S = 300.0


def network_wait(waits_so_far: int) -> float:
    return min(NETWORK_MAX_WAIT_S, NETWORK_FIRST_WAIT_S * 2 ** min(waits_so_far, 10))


class StateGate(Protocol):
    """Says which steps must not start right now (disk full, Shabbat, ...)."""

    def blocked_states(self) -> frozenset[State]: ...


class Orchestrator:
    def __init__(
        self,
        ctx: Context,
        steps: Mapping[State, Step],
        retry: RetryConfig,
        gates: Sequence[StateGate] = (),
        on_wait: Callable[[Lesson, Exception], None] | None = None,
    ) -> None:
        self.ctx = ctx
        self.on_wait = on_wait  # told when a lesson waits for the phone (see DeviceGone)
        self.gates = tuple(gates)
        self.steps = dict(steps)
        self.retry = retry
        self._offline: dict[int, int] = {}  # lesson id -> network waits in a row (see NetworkDown)
        self._guard_offline = False
        self._processing: set[int] = set()  # lessons whose cloud work is running (see StillProcessing)

    def _runnable(self) -> list[Lesson]:
        db = self.ctx.db
        states = self.steps.keys()
        for gate in self.gates:
            states = states - gate.blocked_states()
        # A gate may also hold back one particular lesson (`holds`), for example while the owner
        # has not yet chosen whether to transcribe it; other lessons carry on meanwhile.
        return [
            l for l in db.runnable(self.ctx.clock(), states)
            if not any(getattr(g, "holds", lambda _l: False)(l) for g in self.gates)
        ]

    def has_work(self) -> bool:
        """Is a lesson runnable right now? (The service keeps the PC awake before a long step, not after it.)"""
        return bool(self._runnable())

    def run_once(self) -> bool:
        """Process one runnable lesson. Returns False when nothing is runnable right now."""
        db = self.ctx.db
        runnable = self._runnable()
        if not runnable:
            return False
        lesson = runnable[0]
        step = self.steps[lesson.state]
        faults.set_current(lesson.state.value)
        faults.crash_point("before_step")
        offline = still = False
        try:
            result = step(self.ctx, lesson)
        except PermanentError as exc:
            self._failed(lesson, str(exc), retryable=False)
        except QuotaExceeded as exc:  # a daily limit: wait for its reset instead of using up attempts
            wait = max(60.0, (exc.retry_after or 0.0) - self.ctx.clock()) if exc.retry_after else 3600.0
            log.warning("%s: YouTube quota reached, waiting %.0f s", lesson.code, wait)
            db.record_wait(lesson.id, lesson.state, str(exc), wait)
        except DeviceGone as exc:
            log.info("%s: waiting for the phone: %s", lesson.code, exc)
            db.record_wait(lesson.id, lesson.state, str(exc), min(30.0, self.retry.max_delay_s))
            if self.on_wait is not None:
                try:
                    self.on_wait(lesson, exc)
                except Exception:  # noqa: BLE001 - a notice must never break the pipeline
                    log.exception("on_wait failed")
        except StillProcessing as exc:  # cloud work not finished: look again later, no attempt used
            still = True
            first = lesson.id not in self._processing
            self._processing.add(lesson.id)
            if first:
                log.info("%s: waiting for the cloud: %s", lesson.code, exc)
            db.record_wait(lesson.id, lesson.state, str(exc), exc.retry_in, event=first)
        except NetworkDown as exc:  # the PC is offline: wait it out without using up attempts
            offline = True
            waits = self._offline.get(lesson.id, 0)
            self._offline[lesson.id] = waits + 1
            if waits == 0:  # once per outage: no log line and no event for every look
                log.warning("%s: no network, waiting for it to come back: %s", lesson.code, exc)
            db.record_wait(lesson.id, lesson.state, str(exc), network_wait(waits), event=waits == 0)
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
            if not offline:
                self._offline.pop(lesson.id, None)  # the outage (if any) is over for this lesson
            if not still:
                self._processing.discard(lesson.id)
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
            fixed = enforce_privacy(self.ctx)
        except NetworkDown as exc:  # offline: one line per outage, not a traceback every minute
            if not self._guard_offline:
                log.warning("privacy guard: no network, will try again: %s", exc)
            self._guard_offline = True
            return []
        except Exception:  # noqa: BLE001 - the guard must never take the pipeline down
            log.exception("privacy guard failed; will try again")
            return []
        self._guard_offline = False
        return fixed

    def run_forever(
        self,
        stop: threading.Event,
        poll_seconds: float = 2.0,
        guard_every_seconds: float = 60.0,
        on_busy: Callable[[bool], None] | None = None,
        before_cycle: Callable[[], None] | None = None,
    ) -> None:
        next_guard = 0.0
        while not stop.is_set():
            now = time.monotonic()
            if now >= next_guard:
                self.run_guard()
                next_guard = now + guard_every_seconds
            if before_cycle is not None:
                try:
                    before_cycle()  # for example: look at the phone for new videos
                except Exception:  # noqa: BLE001 - a problem there must never stop the pipeline
                    log.exception("before_cycle failed")
            if on_busy is not None and self.has_work():
                on_busy(True)  # BEFORE the step: a long render must not be put to sleep halfway
            worked = self.run_once()
            if on_busy is not None:
                on_busy(worked)
            if not worked:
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
