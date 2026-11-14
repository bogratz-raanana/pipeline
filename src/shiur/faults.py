"""Crash injection for the crash-safety tests. Does nothing unless SHIUR_CRASH_AT is set.

SHIUR_CRASH_AT="<STATE>:<point>" kills the process instantly (like a power cut) the first time
the pipeline reaches <point> while processing a lesson in <STATE>. "*" matches any state.

Points:
    before_step    the orchestrator picked the lesson, nothing done yet
    after_effect   a step's side effect (file or external call) happened, nothing recorded yet
    before_commit  the step returned, the database has not been updated
    after_commit   the database was updated
"""

from __future__ import annotations

import os

ENV_VAR = "SHIUR_CRASH_AT"
CRASH_EXIT_CODE = 137

_current_state: str | None = None


def set_current(state: str | None) -> None:
    global _current_state
    _current_state = state


def crash_point(name: str) -> None:
    spec = os.environ.get(ENV_VAR)
    if not spec:
        return
    want_state, _, want_point = spec.partition(":")
    if want_point != name:
        return
    if want_state in ("*", _current_state):
        os._exit(CRASH_EXIT_CODE)
