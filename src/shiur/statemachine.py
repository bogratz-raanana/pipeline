"""The allowed state changes of a lesson.

Happy path:
    DISCOVERED -> COPIED -> ACCEPTED -> TRANSCRIBED -> TRIM_PLANNED -> EDITED
    -> UPLOADED_PRIVATE -> READY_FOR_REVIEW -> AWAITING_REPLY -> PUBLISH_APPROVED -> PUBLISHED

Side paths: COPIED -> REJECTED (kept and listed, never deleted; REJECTED -> ACCEPTED overrides),
AWAITING_REPLY <-> REVISING (a rejected item is regenerated), REVISING -> TRANSCRIBED (a rejected
cut is planned, rendered and uploaded again as a new video), AWAITING_REPLY -> TRIM_PLANNED
(re-edit after "start at 2:50"), AWAITING_REPLY -> REJECTED ("not a lesson"), and the
cancel paths PUBLISH_APPROVED / PUBLISHED -> AWAITING_REPLY.
"""

from __future__ import annotations

from .errors import InvalidTransition
from .models import State

_S = State

TRANSITIONS: dict[State, frozenset[State]] = {
    _S.DISCOVERED: frozenset({_S.COPIED}),
    _S.COPIED: frozenset({_S.ACCEPTED, _S.REJECTED}),
    _S.REJECTED: frozenset({_S.ACCEPTED}),
    _S.ACCEPTED: frozenset({_S.TRANSCRIBED}),
    _S.TRANSCRIBED: frozenset({_S.TRIM_PLANNED}),
    _S.TRIM_PLANNED: frozenset({_S.EDITED}),
    _S.EDITED: frozenset({_S.UPLOADED_PRIVATE}),
    _S.UPLOADED_PRIVATE: frozenset({_S.READY_FOR_REVIEW}),
    _S.READY_FOR_REVIEW: frozenset({_S.AWAITING_REPLY}),
    _S.AWAITING_REPLY: frozenset(
        {_S.REVISING, _S.PUBLISH_APPROVED, _S.TRIM_PLANNED, _S.REJECTED}
    ),
    _S.REVISING: frozenset({_S.AWAITING_REPLY, _S.TRANSCRIBED}),  # TRANSCRIBED: the cut is redone
    _S.PUBLISH_APPROVED: frozenset({_S.PUBLISHED, _S.AWAITING_REPLY}),
    _S.PUBLISHED: frozenset({_S.AWAITING_REPLY}),
}

# States in which the pipeline itself has work to do. The others wait for a human
# (AWAITING_REPLY), are parked (REJECTED) or are finished (PUBLISHED).
AUTOMATIC_STATES: frozenset[State] = frozenset(
    {
        _S.DISCOVERED,
        _S.COPIED,
        _S.ACCEPTED,
        _S.TRANSCRIBED,
        _S.TRIM_PLANNED,
        _S.EDITED,
        _S.UPLOADED_PRIVATE,
        _S.READY_FOR_REVIEW,
        _S.REVISING,
        _S.PUBLISH_APPROVED,
    }
)


def validate_transition(current: State, new: State) -> None:
    if new not in TRANSITIONS[current]:
        raise InvalidTransition(f"{current.value} -> {new.value} is not allowed")
