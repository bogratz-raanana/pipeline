"""Turn an accepted `Outcome` into database changes, in one transaction per email."""

from __future__ import annotations

from dataclasses import dataclass

from ..db import Database
from ..metadata.playlist_learning import predict_playlist
from ..models import Lesson, State
from .policy import Action, Envelope, Outcome


@dataclass(frozen=True)
class ApplyResult:
    status: str  # "applied" | "clarify" | "ignored" | "duplicate"
    new_state: State | None = None
    reasons: tuple[str, ...] = ()
    actions: tuple[Action, ...] = ()
    missing: tuple[str, ...] = ()
    # A playlist worked out from the title the owner chose: (playlist id, confidence, similar earlier titles).
    # It is only a suggestion: it becomes the playlist when the owner confirms it.
    suggestion: tuple[str, float, tuple[str, ...]] | None = None


def result_to_json(result: ApplyResult) -> dict:
    """What the confirmation email needs, kept in the reply's event so that the email can still be
    sent after a crash between recording the reply and sending the answer."""
    return {
        "status": result.status, "new_state": result.new_state.value if result.new_state else None,
        "reasons": list(result.reasons), "missing": list(result.missing),
        "actions": [[a.type, a.item, a.value, a.feedback] for a in result.actions],
        "suggestion": [result.suggestion[0], result.suggestion[1], list(result.suggestion[2])]
        if result.suggestion else None,
    }


def result_from_json(raw: dict) -> ApplyResult:
    s = raw.get("suggestion")
    return ApplyResult(
        raw["status"], State(raw["new_state"]) if raw.get("new_state") else None, tuple(raw.get("reasons", ())),
        tuple(Action(*a) for a in raw.get("actions", ())), tuple(raw.get("missing", ())),
        (s[0], s[1], tuple(s[2])) if s else None,
    )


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
        asked = ApplyResult("clarify", reasons=outcome.reasons)
        stored = db.record_reply(
            lesson.id, lesson.state, new_state=None, updates={},
            data_updates={"clarify": {"message_id": env.message_id, "reasons": list(outcome.reasons)}},
            event_kind="reply_needs_clarification",
            detail={"reasons": list(outcome.reasons), "message_id": env.message_id, "result": result_to_json(asked)},
            **common,
        )
        return asked if stored else ApplyResult("duplicate", reasons=outcome.reasons)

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

    suggestion = _suggest_playlist(db, lesson, outcome, updates, approved, data_updates)

    done = ApplyResult("applied", new_state, outcome.reasons, outcome.actions, outcome.missing, suggestion)
    stored = db.record_reply(
        lesson.id, lesson.state, new_state=new_state, updates=updates, data_updates=data_updates,
        event_kind="reply_applied",
        detail={"actions": [a.type for a in outcome.actions], "reasons": list(outcome.reasons),
                "message_id": env.message_id, "result": result_to_json(done)},
        **common,
    )
    if not stored:
        return ApplyResult("duplicate")
    _learn(db, lesson, updates, approved)
    return done


def _suggest_playlist(db, lesson, outcome, updates, approved, data_updates):
    """The owner wrote a title of their own and no playlist is chosen or offered: work the playlist
    out from the title and what was chosen before. Never overrides a playlist that was offered
    (for example by the AI from the transcript) or one the owner named."""
    title = updates.get("chosen_title")
    offered = dict(lesson.data.get("offered", {}))
    if (
        not title
        or title in offered.get("titles", ())  # one of the offered titles: not the owner's own words
        or any(a.type == "set_playlist" for a in outcome.actions)
        or approved.get("playlist")
        or lesson.playlist_id is not None
        or offered.get("playlist_id") is not None
    ):
        return None
    prediction = predict_playlist(
        title, db.title_history(), offered.get("playlists", {}), offered.get("playlist_hints", {})
    )
    if prediction.playlist_id is None:
        return None
    similar = tuple(t for t, _pid, _s in prediction.similar[:2])
    data_updates["offered"] = {**offered, "playlist_id": prediction.playlist_id}
    data_updates["playlist_suggestion"] = {
        "playlist_id": prediction.playlist_id, "confidence": prediction.confidence, "similar": list(similar),
    }
    return prediction.playlist_id, prediction.confidence, similar


def _learn(db, lesson, updates, approved) -> None:
    """A title and a playlist that the owner has both confirmed are a lesson learned."""
    title = updates.get("chosen_title") or lesson.chosen_title
    playlist = updates.get("playlist_id") or lesson.playlist_id
    if title and playlist and approved.get("title") and approved.get("playlist"):
        db.record_title_choice(lesson.code, title, playlist)
