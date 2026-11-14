"""Turn an accepted `Outcome` into database changes, in one transaction per email."""

from __future__ import annotations

from dataclasses import dataclass

from ..db import Database
from ..models import Lesson, State
from .policy import Action, Envelope, Outcome


@dataclass(frozen=True)
class ApplyResult:
    status: str  # "applied" | "clarify" | "ignored" | "duplicate"
    new_state: State | None = None
    reasons: tuple[str, ...] = ()
    actions: tuple[Action, ...] = ()
    missing: tuple[str, ...] = ()


def apply_outcome(db: Database, lesson: Lesson | None, env: Envelope, outcome: Outcome) -> ApplyResult:
    """Record the decision. A second call for the same email changes nothing."""
    lesson_id = lesson.id if lesson else None
    common = dict(message_id=env.message_id, thread_id=env.thread_id, subject=env.subject)

    if outcome.kind == "ignore":
        stored = db.record_reply(
            lesson_id, None, new_state=None, updates={}, data_updates={},
            event_kind="reply_ignored", detail={"reasons": list(outcome.reasons)}, **common,
        )
        return ApplyResult("ignored" if stored else "duplicate", reasons=outcome.reasons)

    assert lesson is not None  # only an unknown lesson can be ignored
    if outcome.kind == "clarify":
        stored = db.record_reply(
            lesson.id, lesson.state, new_state=None, updates={},
            data_updates={"clarify": {"message_id": env.message_id, "reasons": list(outcome.reasons)}},
            event_kind="reply_needs_clarification", detail={"reasons": list(outcome.reasons)}, **common,
        )
        return ApplyResult("clarify" if stored else "duplicate", reasons=outcome.reasons)

    updates: dict[str, object] = {}
    approved = dict(lesson.data.get("approved", {}))
    revise = dict(lesson.data.get("revise", {}))
    data_updates: dict[str, object] = {"clarify": None}
    new_state: State | None = None
    publish = False
    regenerated = False

    for action in outcome.actions:
        if action.type == "set_title":
            updates["chosen_title"] = action.value
            approved["title"] = action.value
        elif action.type == "set_playlist":
            updates["playlist_id"] = action.value
            approved["playlist"] = action.value
        elif action.type == "approve_item":
            approved[action.item] = True
        elif action.type == "regenerate":
            revise[action.item] = action.feedback or ""
            approved.pop(action.item, None)
            regenerated = True
        elif action.type == "publish":
            publish = True
        elif action.type == "hold_publish":
            data_updates["publish_held"] = list(outcome.reasons) + [f"missing:{i}" for i in outcome.missing]
        elif action.type == "not_a_lesson":
            new_state = State.REJECTED

    if new_state is None:
        if regenerated:
            new_state = State.REVISING
            data_updates["revise"] = revise
        elif publish:
            new_state = State.PUBLISH_APPROVED
            data_updates["publish_held"] = None
    data_updates["approved"] = approved

    stored = db.record_reply(
        lesson.id, lesson.state, new_state=new_state, updates=updates, data_updates=data_updates,
        event_kind="reply_applied",
        detail={"actions": [a.type for a in outcome.actions], "reasons": list(outcome.reasons)},
        **common,
    )
    if not stored:
        return ApplyResult("duplicate")
    return ApplyResult("applied", new_state, outcome.reasons, outcome.actions, outcome.missing)
