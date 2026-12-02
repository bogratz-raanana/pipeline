"""The real steps for the middle of the pipeline, built from the finished phases.

DISCOVERED  -> ingest.step_discovered          (Phase 2)
COPIED      -> filter.step_copied              (Phase 4)
ACCEPTED    -> transcribe.step_accepted        (Phase 3)
TRANSCRIBED -> step_transcribed  (trim planner, writes the EDL)   (Phase 5b)
TRIM_PLANNED-> step_trim_planned (renders the video)              (Phase 5a)
EDITED      -> step_edited       (private upload, exactly once)   (Phase 8 through the VideoHost port)
UPLOADED_PRIVATE -> step_uploaded_private (metadata + thumbnail)  (Phases 6, 7)
READY_FOR_REVIEW -> step_ready_for_review (the approval email)    (Phase 9)

REVISING    -> step_revising (redo only the rejected items, next email) (Phase 10)
PUBLISH_APPROVED -> step_publish_approved (details, playlist, thumbnail, then public)
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

from .. import faults
from ..capture import plan_normalization, target_for
from ..context import Context
from ..edit import render as render_mod
from ..edit.edl import Logo, edl_from_trim, read_edl, write_edl
from ..edit.trim_planner import TrimPlan, plan_trim
from ..errors import PermanentError, RetryableError, StateConflict
from ..fsutil import atomic_write_text
from ..ingest.ingest import step_discovered
from ..filter.classify import step_copied
from ..mail.compose import Addresses, ApprovalContent, ReviewInfo, Short, compose_approval
from ..review.payload import install_secret, reply_token, trim_questions
from ..metadata.generate import Metadata, generate_metadata
from ..models import ArtifactSpec, Lesson, State, StepResult
from ..thumbnail.contract import ThumbnailError, ThumbnailRequest
from ..thumbnail.placeholder import PlaceholderThumbnailProvider
from ..transcribe.choice import can_plan_trim, has_full_transcript
from ..transcribe.faster_whisper_local import load_valid, step_accepted
from . import fake_steps


def _work(ctx: Context, lesson: Lesson) -> Path:
    return ctx.cfg.work_dir / lesson.code


def _main(ctx: Context, lesson: Lesson):
    """(raw file, profile) of the lesson's main (longest) recording."""
    rows, profiles = ctx.db.recordings_for(lesson.id), ctx.db.profiles_for(lesson.id)
    if not rows or not profiles:
        raise PermanentError(f"{lesson.code}: no probed recording")
    i = max(range(len(profiles)), key=lambda k: profiles[k].duration)
    return _work(ctx, lesson) / "raw" / Path(rows[i]["phone_path"]).name, profiles[i]


def _recording_name(ctx: Context, lesson: Lesson) -> str | None:
    """The main recording's file name without its extension: a hint for the AI (a visiting rabbi's name)."""
    try:
        return _main(ctx, lesson)[0].stem
    except PermanentError:
        return None


def step_transcribed(ctx: Context, lesson: Lesson) -> StepResult:
    """Plan the trim and write the edit list."""
    work = _work(ctx, lesson)
    _, profile = _main(ctx, lesson)
    retrim = lesson.data.get("retrim")  # set when the owner rejected the cut: plan it again
    if not can_plan_trim(lesson):  # no transcript: nothing to base a cut on
        plan = TrimPlan(0.0, profile.duration, False, False, ("not_transcribed",))
    else:
        if ctx.llm is None:
            raise PermanentError("trim planning needs an LLM")
        transcript = load_valid(work / "transcript.json")
        if transcript is None:
            raise PermanentError(f"{lesson.code}: transcript.json is missing or damaged")
        extra = {"feedback": retrim["feedback"], "previous": lesson.data.get("trim", {})} if retrim else {}
        plan = plan_trim(transcript, profile.duration, ctx.cfg.trim, ctx.llm, **extra)
    e = ctx.cfg.edit
    logos = (Logo(e.logo_path, e.logo_x, e.logo_y, e.logo_width, e.logo_opacity),) if e.logo_path else ()
    edl = edl_from_trim(plan, "A", e.intro_path or None, e.outro_path or None, logos)
    path = work / "edl.json"
    write_edl(path, edl)
    faults.crash_point("after_effect")
    trim = {
        "start": plan.start, "end": plan.end, "duration": profile.duration,
        "trimmed_start": plan.trimmed_start, "trimmed_end": plan.trimmed_end,
        "flags": list(plan.flags), "reason_he": plan.reason_he,
        "proposed_start": plan.proposed_start, "proposed_end": plan.proposed_end,
    }
    revision = int(retrim["version"]) if retrim else 1
    return StepResult(State.TRIM_PLANNED, [ArtifactSpec("edl", path, revision=revision)], data_updates={"trim": trim})


