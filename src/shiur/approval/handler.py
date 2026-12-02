"""One incoming email, from arrival to recorded outcome."""

from __future__ import annotations

import re

from ..context import Context
from ..models import Lesson
from .apply import ApplyResult, apply_outcome
from .interpreter import ReplyInterpreter
from .policy import Envelope, LessonView, Outcome, PolicyConfig, decide, pre_checks
from .text import strip_quoted

_CODE = re.compile(r"\b[A-Z]{2,}-\d{4}-\d{4}\b")


def find_lesson_code(subject: str) -> str | None:
    match = _CODE.search(subject or "")
    return match.group(0) if match else None


def view_of(lesson: Lesson) -> LessonView:
    offered = lesson.data.get("offered", {})
    return LessonView(
        code=lesson.code,
        state=lesson.state,
        offered_titles=tuple(offered.get("titles", ())),
        suggested_playlist_id=offered.get("playlist_id"),
        playlists=dict(offered.get("playlists", {})),
        sent_message_ids=tuple(lesson.data.get("sent_message_ids", ())),
        thread_id=lesson.data.get("thread_id"),
        approved_items=frozenset(k for k, v in lesson.data.get("approved", {}).items() if v),
        reply_tokens=tuple(lesson.data.get("reply_tokens", ())),
    )


def process_reply(
    ctx: Context, env: Envelope, interpreter: ReplyInterpreter, cfg: PolicyConfig
) -> ApplyResult:
    """Handle one email. Safe to call again with the same email: the second call changes nothing
    (and does not call the AI again)."""
    db = ctx.db
    if db.message_seen(env.message_id):
        return ApplyResult("duplicate")

    code = find_lesson_code(env.subject)
    lesson = None
    if code:
        try:
            lesson = db.get_lesson(code)
        except LookupError:
            lesson = None
    if lesson is None:
        return apply_outcome(db, None, env, Outcome("ignore", ("no_matching_lesson",)))

    view = view_of(lesson)
    early = pre_checks(env, view, cfg)
    if early is not None:  # sender, authentication, state, thread: no need to spend an AI call
        return apply_outcome(db, lesson, env, early)

    interpreted = interpreter.interpret(
        strip_quoted(env.body), view.offered_titles, view.suggested_playlist_id, view.playlists
    )
    return apply_outcome(db, lesson, env, decide(env, view, interpreted, cfg))
