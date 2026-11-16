"""Our own count of YouTube's daily limits, so a call that would exceed them is never sent.

Checked against the YouTube documentation on 2026-11-11 (see PLAN.md, Section 6, item 2):
  * videos.insert costs 1 unit in its own bucket, with a default of 100 uploads a day;
  * search.list has its own bucket of 100 calls a day;
  * everything else shares 10,000 units a day;
  * the day resets at midnight Pacific time.
Google may change these; they are plain constants here so that is a one-line edit.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

from ..db import Database
from ..errors import QuotaExceeded

PACIFIC = ZoneInfo("America/Los_Angeles")

# method -> (bucket, units)
COSTS: dict[str, tuple[str, int]] = {
    "videos.insert": ("insert", 1),
    "search.list": ("search", 1),
    "videos.list": ("general", 1),
    "videos.update": ("general", 50),
    "videos.delete": ("general", 50),
    "thumbnails.set": ("general", 50),
    "playlistItems.insert": ("general", 50),
    "playlistItems.list": ("general", 1),
    "playlists.list": ("general", 1),
    "channels.list": ("general", 1),
}
LIMITS: dict[str, int] = {"insert": 100, "search": 100, "general": 10_000}


def pacific_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, PACIFIC).date().isoformat()


def next_pacific_midnight(ts: float) -> float:
    now = datetime.fromtimestamp(ts, PACIFIC)
    return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class QuotaLedger:
    def __init__(self, db: Database, clock: Callable[[], float] = time.time) -> None:
        self.db = db
        self.clock = clock

    def _key(self, bucket: str) -> str:
        return f"{pacific_day(self.clock())}|{bucket}"

    def reserve(self, method: str) -> None:
        """Count one call. Raises QuotaExceeded (with the time the limit resets) instead of
        letting the call go out. An unknown method is a bug: every call must have a known cost."""
        if method not in COSTS:
            raise ValueError(f"no known quota cost for {method!r}")
        bucket, units = COSTS[method]
        if not self.db.quota_reserve(self._key(bucket), units, LIMITS[bucket]):
            raise QuotaExceeded(
                f"daily {bucket} limit of {LIMITS[bucket]} reached; {method} waits for the reset",
                retry_after=next_pacific_midnight(self.clock()),
            )

    def used(self, bucket: str) -> int:
        return self.db.quota_used(self._key(bucket))