def step_trim_planned(ctx: Context, lesson: Lesson) -> StepResult:
    """Render the finished video."""
    work = _work(ctx, lesson)
    raw, profile = _main(ctx, lesson)
    out = work / "final.mp4"
    edit = ctx.cfg.edit
    target = target_for(profile, edit.fps, edit.max_fps)  # the recording's own frame rate unless fixed in config
    result = render_mod.render(
        read_edl(work / "edl.json"), {"A": raw}, {"A": plan_normalization(profile, target)},
        {"A": profile.has_audio}, out, dataclasses.replace(edit, fps=target.fps),
    )
    faults.crash_point("after_effect")
    return StepResult(
        State.EDITED,
        [ArtifactSpec("edited", out, revision=int(lesson.data.get("retrim", {}).get("version", 1)))],
        data_updates={"intro_duration": result.intro_duration, "body_duration": result.body_duration},
    )


def step_edited(ctx: Context, lesson: Lesson) -> StepResult:
    """Upload as PRIVATE, exactly once, and read the privacy back (the API default is public)."""
    host, video = ctx.video_host, _work(ctx, lesson) / "final.mp4"
    retrim = lesson.data.get("retrim")
    # A re-cut is a NEW video (YouTube cannot replace the file): its own code, its own action key.
    code, key = (lesson.code, f"upload:{lesson.code}") if not retrim else (
        f"{lesson.code}-r{retrim['version']}", f"upload:{lesson.code}:r{retrim['version']}")
    video_id = ctx.actions.perform(
        key, "upload", lesson.id,
        do=lambda: host.upload_private(code, video),
        reconcile=lambda: host.find_by_code(code),
    )
    if host.privacy(video_id) != "private":
        host.set_privacy(video_id, "private")
    data_updates = {}
    if retrim and lesson.youtube_video_id:  # the earlier video stays on YouTube, private
        data_updates["previous_video_ids"] = [*lesson.data.get("previous_video_ids", []), lesson.youtube_video_id]
    return StepResult(State.UPLOADED_PRIVATE, updates={"youtube_video_id": video_id}, data_updates=data_updates)


