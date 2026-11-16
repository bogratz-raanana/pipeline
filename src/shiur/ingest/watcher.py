"""Watches the phone connection and asks, at the moment it connects, whether to transcribe.

A CONNECTION is from the moment the phone becomes reachable until it is unplugged. The question
is asked once, when the connection starts (a locked phone counts as connected), and the answer
applies to every video copied during that connection, including ones recorded or found later.
Unplug and plug in again: a new connection, a new question.

Called from the service loop (`Orchestrator.run_forever(before_cycle=...)`). Presence is checked
often and cheaply (`connect_check_s`); the phone's video list only every `device_check_s`.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable

from ..context import Context
from ..errors import RetryableError
from ..models import State
from ..popup import ask_connection
from ..transcribe.choice import FULL, SKIP, ratio
from .ingest import DeviceLocked, discover

log = logging.getLogger("shiur")


class DeviceGate:
    """Holds back copying while the phone is not plugged in, so the lessons just wait (no error, no
    used-up attempts) and carry on by themselves, resuming any half-copied file, when it returns."""

    def __init__(self, device) -> None:
        self.device = device

    def blocked_states(self) -> frozenset[State]:
        connected = getattr(self.device, "connected", None)
        if callable(connected) and not connected():
            return frozenset({State.DISCOVERED})
        return frozenset()


class CutOffNotice:
    """One Hebrew toast when a transfer is cut off, then quiet for `quiet_s` (the lesson retries
    every few seconds and must not toast each time). A locked phone has its own toast."""

    def __init__(self, notify: Callable[[str, str], None], clock: Callable[[], float], quiet_s: float = 600.0) -> None:
        self.notify, self.clock, self.quiet_s = notify, clock, quiet_s
        self._last: float | None = None
        self._open = False  # a cut was announced and the owner has not yet been told it went on

    def resumed(self) -> None:
        """The phone is connected again: if a cut was announced, say that copying goes on."""
        if self._open:
            self._open = False
            self.notify("שיעורים: ההעתקה ממשיכה", "הטלפון חובר שוב. ההעתקה ממשיכה מאותה נקודה.")

    def __call__(self, lesson, exc: Exception) -> None:
        if isinstance(exc, DeviceLocked):
            return
        self._open = True
        now = self.clock()
        if self._last is not None and now - self._last < self.quiet_s:
            return
        self._last = now
        percent = getattr(exc, "percent", None)
        progress = f" הועתקו {percent}%." if percent is not None else ""
        self.notify(
            "שיעורים: ההעברה נקטעה",
            f"הטלפון נותק באמצע ההעתקה.{progress} חברו אותו שוב וההעתקה תימשך מאותה נקודה, בלי להתחיל מחדש.",
        )


@dataclass
class Connection:
    id: str  # unique per connection: the time plus a counter
    choice: str | None  # FULL, SKIP, or None when no question is asked in this mode


class PlugInWatcher:
    def __init__(
        self,
        ctx: Context,
        *,
        ask: Callable[[float, float], bool] = ask_connection,
        notify: Callable[[str, str], object] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        on_connect: Callable[[], None] | None = None,
        quiet: Callable[[], bool] | None = None,
        background_ask: bool = False,
    ) -> None:
        self.ctx, self.ask, self.notify = ctx, ask, notify
        self.quiet = quiet  # Shabbat and Yom Tov: no window pops up; the answer is No
        self.background_ask = background_ask  # the window waits in its own thread: the service goes on working
        self._asker: threading.Thread | None = None
        self._answer: bool | None = None
        self.on_connect = on_connect  # for example: CutOffNotice.resumed
        self.monotonic, self.sleep = monotonic, sleep
        self.connection: Connection | None = None
        self._count = 0
        self._next_presence = 0.0
        self._next_discover = 0.0
        self._told_locked = False
        self._locked_now = False

    # ------------------------------------------------------------------ presence

    def _connected(self) -> bool:
        device = self.ctx.device
        probe = getattr(device, "connected", None)
        if callable(probe):
            return bool(probe())
        try:  # a device without a cheap presence check: listing it is the check
            device.list_videos()
        except DeviceLocked:
            return True  # present, only locked
        except RetryableError:
            return False
        return True

    def tick(self) -> None:
        """Cheap to call every loop."""
        cfg = self.ctx.cfg.transcribe
        now = self.monotonic()
        if self.ctx.device is None or now < self._next_presence:
            return
        self._next_presence = now + cfg.connect_check_s

        if not self._connected():
            if self.connection is not None:
                log.info("phone disconnected (connection %s ended)", self.connection.id)
            self.connection, self._told_locked, self._asker = None, False, None  # an answer to the old connection is dropped
            self._next_discover = 0.0  # look straight away at the next connection
            return

        if self.connection is None:  # the moment of connecting
            if not self._start_connection():
                return  # still waiting for the owner's answer
            self._next_discover = 0.0
        if now >= self._next_discover:
            self._next_discover = now + cfg.device_check_s
            self._copy_new_videos()

    def _popup_answer(self, cfg) -> bool | None:
        """True/False once the owner (or the timeout) has answered; None while the window is still open."""
        if self.quiet is not None and self.quiet():
            return False
        ratio_now = ratio(self.ctx.db, cfg)
        if not self.background_ask:
            return bool(self.ask(ratio_now, cfg.popup_timeout_s))
        if self._asker is None:
            self._answer = None

            def run() -> None:
                try:
                    self._answer = bool(self.ask(ratio_now, cfg.popup_timeout_s))
                except Exception:  # noqa: BLE001 - no window means No
                    log.exception("the connection window failed")
                    self._answer = False

            self._asker = threading.Thread(target=run, daemon=True)
            self._asker.start()
            return None
        if self._asker.is_alive():
            return None
        self._asker, answer = None, self._answer
        return bool(answer)

    def _start_connection(self) -> bool:
        cfg = self.ctx.cfg.transcribe
        choice = None
        if cfg.mode == "popup":
            answer = self._popup_answer(cfg)
            if answer is None:
                return False
            choice = FULL if answer else SKIP
        self._count += 1
        self.connection = Connection(f"{int(self.ctx.clock())}-{self._count}", choice)
        log.info("phone connected (connection %s): transcribe=%s", self.connection.id, choice)
        if self.on_connect is not None:
            try:
                self.on_connect()
            except Exception:  # noqa: BLE001 - a notice must never stop the watcher
                log.exception("on_connect failed")
        return True

    # ------------------------------------------------------------------ videos of this connection

    def _copy_new_videos(self) -> None:
        self._locked_now = False
        try:
            discover(self.ctx.db, self.ctx.device, self.ctx.clock, sleep=self.sleep, on_locked=self._locked)
        except (DeviceLocked, RetryableError) as exc:  # unplugged meanwhile: the next presence check ends the connection
            log.debug("phone not available: %s", exc)
            return
        if not self._locked_now:
            self._told_locked = False
        self._apply_choice()

    def _locked(self, message: str) -> None:
        self._locked_now = True
        if self.notify and not self._told_locked:
            self.notify("האייפון נעול", "פתחו את נעילת הטלפון כדי להעתיק את הסרטונים החדשים.")
        self._told_locked = True

    def _apply_choice(self) -> None:
        """Every video found and not yet answered belongs to this connection and gets its answer."""
        conn = self.connection
        if conn is None or conn.choice is None:
            return
        for lesson in self.ctx.db.list_lessons(
            states=[State.DISCOVERED, State.COPIED, State.ACCEPTED], status="active"
        ):
            if lesson.data.get("transcribe") is None:
                self.ctx.db.set_lesson_data(lesson.code, {"transcribe": conn.choice, "connection": conn.id})
