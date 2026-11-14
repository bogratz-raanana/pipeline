"""Exactly-once wrapper for side effects that leave the machine (upload, email).

The row in `actions` is written BEFORE the effect and finished AFTER it. If the process dies
in between, the row is stuck at "started". On restart `reconcile()` asks the outside world
whether the effect already happened (does the video exist? was the email sent?) and, if so,
adopts the result instead of doing it again.

If an interrupted action has no `reconcile` the effect is NOT repeated: the lesson is halted
for a person to check, unless the caller declares the effect `idempotent` (safe to repeat).

This module assumes a single orchestrator per data folder, which `shiur.locking` enforces.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from . import faults
from .db import Database
from .errors import UnresolvedAction


class ActionLog:
    def __init__(self, db: Database) -> None:
        self.db = db

    def perform(
        self,
        key: str,
        kind: str,
        lesson_id: int | None,
        do: Callable[[], Any],
        reconcile: Callable[[], Any | None] | None = None,
        *,
        idempotent: bool = False,
    ) -> Any:
        """Run `do` at most once per `key`. The result must be JSON-serializable."""
        row = self.db.get_action(key)
        if row is not None and row["status"] == "done":
            return json.loads(row["result"])
        if row is None:
            self.db.insert_action(key, kind, lesson_id)
        elif reconcile is not None:
            found = reconcile()
            if found is not None:
                self.db.finish_action(key, found)
                return found
        elif not idempotent:
            raise UnresolvedAction(
                f"action {key!r} was interrupted and cannot be checked automatically. "
                f"Check by hand whether it happened; if it did not, run "
                f"`shiur discard-action {key}` and then `shiur retry`."
            )
        result = do()
        faults.crash_point("after_effect")
        self.db.finish_action(key, result)
        return result