def step_uploaded_private(ctx: Context, lesson: Lesson) -> StepResult:
    """Titles, description, chapters, playlist, Shorts and the thumbnail. What is offered is kept on
    the lesson so the reply can later be checked against it."""
    work = _work(ctx, lesson)
    trim = lesson.data["trim"]
    skipped = not has_full_transcript(lesson)
    if lesson.data.get("retrim"):
        return _uploaded_again(ctx, lesson)
    if skipped:  # no full transcript, so nothing for the AI to read: the owner writes the title in the reply
        meta = Metadata(
            None, None, None, None,
            (f"שיעור חדש {lesson.code}", f"שיעור חדש {lesson.code} (ב)", f"שיעור חדש {lesson.code} (ג)"),
            "", (), (), ("edges_only" if can_plan_trim(lesson) else "not_transcribed",),
        )
    else:
        if ctx.llm is None or ctx.catalog is None:
            raise PermanentError("metadata needs an LLM and a catalog")
        transcript = load_valid(work / "transcript.json")
        if transcript is None:
            raise PermanentError(f"{lesson.code}: transcript.json is missing or damaged")
        meta = generate_metadata(
            transcript, trim["duration"], ctx.catalog, ctx.style_guide, ctx.llm,
            intro_duration=float(lesson.data.get("intro_duration", 0.0)),
            trim_start=trim["start"], trim_end=trim["end"], recording_name=_recording_name(ctx, lesson),
        )
    metadata_path = work / "metadata.json"
    atomic_write_text(metadata_path, json.dumps(_meta_json(meta), ensure_ascii=False, indent=2))

    artifacts = [ArtifactSpec("metadata", metadata_path)]
    placeholder = False
    from_youtube = ctx.cfg.thumbnail.mode == "youtube"  # YouTube keeps its own suggestion: nothing to make or approve
    if not from_youtube:
        request = ThumbnailRequest(
            request_id=f"{lesson.code}-r1", lesson_code=lesson.code, video_path=str(work / "final.mp4"),
            transcript_path=None if skipped else str(work / "transcript.json"),
            rabbi=ctx.catalog.rabbis.get(meta.rabbi_id or "") if ctx.catalog else None,
            series=ctx.catalog.series[meta.series_id].name if ctx.catalog and meta.series_id else None,
            output_dir=str(work / "thumbnail"),
        )
        provider = ctx.thumbnails or PlaceholderThumbnailProvider()
        result = provider.generate(request)
        placeholder = ctx.thumbnails is None
        if isinstance(result, ThumbnailError):  # never block the lesson: carry on with the placeholder
            result = PlaceholderThumbnailProvider().generate(request)
            placeholder = True
            if isinstance(result, ThumbnailError):
                raise PermanentError(f"no thumbnail could be made: {result.message}")
        artifacts.append(ArtifactSpec("thumbnail", result.path))
    faults.crash_point("after_effect")
    offered = {
        "titles": list(meta.titles),
        "playlist_id": meta.playlist_id,
        "playlists": dict(ctx.catalog.playlists) if ctx.catalog else {},
        "playlist_hints": _playlist_hints(ctx.catalog),
        "flags": list(meta.flags),
        "thumbnail_is_placeholder": placeholder,
        "thumbnail_from_youtube": from_youtube,
    }
    return StepResult(State.READY_FOR_REVIEW, artifacts, data_updates={"offered": offered})


def _uploaded_again(ctx: Context, lesson: Lesson) -> StepResult:
    """After a re-cut: what the owner chose (titles, playlist, thumbnail) stays, but the description's
    chapters and the Shorts are tied to the times in the video, so they are made again for the new cut."""
    work = _work(ctx, lesson)
    old = _read_json(work / "metadata.json")
    if has_full_transcript(lesson):
        if ctx.llm is None or ctx.catalog is None:
            raise PermanentError("metadata needs an LLM and a catalog")
        transcript = load_valid(work / "transcript.json")
        if transcript is None:
            raise PermanentError(f"{lesson.code}: transcript.json is missing or damaged")
        trim = lesson.data["trim"]
        new = _meta_json(generate_metadata(
            transcript, trim["duration"], ctx.catalog, ctx.style_guide, ctx.llm,
            intro_duration=float(lesson.data.get("intro_duration", 0.0)),
            trim_start=trim["start"], trim_end=trim["end"], recording_name=_recording_name(ctx, lesson),
        ))
        old.update(description=new["description"], chapters=new["chapters"], shorts=new["shorts"])
    atomic_write_text(work / "metadata.json", json.dumps(old, ensure_ascii=False, indent=2))
    faults.crash_point("after_effect")
    return StepResult(State.READY_FOR_REVIEW)


def _playlist_hints(catalog) -> dict:
    """playlist id -> names of the series that belong to it (they help to recognise a title)."""
    hints: dict[str, list[str]] = {}
    for series in (catalog.series.values() if catalog else ()):
        if series.playlist_id:
            hints.setdefault(series.playlist_id, []).append(series.name)
    return hints


