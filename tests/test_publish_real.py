"""The real PUBLISH_APPROVED step: put the approved details on the private video, then make it public."""

import pytest

from shiur.errors import PermanentError
from shiur.fakes.video_host import FakeVideoHost
from shiur.models import State
from shiur.steps.real_steps import step_publish_approved
from test_real_steps import rig  # noqa: F401  (a fixture)
from test_revising import to_review


class Recording(FakeVideoHost):
    calls: list

    def __init__(self, root):
        super().__init__(root)
        self.calls = []

    def update_metadata(self, video_id, title, description):
        self.calls.append("details")
        super().update_metadata(video_id, title, description)

    def add_to_playlist(self, video_id, playlist_id):
        self.calls.append("playlist")
        return super().add_to_playlist(video_id, playlist_id)

    def set_thumbnail(self, video_id, image):
        self.calls.append("thumbnail")
        super().set_thumbnail(video_id, image)

    def set_privacy(self, video_id, privacy):
        self.calls.append(privacy)
        super().set_privacy(video_id, privacy)


def approve(ctx, lesson, title="הכותרת שנבחרה", playlist="PL-G"):
    ctx.db.record_reply(
        lesson.id, State.AWAITING_REPLY, message_id=f"<ok-{lesson.code}>", thread_id=None, subject="re",
        new_state=State.PUBLISH_APPROVED, updates={"chosen_title": title, "playlist_id": playlist},
        data_updates={"approved": {"title": True, "playlist": True, "thumbnail": True}},
        event_kind="reply_applied", detail={},
    )
    return ctx.db.get_lesson(lesson.id)


def test_details_come_first_and_public_comes_last(rig):  # noqa: F811
    ctx = rig
    _, lesson = to_review(ctx)
    ctx.video_host = Recording(ctx.cfg.fake_dir / "videos")
    ctx.video_host.root.mkdir(parents=True, exist_ok=True)
    approved = approve(ctx, lesson)
    step_publish_approved(ctx, approved)
    assert ctx.video_host.calls == ["details", "playlist", "thumbnail", "public"]
    seen = ctx.video_host.details(approved.youtube_video_id)
    assert seen["title"] == "הכותרת שנבחרה" and seen["playlists"] == ["PL-G"] and seen["description"]
    assert seen["thumbnail"].endswith(".png") and seen["history"] == ["private", "public"]


def test_with_youtubes_own_thumbnail_nothing_is_made_shown_or_uploaded(rig):  # noqa: F811
    import dataclasses
    from shiur.config import ThumbnailConfig

    ctx = rig
    ctx.cfg = dataclasses.replace(ctx.cfg, thumbnail=ThumbnailConfig(mode="youtube"))
    _, lesson = to_review(ctx)
    assert ctx.db.latest_artifact(lesson.id, "thumbnail") is None
    assert ctx.db.get_lesson(lesson.id).data["offered"]["thumbnail_from_youtube"] is True
    import email
    from email import policy

    sent = sorted(ctx.mailbox.outbox.glob("*.eml"), key=lambda p: p.stat().st_mtime)
    mail = email.message_from_bytes(sent[-1].read_bytes(), policy=policy.default)
    text = mail.get_body(("plain",)).get_content()
    assert "ש-YouTube מציע בעצמו" in text and "מצורפת למכתב" not in text
    assert not [p for p in mail.walk() if p.get_content_maintype() == "image"]  # no picture attached

    ctx.video_host = Recording(ctx.cfg.fake_dir / "videos")
    ctx.video_host.root.mkdir(parents=True, exist_ok=True)
    approved = approve(ctx, lesson)
    step_publish_approved(ctx, approved)
    assert ctx.video_host.calls == ["details", "playlist", "public"]  # no thumbnail call at all


def test_running_it_again_repeats_nothing(rig):  # noqa: F811
    ctx = rig
    _, lesson = to_review(ctx)
    ctx.video_host = Recording(ctx.cfg.fake_dir / "videos")
    approved = approve(ctx, lesson)
    step_publish_approved(ctx, approved)
    ctx.video_host.calls.clear()
    step_publish_approved(ctx, approved)
    assert ctx.video_host.calls == []  # remembered; the video is already public


def test_a_changed_title_is_applied_again(rig):  # noqa: F811
    ctx = rig
    _, lesson = to_review(ctx)
    ctx.video_host = Recording(ctx.cfg.fake_dir / "videos")
    step_publish_approved(ctx, approve(ctx, lesson, title="כותרת ראשונה"))
    ctx.video_host.set_privacy(lesson.youtube_video_id, "private")  # cancelled, then approved again
    ctx.db.conn.execute("UPDATE lessons SET chosen_title=?, state=? WHERE id=?",
                        ("כותרת שנייה", State.PUBLISH_APPROVED.value, lesson.id))
    ctx.video_host.calls.clear()
    step_publish_approved(ctx, ctx.db.get_lesson(lesson.id))
    assert ctx.video_host.calls == ["details", "public"]  # new title; playlist and thumbnail already done
    assert ctx.video_host.details(lesson.youtube_video_id)["title"] == "כותרת שנייה"


def test_without_an_approved_title_or_playlist_nothing_is_published(rig):  # noqa: F811
    ctx = rig
    _, lesson = to_review(ctx)
    ctx.db.set_state(lesson.code, State.PUBLISH_APPROVED, expected=State.AWAITING_REPLY, reason="bad")
    with pytest.raises(PermanentError):
        step_publish_approved(ctx, ctx.db.get_lesson(lesson.id))
    assert ctx.video_host.privacy(lesson.youtube_video_id) == "private"


def test_a_re_cut_video_gets_its_own_details_even_if_the_content_is_the_same(rig):  # noqa: F811
    """The remembered calls belong to one video: a new video (after a re-cut) must not skip them."""
    ctx = rig
    _, lesson = to_review(ctx)
    ctx.video_host = Recording(ctx.cfg.fake_dir / "videos")
    ctx.video_host.root.mkdir(parents=True, exist_ok=True)
    approved = approve(ctx, lesson)
    step_publish_approved(ctx, approved)
    new_video = ctx.video_host.upload_private(f"{lesson.code}-r2", ctx.cfg.work_dir / lesson.code / "final.mp4")
    ctx.db.set_state(lesson.code, State.AWAITING_REPLY, expected=State.PUBLISH_APPROVED, reason="test")
    ctx.db.set_state(lesson.code, State.PUBLISH_APPROVED, expected=State.AWAITING_REPLY, reason="test")
    ctx.db.conn.execute("UPDATE lessons SET youtube_video_id=? WHERE id=?", (new_video, lesson.id))
    ctx.db.conn.commit()
    step_publish_approved(ctx, ctx.db.get_lesson(lesson.id))
    seen = ctx.video_host.details(new_video)
    assert seen["title"] == "הכותרת שנבחרה" and seen["playlists"] == ["PL-G"] and seen["history"] == ["private", "public"]
