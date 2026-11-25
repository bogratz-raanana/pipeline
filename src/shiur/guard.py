"""The privacy guard: a standing safety net under the "nothing goes public without approval" rule.

Invariant: a video may be public only while its lesson is PUBLISHED, or PUBLISH_APPROVED (the
moment in which the publish step is making it public). The state machine already prevents a
lesson reaching those states without a reply. The guard additionally repairs the cases where the
outside world and the database disagree:

  * the owner cancelled while the publish step was mid-flight, so the video went public but the
    commit was refused (the lesson is back in AWAITING_REPLY);
  * a published lesson was cancelled ("undo"), which must return the video to private;
  * an upload that came back public by mistake.

It runs periodically and after every batch of work, and only ever sets videos to PRIVATE.
"""

from __future__ import annotations

import logging

from .context import Context
from .errors import VideoNotFound
from .models import State

log = logging.getLogger("shiur")
_REPORTED_GONE: set[str] = set()  # videos already reported as gone: said once, not every minute

_MAY_BE_PUBLIC = frozenset({State.PUBLISHED, State.PUBLISH_APPROVED})


def enforce_privacy(ctx: Context) -> list[str]:
    """Make every video that should not be public private again. Returns the lesson codes fixed."""
    fixed: list[str] = []
    for lesson in ctx.db.list_lessons():
        video_id = lesson.youtube_video_id
        if not video_id or lesson.state in _MAY_BE_PUBLIC:
            continue
        try:
            privacy = ctx.video_host.privacy(video_id)
        except VideoNotFound:  # deleted on YouTube: a video that is gone cannot be public, nothing to guard
            if video_id not in _REPORTED_GONE:
                _REPORTED_GONE.add(video_id)
                log.warning("%s: its video %s is not on the channel any more; the guard skips it", lesson.code, video_id)
            continue
        if privacy != "private":
            ctx.video_host.set_privacy(video_id, "private")
            ctx.db.event(lesson.id, "privacy_guard", video_id=video_id, state=lesson.state.value)
            log.warning("%s: video was not private in state %s; set private", lesson.code, lesson.state.value)
            fixed.append(lesson.code)
    return fixed