def _meta_json(meta) -> dict:
    return {
        "rabbi_id": meta.rabbi_id, "series_id": meta.series_id, "playlist_id": meta.playlist_id,
        "new_series_suggestion": meta.new_series_suggestion, "titles": list(meta.titles),
        "description": meta.description, "flags": list(meta.flags),
        "chapters": [{"start": c.start, "title": c.title} for c in meta.chapters],
        "shorts": [{"start": s.start, "end": s.end, "title": s.title, "why_he": s.why_he} for s in meta.shorts],
    }


def step_ready_for_review(ctx: Context, lesson: Lesson) -> StepResult:
    """Send the Hebrew approval email, once. After a re-cut (the video was made and uploaded again),
    this sends the next version instead, with what the owner also asked to change."""
    retrim = lesson.data.get("retrim")
    if retrim:
        return _revision_email(
            ctx, lesson, {**dict(retrim.get("others", {})), "trim": str(retrim["feedback"] or "")},
            int(retrim["version"]), ["retrim_done"], {"retrim": None},
        )
    work = _work(ctx, lesson)
    meta = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    offered, trim = lesson.data["offered"], lesson.data["trim"]
    catalog = ctx.catalog
    playlist_name = catalog.playlists.get(meta["playlist_id"] or "", "") if catalog else ""
    first_thumb = ctx.db.latest_artifact(lesson.id, "thumbnail")
    content = ApprovalContent(
        code=lesson.code, version=1, subject_title=meta["titles"][0], video_name=lesson.code,
        preview_url=f"https://www.youtube.com/watch?v={lesson.youtube_video_id}",
        playlist_name=playlist_name, titles=meta["titles"], description=meta["description"],
        other_playlists=[n for i, n in offered["playlists"].items() if i != meta["playlist_id"]],
        shorts=[Short(s["start"], s["end"], s["why_he"]) for s in meta["shorts"]],
        trim_start=trim["start"] if trim["trimmed_start"] else None,
        trim_end=trim["end"] if trim["trimmed_end"] else None,
        warnings=[*lesson.data.get("warnings", []), *trim["flags"], *offered["flags"]],
        thumbnail_path=Path(first_thumb["path"]) if first_thumb else None,
        thumbnail_is_placeholder=bool(offered.get("thumbnail_is_placeholder")),
        thumbnail_from_youtube=bool(offered.get("thumbnail_from_youtube")),
    )
    review = _review_info(ctx, lesson, 1, meta["playlist_id"], trim, offered["flags"])
    content = dataclasses.replace(content, review=review)
    m = ctx.cfg.mail
    msg = compose_approval(content, Addresses(m.sender, m.to, m.message_id_domain))
    message_id = msg["Message-ID"]
    ctx.actions.perform(
        f"mail:{lesson.code}:v1", "mail", lesson.id,
        do=lambda: ctx.mailbox.send(msg),
        reconcile=lambda: True if ctx.mailbox.has(message_id) else None,
    )
    return StepResult(
        State.AWAITING_REPLY,
        data_updates={**_sent_updates(ctx, [], message_id), **_token_updates(lesson, review, 1),
                      "subject_title": meta["titles"][0]},
    )


def _review_info(
    ctx: Context, lesson: Lesson, version: int, playlist_id: str | None, trim: dict, flags,
) -> ReviewInfo | None:
    """The review page's share of an approval email, or None when no page is configured."""
    page = ctx.cfg.mail.review_page_url
    if not page:
        return None
    token = reply_token(install_secret(ctx.db), lesson.code, version)
    offered = lesson.data.get("offered", {})
    return ReviewInfo(
        page_url=page, token=token, playlists=dict(offered.get("playlists", {})), playlist_id=playlist_id,
        questions=trim_questions(trim), needs_name="guest_name_unknown" in flags,
    )


