"""The real REVISING step: redo only what the owner rejected, keep the rest, send the next email."""

import dataclasses
import json
from email import policy
from email.parser import BytesParser


from shiur.config import TranscribeConfig
from shiur.fakes.llm import ScriptedLLM
from shiur.ingest.ingest import discover
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.steps.real_steps import build_real_steps
from test_real_steps import respond as first_answer, rig  # noqa: F401  (rig is a fixture)

NEW_TITLES = ["כותרת חדשה א", "כותרת חדשה ב", "כותרת חדשה ג"]


def answer(prompt):
    out = first_answer(prompt)
    if "rejected an earlier version" in prompt and "prepare the YouTube details" in prompt:
        out = {**out, "titles": NEW_TITLES, "description": "תיאור חדש.", "playlist_id": "PL-H"}
    return out


def to_review(ctx, mode="always"):
    ctx.cfg = dataclasses.replace(ctx.cfg, transcribe=TranscribeConfig(mode=mode))
    ctx.llm = ScriptedLLM(answer)
    discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
    orchestrator = Orchestrator(ctx, build_real_steps(), ctx.cfg.retry)
    orchestrator.run_until_idle()
    return orchestrator, ctx.db.list_lessons()[0]


def reject(ctx, lesson, revise):
    ctx.db.set_lesson_data(lesson.code, {"revise": revise, "approved": {"playlist": "PL-G"}})
    ctx.db.set_state(lesson.code, State.REVISING, expected=State.AWAITING_REPLY, reason="test")


def email(ctx, message_id):
    return BytesParser(policy=policy.default).parsebytes(ctx.mailbox._path(message_id).read_bytes())


def test_only_the_rejected_items_are_redone_and_the_next_email_is_sent(rig):  # noqa: F811
    ctx = rig
    orchestrator, lesson = to_review(ctx)
    work = ctx.cfg.work_dir / lesson.code
    first = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    reject(ctx, lesson, {"title": "קצר יותר", "thumbnail": "כהה מדי"})
    orchestrator.run_until_idle()

    lesson = ctx.db.get_lesson(lesson.id)
    assert (lesson.state, lesson.status) == (State.AWAITING_REPLY, "active")
    assert lesson.data["revision"] == 2 and lesson.data["revise"] == {} and lesson.data["publish_held"] is None
    now = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    assert now["titles"] == NEW_TITLES and lesson.data["offered"]["titles"] == NEW_TITLES
    assert now["description"] == first["description"]  # not rejected: kept
    assert now["playlist_id"] == first["playlist_id"] == "PL-G"  # the AI's other answers are ignored
    assert (work / "metadata.v2.json").is_file()
    assert any("placeholder_r2" in p.name for p in (work / "thumbnail").iterdir())
    prompt = ctx.llm.prompts[-1]
    assert "קצר יותר" in prompt and "כהה מדי" not in prompt  # only AI items go to the AI

    ids = lesson.data["sent_message_ids"]
    assert len(ids) == 2 and ctx.mailbox.has(ids[1])
    msg = email(ctx, ids[1])
    assert msg["In-Reply-To"] == ids[0] and msg["Subject"] == email(ctx, ids[0])["Subject"]
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "קצר יותר" in body and NEW_TITLES[0] in body


def test_a_rejected_playlist_gets_the_new_answer(rig):  # noqa: F811
    ctx = rig
    orchestrator, lesson = to_review(ctx)
    reject(ctx, lesson, {"playlist": "זה הלכה"})
    orchestrator.run_until_idle()
    work = ctx.cfg.work_dir / lesson.code
    now = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    assert now["playlist_id"] == "PL-H" and now["titles"] == ["כותרת א", "כותרת ב", "כותרת ג"]
    assert ctx.db.get_lesson(lesson.id).data["offered"]["playlist_id"] == "PL-H"


