"""Stand-in steps that exercise the whole state machine with fake content.

They follow the rules every real step must follow:
  * deterministic output and atomic file writes, so re-running after a crash changes nothing;
  * external effects only through `ctx.actions.perform`, with a `reconcile` that detects an
    effect that already happened;
  * no database writes of their own: the step returns a StepResult and the orchestrator commits it.
"""

from __future__ import annotations

from email.message import EmailMessage

from .. import faults
from ..capture import plan_normalization, target_for
from ..context import Context
from ..errors import PermanentError, RetryableError, StateConflict
from ..fsutil import atomic_write_text
from ..models import ArtifactSpec, Lesson, State, StepResult


def _artifact(ctx: Context, lesson: Lesson, kind: str, text: str | None = None) -> ArtifactSpec:
    path = ctx.cfg.work_dir / lesson.code / f"{kind}.txt"
    atomic_write_text(path, text if text is not None else f"fake {kind} for {lesson.code}\n")
    faults.crash_point("after_effect")
    return ArtifactSpec(kind=kind, path=path)


def step_discovered(ctx: Context, lesson: Lesson) -> StepResult:
    """Copy the recording. The real step also probes it; here the profile is already stored.
    What the pipeline must do about the way it was shot is recorded on the lesson."""
    profiles = ctx.db.profiles_for(lesson.id)
    edit = ctx.cfg.edit
    plans = [plan_normalization(p, target_for(p, edit.fps, edit.max_fps)) for p in profiles]
    data = {
        "shooting": [p.label for p in profiles],
        "warnings": sorted({code for plan in plans for code in plan.warnings}),
        "work_factor": max((plan.work_factor for plan in plans), default=1.0),
    }
    return StepResult(State.COPIED, [_artifact(ctx, lesson, "raw")], data_updates=data)


def step_copied(ctx: Context, lesson: Lesson) -> StepResult:
    paths = [r["phone_path"] for r in ctx.db.recordings_for(lesson.id)]
    if any("nonlesson" in p for p in paths):
        verdict = _artifact(ctx, lesson, "filter_verdict", "rejected: not a lesson\n")
        return StepResult(State.REJECTED, [verdict])
    return StepResult(State.ACCEPTED, [_artifact(ctx, lesson, "filter_verdict", "accepted\n")])


def step_accepted(ctx: Context, lesson: Lesson) -> StepResult:
    return StepResult(State.TRANSCRIBED, [_artifact(ctx, lesson, "transcript")])


def step_transcribed(ctx: Context, lesson: Lesson) -> StepResult:
    return StepResult(State.TRIM_PLANNED, [_artifact(ctx, lesson, "edl")])


def step_trim_planned(ctx: Context, lesson: Lesson) -> StepResult:
    return StepResult(State.EDITED, [_artifact(ctx, lesson, "edited")])


def step_edited(ctx: Context, lesson: Lesson) -> StepResult:
    """Upload as PRIVATE, exactly once, and read the privacy back (the API default is public)."""
    host = ctx.video_host
    edited = ctx.cfg.work_dir / lesson.code / "edited.txt"
    video_id = ctx.actions.perform(
        f"upload:{lesson.code}",
        "upload",
        lesson.id,
        do=lambda: host.upload_private(lesson.code, edited),
        reconcile=lambda: host.find_by_code(lesson.code),
    )
    if host.privacy(video_id) != "private":
        host.set_privacy(video_id, "private")
    return StepResult(State.UPLOADED_PRIVATE, updates={"youtube_video_id": video_id})


FAKE_OFFER = {
    "titles": ["כותרת ראשונה", "כותרת שנייה", "כותרת שלישית"],
    "playlist_id": "PL-GEMARA",
    "playlists": {"PL-GEMARA": "שיעורי גמרא", "PL-HALACHA": "שיעורי הלכה"},
}


def step_uploaded_private(ctx: Context, lesson: Lesson) -> StepResult:
    """Generate the metadata and thumbnail. What was offered is kept on the lesson so that the
    reply can later be checked against it."""
    artifacts = [_artifact(ctx, lesson, "metadata"), _artifact(ctx, lesson, "thumbnail")]
    return StepResult(State.READY_FOR_REVIEW, artifacts, data_updates={"offered": FAKE_OFFER})


def _approval_mail(lesson: Lesson, version: int) -> EmailMessage:
    msg = EmailMessage()
    msg["Message-ID"] = f"<{lesson.code}.v{version}@shiur.invalid>"
    msg["Subject"] = f"[{lesson.code}] approval request v{version}"
    msg["From"] = "bot@shiur.invalid"
    msg["To"] = "owner@shiur.invalid"
    msg.set_content(f"Fake approval email for {lesson.code}, version {version}.\n")
    return msg


def _send_approval(ctx: Context, lesson: Lesson, version: int) -> str:
    """Send the approval email for this version once. Returns its Message-ID."""
    msg = _approval_mail(lesson, version)
    message_id = msg["Message-ID"]
    ctx.actions.perform(
        f"mail:{lesson.code}:v{version}",
        "mail",
        lesson.id,
        do=lambda: ctx.mailbox.send(msg),
        reconcile=lambda: True if ctx.mailbox.has(message_id) else None,
    )
    return message_id


def step_ready_for_review(ctx: Context, lesson: Lesson) -> StepResult:
    message_id = _send_approval(ctx, lesson, 1)
    return StepResult(State.AWAITING_REPLY, data_updates={"sent_message_ids": [message_id]})


def step_revising(ctx: Context, lesson: Lesson) -> StepResult:
    """Make new versions of whatever was rejected and send the next approval email. The earlier
    "publish" is never carried over: the new email asks again."""
    version = int(lesson.data.get("revision", 1)) + 1
    message_id = _send_approval(ctx, lesson, version)
    sent = [*lesson.data.get("sent_message_ids", []), message_id]
    return StepResult(
        State.AWAITING_REPLY,
        data_updates={"revision": version, "sent_message_ids": sent, "revise": {}, "publish_held": None},
    )


def step_publish_approved(ctx: Context, lesson: Lesson) -> StepResult:
    """Make the video public. Re-reads the lesson first: publishing is the one step that must
    never run on stale information."""
    fresh = ctx.db.get_lesson(lesson.id)
    if fresh.state != State.PUBLISH_APPROVED or fresh.status != "active":
        raise StateConflict(f"{lesson.code} is no longer approved for publishing")
    video_id = fresh.youtube_video_id
    if not video_id:
        raise PermanentError(f"{lesson.code} has no video id to publish")
    host = ctx.video_host
    # Publishing is idempotent ("make sure it is public"), so it deliberately does NOT use the
    # action log: a log entry from an earlier publication (before a cancel) must never
    # suppress a later, newly approved one. The remote state is the truth, read every time.
    if host.privacy(video_id) != "public":
        host.set_privacy(video_id, "public")
        faults.crash_point("after_effect")
    if host.privacy(video_id) != "public":
        raise RetryableError(f"{lesson.code}: video is still not public after publishing")
    return StepResult(State.PUBLISHED)


def build_fake_steps() -> dict[State, object]:
    return {
        State.DISCOVERED: step_discovered,
        State.COPIED: step_copied,
        State.ACCEPTED: step_accepted,
        State.TRANSCRIBED: step_transcribed,
        State.TRIM_PLANNED: step_trim_planned,
        State.EDITED: step_edited,
        State.UPLOADED_PRIVATE: step_uploaded_private,
        State.READY_FOR_REVIEW: step_ready_for_review,
        State.REVISING: step_revising,
        State.PUBLISH_APPROVED: step_publish_approved,
    }