def _token_updates(lesson: Lesson, review: ReviewInfo | None, version: int) -> dict:
    """`reply_tokens`: one entry per approval email sent (entry N-1 belongs to version N), "" for a version
    sent without a review link, so the LAST entry is always the code of the latest email and an older
    code can never pass for it. Setting entry N-1 again (a retried send) changes nothing."""
    known = list(lesson.data.get("reply_tokens", []))
    if review is None and not known:
        return {}  # no review page was ever used for this lesson
    known = known[: version - 1]
    known += [""] * (version - 1 - len(known))
    return {"reply_tokens": [*known, review.token if review else ""]}


def _sent_updates(ctx: Context, sent: list[str], message_id: str) -> dict:
    """`sent_message_ids` (and the mail thread) after sending `message_id`. If Gmail gave the mail
    another Message-ID, that one is added after ours: a reply names it in In-Reply-To."""
    real, thread_id = ctx.mailbox.sent_as(message_id)
    updates: dict = {"sent_message_ids": [*sent, message_id, *([real] if real != message_id else [])]}
    if thread_id:
        updates["thread_id"] = thread_id
    return updates


# Items the AI can do again from the transcript; a rejected thumbnail goes back to the thumbnail
# provider; a rejected trim cannot be redone by this step (see below).
_AI_ITEMS = ("title", "description", "shorts", "playlist")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def step_revising(ctx: Context, lesson: Lesson) -> StepResult:
    """The owner rejected some items: make new versions of just those (with the owner's words as
    guidance), keep everything else, and send the next approval email. Safe to run again after a
    crash: the new metadata is written to its own versioned file first and reused, so the version
    that gets emailed is the version that was stored."""
    revise = {k: str(v or "") for k, v in dict(lesson.data.get("revise", {})).items()}
    version = int(lesson.data.get("revision", 1)) + 1
    notes: list[str] = []  # for this email only
    if "trim" in revise:
        if not can_plan_trim(lesson):  # no transcript: nothing to base a new cut on
            notes.append("retrim_needs_transcript")
        else:  # YouTube cannot replace the file: plan, render and upload again as a new video
            others = {k: v for k, v in revise.items() if k != "trim"}
            return StepResult(State.TRANSCRIBED, data_updates={
                "retrim": {"version": version, "feedback": revise["trim"], "others": others}, "revise": {},
            })
    return _revision_email(ctx, lesson, revise, version, notes, {})