def test_a_rejected_trim_makes_a_new_cut_and_a_new_video(rig):  # noqa: F811
    ctx = rig
    orchestrator, lesson = to_review(ctx)
    work = ctx.cfg.work_dir / lesson.code
    old_video = lesson.youtube_video_id
    old_meta = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    reject(ctx, lesson, {"trim": "חתכת יותר מדי בהתחלה", "title": "קצר יותר"})
    orchestrator.run_until_idle()

    lesson = ctx.db.get_lesson(lesson.id)
    assert (lesson.state, lesson.status) == (State.AWAITING_REPLY, "active")
    assert lesson.youtube_video_id and lesson.youtube_video_id != old_video  # a new video
    assert lesson.data["previous_video_ids"] == [old_video]
    assert ctx.video_host.privacy(old_video) == "private" and ctx.video_host.privacy(lesson.youtube_video_id) == "private"
    assert lesson.data["retrim"] is None and lesson.data["revision"] == 2
    assert any("rejected the earlier cut" in p and "חתכת יותר מדי" in p for p in ctx.llm.prompts)  # the AI was told
    now = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    assert now["titles"] == NEW_TITLES  # the title the owner also rejected was redone at the end
    assert now["playlist_id"] == old_meta["playlist_id"]  # what was not rejected stays
    assert ctx.db.latest_artifact(lesson.id, "edited")["revision"] == 2

    ids = lesson.data["sent_message_ids"]
    assert len(ids) == 2
    msg = email(ctx, ids[1])
    assert msg["In-Reply-To"] == ids[0]
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert lesson.youtube_video_id in body and "הסרטון הקודם" in body


def test_a_rejected_trim_without_a_transcript_is_explained(rig):  # noqa: F811
    ctx = rig
    orchestrator, lesson = to_review(ctx, mode="never")
    old_video = lesson.youtube_video_id
    reject(ctx, lesson, {"trim": "חתכת יותר מדי"})
    orchestrator.run_until_idle()
    lesson = ctx.db.get_lesson(lesson.id)
    assert lesson.state == State.AWAITING_REPLY and lesson.youtube_video_id == old_video
    body = email(ctx, lesson.data["sent_message_ids"][-1]).get_body(preferencelist=("plain",)).get_content()
    assert "אי אפשר לחתוך מחדש" in body


def test_without_a_transcript_the_ai_is_not_asked_and_the_owner_is_told(rig):  # noqa: F811
    ctx = rig
    orchestrator, lesson = to_review(ctx, mode="never")
    assert lesson.data["transcribe"] == "skip"
    calls = len(ctx.llm.prompts)
    reject(ctx, lesson, {"title": "לא טוב"})
    orchestrator.run_until_idle()
    lesson = ctx.db.get_lesson(lesson.id)
    assert lesson.state == State.AWAITING_REPLY and len(ctx.llm.prompts) == calls
    body = email(ctx, lesson.data["sent_message_ids"][-1]).get_body(preferencelist=("plain",)).get_content()
    assert "אין תמלול" in body


def test_with_only_the_edges_a_cut_can_be_redone_but_the_titles_cannot(rig):  # noqa: F811
    ctx = rig
    orchestrator, lesson = to_review(ctx, mode="edges")
    assert lesson.data["transcribe"] == "edges"
    old_video = lesson.youtube_video_id
    reject(ctx, lesson, {"trim": "חתכת יותר מדי", "title": "לא טוב"})
    orchestrator.run_until_idle()
    lesson = ctx.db.get_lesson(lesson.id)
    assert (lesson.state, lesson.status) == (State.AWAITING_REPLY, "active")
    assert lesson.youtube_video_id != old_video  # the trim was planned again from the start and the end
    assert any("rejected the earlier cut" in p for p in ctx.llm.prompts)
    assert not any("prepare the YouTube details" in p for p in ctx.llm.prompts)  # never: no full transcript
    body = email(ctx, lesson.data["sent_message_ids"][-1]).get_body(preferencelist=("plain",)).get_content()
    assert "תומללו רק ההתחלה והסוף" in body and "אין תמלול לשיעור" not in body


def test_running_the_step_again_reuses_the_stored_version(rig):  # noqa: F811
    from shiur.steps.real_steps import step_revising

    ctx = rig
    orchestrator, lesson = to_review(ctx)
    reject(ctx, lesson, {"title": "קצר יותר"})
    revising = ctx.db.get_lesson(lesson.id)
    first = step_revising(ctx, revising)
    calls = len(ctx.llm.prompts)
    second = step_revising(ctx, revising)  # as after a crash before the commit
    assert len(ctx.llm.prompts) == calls  # the stored version is reused, the AI is not asked again
    assert first.data_updates["sent_message_ids"] == second.data_updates["sent_message_ids"]
    assert len(ctx.mailbox.attempts()) == 2  # v1 and v2, never v2 twice
