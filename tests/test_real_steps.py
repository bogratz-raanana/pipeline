"""The real steps wired together, with the slow or external parts replaced: FFmpeg (extract and
render), the Whisper model and the AI. A run with the real FFmpeg and Whisper is described in
PLAN.md (Phase 13 rehearsal)."""

import os
from pathlib import Path

import pytest

from shiur.config import Config, RetryConfig
from shiur.context import build_fake_context
from shiur.edit import render as render_mod
from shiur.edit.render import RenderResult
from shiur.fakes.llm import ScriptedLLM
from shiur.ingest.folder_device import FolderDevice
from shiur.ingest.ingest import discover
from shiur.metadata.catalog import parse_catalog
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.steps.real_steps import build_real_steps
from shiur.thumbnail.placeholder import PlaceholderThumbnailProvider
from shiur.transcribe import audio
from shiur.transcribe.faster_whisper_local import FasterWhisperTranscriber
from test_capture import probe
from test_transcribe import StubModel, write_wav


def respond(prompt):
    if "decide whether a video recorded on a phone is a lesson" in prompt:
        return {"is_lesson": True, "confidence": 0.95, "reason_he": "שיעור"}
    if "trim a recorded lesson" in prompt:
        return {"start_s": None, "end_s": None, "start_confidence": 0.9, "end_confidence": 0.9, "reason_he": ""}
    if "prepare the YouTube details" in prompt:
        return {
            "rabbi_id": "r1", "series_id": "s1", "playlist_id": "PL-G", "playlist_confidence": 0.9,
            "new_series_suggestion": None, "titles": ["כותרת א", "כותרת ב", "כותרת ג"],
            "description": "בשיעור נלמד.",
            "chapters": [{"raw_start_s": t, "title": f"נושא {t}"} for t in (100, 700, 1500, 2600)],
            "shorts": [{"raw_start_s": 900, "raw_end_s": 940, "title": "רגע", "why_he": "שלם"}],
        }
    raise AssertionError(prompt[:60])


@pytest.fixture
def rig(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path / "data", retry=RetryConfig(max_attempts=2, base_delay_s=0, max_delay_s=0))
    ctx = build_fake_context(cfg)
    phone = tmp_path / "phone"
    (phone / "DCIM").mkdir(parents=True)
    video = phone / "DCIM" / "a.MOV"
    video.write_bytes(b"x" * 100)
    os.utime(video, (1, 1))  # long since finished
    ctx.device = FolderDevice(phone, "P")
    ctx.ffprobe = lambda path: probe()
    ctx.transcriber = FasterWhisperTranscriber(cfg.transcribe, lambda c: StubModel())
    ctx.llm = ScriptedLLM(respond)
    ctx.catalog = parse_catalog({
        "rabbis": [{"id": "r1", "name": "הרב כהן"}],
        "playlists": [{"id": "PL-G", "name": "גמרא"}, {"id": "PL-H", "name": "הלכה"}],
        "series": [{"id": "s1", "name": "מסכת ברכות", "rabbi_id": "r1", "playlist_id": "PL-G"}],
    })
    ctx.thumbnails = PlaceholderThumbnailProvider()
    monkeypatch.setattr(audio, "extract", lambda v, w, s=None, e=None: write_wav(w))

    def fake_render(edl, sources, plans, has_audio, out, cfg_edit, **kw):
        Path(out).write_bytes(b"rendered")
        return RenderResult(Path(out), 3.0, edl.body_duration)

    monkeypatch.setattr(render_mod, "render", fake_render)
    yield ctx
    ctx.db.close()


def test_a_recording_goes_all_the_way_to_the_approval_email(rig):
    import dataclasses
    from shiur.config import TranscribeConfig
    ctx = rig
    ctx.cfg = dataclasses.replace(ctx.cfg, transcribe=TranscribeConfig(mode="always"))  # full transcription
    assert discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None) == 1
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry).run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    assert (lesson.state, lesson.status, lesson.last_error) == (State.AWAITING_REPLY, "active", None)
    assert lesson.youtube_video_id and lesson.data["offered"]["titles"] == ["כותרת א", "כותרת ב", "כותרת ג"]
    assert lesson.data["intro_duration"] == 3.0 and lesson.data["trim"]["flags"] == []
    work = ctx.cfg.work_dir / lesson.code
    assert (work / "edl.json").is_file() and (work / "final.mp4").is_file() and (work / "metadata.json").is_file()
    assert len(lesson.data["sent_message_ids"]) == 1 and ctx.mailbox.has(lesson.data["sent_message_ids"][0])
    assert not (work / "audio.wav").exists()  # the temporary WAV is cleaned up


def test_the_render_keeps_the_recordings_frame_rate_and_does_not_warn_about_it(rig, monkeypatch):
    import dataclasses
    from shiur.config import TranscribeConfig
    ctx = rig
    ctx.cfg = dataclasses.replace(ctx.cfg, transcribe=TranscribeConfig(mode="always"))
    ctx.ffprobe = lambda path: probe(fps="60/1")
    seen = []
    real_fake = render_mod.render

    def spy(edl, sources, plans, has_audio, out, cfg_edit, **kw):
        seen.append((cfg_edit.fps, plans["A"].fps_action))
        return real_fake(edl, sources, plans, has_audio, out, cfg_edit, **kw)

    monkeypatch.setattr(render_mod, "render", spy)
    discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry).run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    assert seen == [(60, "none")] and "fps_reduced" not in lesson.data["warnings"]


def test_a_rejected_recording_stops_at_the_filter_and_is_moved_aside(rig):
    ctx = rig
    ctx.llm = ScriptedLLM(lambda p: {"is_lesson": False, "confidence": 0.9, "reason_he": "תפילה"})
    discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry).run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.REJECTED
    assert (ctx.cfg.rejected_dir / lesson.code / "a.MOV").is_file()
    assert not (ctx.cfg.work_dir / lesson.code / "raw" / "a.MOV").exists()


def test_the_message_id_gmail_really_used_is_recorded_so_a_reply_to_it_is_ours(rig):
    from shiur.approval.policy import Envelope, PolicyConfig, pre_checks
    from shiur.approval.handler import view_of
    from shiur.fakes.mailbox import FakeMailbox

    class RenamingMailbox(FakeMailbox):  # Gmail giving our mail its own Message-ID, in thread T-7
        def sent_as(self, message_id):
            return "<CAreal@mail.gmail.com>", "T-7"

    ctx = rig
    ctx.mailbox = RenamingMailbox(ctx.mailbox.outbox)
    discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry).run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    ours, real = lesson.data["sent_message_ids"]
    assert ctx.mailbox.has(ours) and real == "<CAreal@mail.gmail.com>" and lesson.data["thread_id"] == "T-7"
    cfg = PolicyConfig(frozenset({"owner@example.org"}), require_dmarc=False)
    reply = Envelope("<r@mail>", "owner@example.org", f"Re: [{lesson.code}]", "Title 1", real, "T-7")
    assert pre_checks(reply, view_of(lesson), cfg) is None
    other_thread = Envelope("<r@mail>", "owner@example.org", f"Re: [{lesson.code}]", "Title 1", real, "T-8")
    assert pre_checks(other_thread, view_of(lesson), cfg).reasons == ("not_our_thread",)