def _revision_email(
    ctx: Context, lesson: Lesson, revise: dict[str, str], version: int, notes: list[str], extra: dict,
) -> StepResult:
    """Make the new version of the rejected items and send the next email (see step_revising)."""
    work = _work(ctx, lesson)
    skipped = not has_full_transcript(lesson)
    old = _read_json(work / "metadata.json")

    versioned = work / f"metadata.v{version}.json"
    if versioned.is_file():
        merged = _read_json(versioned)
    else:
        merged = dict(old)
        wanted = [i for i in _AI_ITEMS if i in revise]
        if wanted and skipped:
            # nothing to read, so nothing for the AI to redo
            notes.append("revise_needs_full_transcript" if can_plan_trim(lesson) else "revise_needs_transcript")
        elif wanted:
            if ctx.llm is None or ctx.catalog is None:
                raise PermanentError("revising needs an LLM and a catalog")
            transcript = load_valid(work / "transcript.json")
            if transcript is None:
                raise PermanentError(f"{lesson.code}: transcript.json is missing or damaged")
            trim = lesson.data["trim"]
            fresh = generate_metadata(
                transcript, trim["duration"], ctx.catalog, ctx.style_guide, ctx.llm,
                intro_duration=float(lesson.data.get("intro_duration", 0.0)),
                trim_start=trim["start"], trim_end=trim["end"], recording_name=_recording_name(ctx, lesson),
                feedback={i: revise[i] for i in wanted},
                previous={"titles": old["titles"], "description": old["description"],
                          "playlist_id": old["playlist_id"]},
            )
            new = _meta_json(fresh)
            if "title" in revise:
                merged["titles"] = new["titles"]
            if "description" in revise:
                merged["description"], merged["chapters"] = new["description"], new["chapters"]
            if "shorts" in revise:
                merged["shorts"] = new["shorts"]
            if "playlist" in revise:
                merged["playlist_id"] = new["playlist_id"]
                merged["flags"] = new["flags"]
        atomic_write_text(versioned, json.dumps(merged, ensure_ascii=False, indent=2))
    atomic_write_text(work / "metadata.json", json.dumps(merged, ensure_ascii=False, indent=2))
    faults.crash_point("after_effect")

    offered = dict(lesson.data.get("offered", {}))
    offered.update(titles=list(merged["titles"]), playlist_id=merged["playlist_id"], flags=list(merged["flags"]))
    artifacts = [ArtifactSpec("metadata", work / f"metadata.v{version}.json", revision=version)]

    thumb_path = None
    if "thumbnail" in revise and not offered.get("thumbnail_from_youtube"):
        catalog = ctx.catalog
        request = ThumbnailRequest(
            request_id=f"{lesson.code}-r{version}", lesson_code=lesson.code, video_path=str(work / "final.mp4"),
            transcript_path=None if skipped else str(work / "transcript.json"),
            rabbi=catalog.rabbis.get(merged.get("rabbi_id") or "") if catalog else None,
            series=catalog.series[merged["series_id"]].name if catalog and merged.get("series_id") else None,
            output_dir=str(work / "thumbnail"), revision=version, feedback=revise["thumbnail"] or None,
        )
        result = (ctx.thumbnails or PlaceholderThumbnailProvider()).generate(request)
        if isinstance(result, ThumbnailError):  # a placeholder rather than no thumbnail
            result = PlaceholderThumbnailProvider().generate(request)
            offered["thumbnail_is_placeholder"] = True
            if isinstance(result, ThumbnailError):
                raise PermanentError(f"no thumbnail could be made: {result.message}")
        thumb_path = result.path
        artifacts.append(ArtifactSpec("thumbnail", thumb_path, revision=version))
        faults.crash_point("after_effect")

    latest_thumb = ctx.db.latest_artifact(lesson.id, "thumbnail")
    catalog = ctx.catalog
    trim = lesson.data["trim"]
    sent = list(lesson.data.get("sent_message_ids", []))
    content = ApprovalContent(
        code=lesson.code, version=version,
        subject_title=lesson.data.get("subject_title") or old["titles"][0], video_name=lesson.code,
        preview_url=f"https://www.youtube.com/watch?v={lesson.youtube_video_id}",
        playlist_name=catalog.playlists.get(merged["playlist_id"] or "", "") if catalog else "",
        titles=merged["titles"], description=merged["description"],
        other_playlists=[n for i, n in offered.get("playlists", {}).items() if i != merged["playlist_id"]],
        shorts=[Short(s["start"], s["end"], s["why_he"]) for s in merged["shorts"]],
        trim_start=trim["start"] if trim["trimmed_start"] else None,
        trim_end=trim["end"] if trim["trimmed_end"] else None,
        warnings=[*lesson.data.get("warnings", []), *trim["flags"], *merged["flags"], *notes,
                  *(["previous_video_private"] if lesson.data.get("previous_video_ids") else [])],
        thumbnail_path=thumb_path or (Path(latest_thumb["path"]) if latest_thumb else None),
        thumbnail_is_placeholder=bool(offered.get("thumbnail_is_placeholder")),
        thumbnail_from_youtube=bool(offered.get("thumbnail_from_youtube")),
        revised=[i for i in ("title", "description", "shorts", "playlist", "thumbnail", "trim") if i in revise],
        feedback=revise, approved_items=[k for k in dict(lesson.data.get("approved", {}))],
        publish_held=bool(lesson.data.get("publish_held")),
    )
    review = _review_info(ctx, lesson, version, merged["playlist_id"], trim, merged["flags"])
    content = dataclasses.replace(content, review=review)
    m = ctx.cfg.mail
    msg = compose_approval(
        content, Addresses(m.sender, m.to, m.message_id_domain),
        in_reply_to=sent[-1] if sent else None, references=sent,
    )
    message_id = msg["Message-ID"]
    ctx.actions.perform(
        f"mail:{lesson.code}:v{version}", "mail", lesson.id,
        do=lambda: ctx.mailbox.send(msg),
        reconcile=lambda: True if ctx.mailbox.has(message_id) else None,
    )
    return StepResult(
        State.AWAITING_REPLY, artifacts,
        data_updates={
            "revision": version, **_sent_updates(ctx, sent, message_id), **_token_updates(lesson, review, version), "revise": {},
            "publish_held": None, "offered": offered, **extra,
        },
    )


