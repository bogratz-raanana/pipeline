"""Quiet windows: Shabbat, Yom Tov and optional fixed hours.

During a quiet window nothing goes out: no uploads, no emails, no publishing. Local processing
(copying, transcribing, rendering) continues unless `pause_processing` is set. Times come from
the `hdate` library for the configured location; the candle-lighting and havdalah offsets are
deliberately on the cautious side, so quiet begins a little early and ends a little late.
"""

from __future__ import annotations

import datetime as dt
from typing import Callable
from zoneinfo import ZoneInfo

from hdate import Location, Zmanim

from .config import QuietConfig
from .models import State

# Steps that upload, send mail or publish.
OUTWARD_STATES: frozenset[State] = frozenset(
    {State.EDITED, State.READY_FOR_REVIEW, State.REVISING, State.PUBLISH_APPROVED}
)


def _parse_hours(text: str) -> tuple[dt.time, dt.time] | None:
    if not text.strip():
        return None
    start, end = (dt.time.fromisoformat(p.strip()) for p in text.split("-"))
    return start, end


def _in_fixed_hours(local: dt.datetime, hours: tuple[dt.time, dt.time]) -> bool:
    start, end = hours
    t = local.time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # window that crosses midnight, e.g. 23:00-06:00


def is_quiet(now: dt.datetime, cfg: QuietConfig) -> bool:
    """True if `now` (timezone-aware, or taken as local time of the configured zone) is quiet."""
    if not cfg.enabled:
        return False
    tz = ZoneInfo(cfg.timezone)
    local = now.replace(tzinfo=tz) if now.tzinfo is None else now.astimezone(tz)
    hours = _parse_hours(cfg.fixed_hours)
    if hours is not None and _in_fixed_hours(local, hours):
        return True
    location = Location(
        name="home", latitude=cfg.latitude, longitude=cfg.longitude, timezone=tz, altitude=cfg.altitude
    )
    zmanim = Zmanim(
        date=local.date(),
        location=location,
        candle_lighting_offset=cfg.candle_lighting_minutes,
        havdalah_offset=cfg.havdalah_minutes,
    )
    return bool(zmanim.issur_melacha_in_effect(local))


class QuietGate:
    """Plugs into the orchestrator: blocks the outward steps (or all steps) while quiet."""

    def __init__(self, cfg: QuietConfig, clock: Callable[[], float]) -> None:
        self.cfg = cfg
        self._clock = clock

    def quiet_now(self) -> bool:
        return is_quiet(dt.datetime.fromtimestamp(self._clock(), tz=dt.timezone.utc), self.cfg)

    def blocked_states(self) -> frozenset[State]:
        if not self.quiet_now():
            return frozenset()
        return frozenset(State) if self.cfg.pause_processing else OUTWARD_STATES