def step_publish_approved(ctx: Context, lesson: Lesson) -> StepResult:
    """Put what the owner approved on the (still private) video, then make it public.

    Order matters: title, description, playlist and thumbnail first, public last, so a video is never
    public while it still has a placeholder title. Every call is a "make it so", safe to repeat, and
    is remembered per exact content so a crash never repeats it needlessly. Re-reads the lesson
    first: publishing is the one step that must never run on stale information."""
    fresh = ctx.db.get_lesson(lesson.id)
    if fresh.state != State.PUBLISH_APPROVED or fresh.status != "active":
        raise StateConflict(f"{lesson.code} is no longer approved for publishing")
    video_id = fresh.youtube_video_id
    if not video_id:
        raise PermanentError(f"{lesson.code} has no video id to publish")
    if not fresh.chosen_title or not fresh.playlist_id:
        raise PermanentError(f"{lesson.code}: no approved title or playlist to publish with")
    work = _work(ctx, fresh)
    description = _read_json(work / "metadata.json")["description"]
    from_youtube = bool(fresh.data.get("offered", {}).get("thumbnail_from_youtube"))  # nothing of ours to upload
    thumb = None if from_youtube else ctx.db.latest_artifact(fresh.id, "thumbnail")
    if thumb is None and not from_youtube:
        raise PermanentError(f"{lesson.code}: no thumbnail to publish with")
    host = ctx.video_host

    def once(key: str, kind: str, do):
        return ctx.actions.perform(key, kind, fresh.id, do=do, idempotent=True)

    content = hashlib.sha256(f"{fresh.chosen_title}\0{description}".encode("utf-8")).hexdigest()[:12]
    once(f"details:{lesson.code}:{video_id}:{content}", "details",
         lambda: host.update_metadata(video_id, fresh.chosen_title, description) or True)
    once(f"playlist:{lesson.code}:{video_id}:{fresh.playlist_id}", "playlist",
         lambda: host.add_to_playlist(video_id, fresh.playlist_id))
    if thumb is not None:
        once(f"thumbnail:{lesson.code}:{video_id}:{thumb['sha256'][:12]}", "thumbnail",
             lambda: host.set_thumbnail(video_id, Path(thumb["path"])) or True)
    # "Public" is deliberately NOT in the action log: a record from an earlier publication (before a
    # cancel) must never suppress a later one. The remote state is read every time.
    if host.privacy(video_id) != "public":
        host.set_privacy(video_id, "public")
        faults.crash_point("after_effect")
    if host.privacy(video_id) != "public":
        raise RetryableError(f"{lesson.code}: video is still not public after publishing")
    return StepResult(State.PUBLISHED)


def build_real_steps() -> dict:
    steps = dict(fake_steps.build_fake_steps())
    steps.update(
        {
            State.PUBLISH_APPROVED: step_publish_approved,
            State.REVISING: step_revising,
            State.DISCOVERED: step_discovered,
            State.COPIED: step_copied,
            State.ACCEPTED: step_accepted,
            State.TRANSCRIBED: step_transcribed,
            State.TRIM_PLANNED: step_trim_planned,
            State.EDITED: step_edited,
            State.UPLOADED_PRIVATE: step_uploaded_private,
            State.READY_FOR_REVIEW: step_ready_for_review,
        }
    )
    return steps
