"""A runnable stand-in for the whole pipeline with the REAL steps, for the kill-and-resume tests.

    python tests/real_rig.py DATA_DIR

Real: ingest, filter, transcription step, trim planner, EDL, metadata, thumbnail, approval email,
the orchestrator and the database. Replaced: FFmpeg (audio extraction and rendering are written
by small deterministic stand-ins), the Whisper model, the AI, and YouTube and Gmail (the usual
fakes). Three videos sit on a folder that plays the phone: two lessons and one non-lesson.
The run is deterministic, so a run that was killed and resumed must end exactly like one that was not.
"""

from __future__ import annotations

import os
import sys
import wave
from pathlib import Path
from types import SimpleNamespace as NS

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from shiur.approval.interpreter import ReplyInterpreter  # noqa: E402
from shiur.approval.policy import PolicyConfig  # noqa: E402
from shiur.approval.poller import ReplyPoller  # noqa: E402
from shiur.errors import PermanentError  # noqa: E402
from shiur.mail.compose import Addresses  # noqa: E402
from shiur.config import Config, RetryConfig, TranscribeConfig  # noqa: E402
from shiur.context import build_fake_context  # noqa: E402
from shiur.edit import render as render_mod  # noqa: E402
from shiur.edit.render import RenderResult  # noqa: E402
from shiur.fakes.llm import ScriptedLLM  # noqa: E402
from shiur.fsutil import replace_durably  # noqa: E402
from shiur.ingest.folder_device import FolderDevice  # noqa: E402
from shiur.ingest.ingest import discover  # noqa: E402
from shiur.metadata.catalog import parse_catalog  # noqa: E402
from shiur.models import State  # noqa: E402
from shiur.orchestrator import Orchestrator  # noqa: E402
from shiur.steps.real_steps import build_real_steps  # noqa: E402
from shiur.thumbnail.placeholder import PlaceholderThumbnailProvider  # noqa: E402
from shiur.transcribe import audio  # noqa: E402
from shiur.transcribe.faster_whisper_local import FasterWhisperTranscriber  # noqa: E402
from test_capture import probe  # noqa: E402

VIDEOS = {"lesson_a.MOV": 1, "lesson_b.MOV": 1, "nonlesson.MOV": 2}  # name -> seconds of "audio" (2 = a non-lesson)


def fake_extract(video, wav_path, start=None, end=None):
    """Writes a WAV; a non-lesson's is two seconds long, which the stand-in model turns into other words."""
    wav_path = Path(wav_path)
    if wav_path.is_file():
        return wav_path
    if not Path(video).is_file():  # like the real audio.extract
        raise PermanentError(f"video not found: {video}")
    seconds = VIDEOS.get(Path(video).name, 1)
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = wav_path.with_name(wav_path.stem + ".tmp.wav")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(bytes(2 * 16000 * seconds))
    replace_durably(tmp, wav_path)
    return wav_path


class StandInModel:
    def transcribe(self, samples, **kwargs):
        text = "תפילת ערבית ומנחה" if len(samples) == 32000 else "שיעור בגמרא על מסכת ברכות"
        seg = NS(start=0.0, end=4.0, text=text, words=[NS(start=0.0, end=1.0, word=text.split()[0])])
        return iter([seg]), NS(duration=4.0)


def fake_render(edl, sources, plans, has_audio, out, cfg_edit, **kwargs):
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".tmp.mp4")
    tmp.write_bytes(b"rendered:" + str(edl.body_duration).encode())
    replace_durably(tmp, out)
    return RenderResult(out, 3.0, edl.body_duration)


def respond(prompt):
    if "decide whether a video recorded on a phone is a lesson" in prompt:
        is_lesson = "תפילת" not in prompt
        return {"is_lesson": is_lesson, "confidence": 0.95, "reason_he": "שיעור" if is_lesson else "תפילה"}
    if "trim a recorded lesson" in prompt:
        return {"start_s": None, "end_s": None, "start_confidence": 0.9, "end_confidence": 0.9, "reason_he": ""}
    if "prepare the YouTube details" in prompt:
        revised = "rejected an earlier version" in prompt
        return {
            "rabbi_id": "r1", "series_id": "s1", "playlist_id": "PL-G", "playlist_confidence": 0.9,
            "new_series_suggestion": None,
            "titles": ["כותרת ד", "כותרת ה", "כותרת ו"] if revised else ["כותרת א", "כותרת ב", "כותרת ג"],
            "description": "בשיעור נלמד.",
            "chapters": [{"raw_start_s": t, "title": f"נושא {t}"} for t in (100, 700, 1500, 2600)],
            "shorts": [],
        }
    raise AssertionError(prompt[:60])


def build(data_dir: Path):
    cfg = Config(
        data_dir=data_dir,
        retry=RetryConfig(max_attempts=3, base_delay_s=0, max_delay_s=0),
        transcribe=TranscribeConfig(mode="always"),
    )
    ctx = build_fake_context(cfg)
    phone = data_dir / "phone" / "DCIM"
    phone.mkdir(parents=True, exist_ok=True)
    for name in VIDEOS:
        p = phone / name
        if not p.exists():
            p.write_bytes(name.encode() * 50)
            os.utime(p, (1_000_000, 1_000_000))  # long since finished
    ctx.device = FolderDevice(data_dir / "phone", "RIG-PHONE")
    ctx.ffprobe = lambda path: probe()
    ctx.transcriber = FasterWhisperTranscriber(cfg.transcribe, lambda c: StandInModel())
    ctx.llm = ScriptedLLM(respond)
    ctx.catalog = parse_catalog({
        "rabbis": [{"id": "r1", "name": "הרב כהן"}],
        "playlists": [{"id": "PL-G", "name": "גמרא"}, {"id": "PL-H", "name": "הלכה"}],
        "series": [{"id": "s1", "name": "מסכת ברכות", "rabbi_id": "r1", "playlist_id": "PL-G"}],
    })
    ctx.thumbnails = PlaceholderThumbnailProvider()
    audio.extract = fake_extract
    render_mod.render = fake_render
    return ctx


OWNER = "owner@shiur.invalid"  # the default [mail] to
AUTH = "mx.google.com; dkim=pass; dmarc=pass (p=NONE) header.from=shiur.invalid"
REJECT_TITLE = "Title no. Thumbnail no."
REJECT_CUT = "Cut no."
APPROVE = "Title 1. Playlist OK. Thumbnail OK. Publish."


def interpret(prompt):
    """The owner's AI-read replies, scripted by what the reply says (the reply is inside the prompt)."""
    def entry(verdict, quote, **kw):
        return {"verdict": verdict, "quote": quote, **kw}

    out = {"items": {}, "publish": "none", "publish_quote": "", "not_a_lesson": False,
           "not_a_lesson_quote": "", "ambiguities": []}
    if REJECT_TITLE in prompt:
        out["items"] = {"title": entry("reject", "Title no", feedback="קצר יותר"),
                        "thumbnail": entry("reject", "Thumbnail no", feedback="כהה")}
    elif REJECT_CUT in prompt:
        out["items"] = {"trim": entry("reject", "Cut no", feedback="חתכת יותר מדי בהתחלה")}
    else:
        out["items"] = {"title": entry("approve", "Title 1", choice=1), "playlist": entry("approve", "Playlist OK"),
                        "thumbnail": entry("approve", "Thumbnail OK")}
        out.update(publish="yes", publish_quote="Publish")
    return out


def write_reply(ctx, lesson) -> None:
    """The owner's next email for this lesson, once: lesson_a's title is rejected first and lesson_b's
    cut; every later round approves. A run that was killed and resumed finds the file already there."""
    revision = int(lesson.data.get("revision", 1))
    body = APPROVE
    if revision == 1:
        body = {"lesson_a.MOV": REJECT_TITLE, "lesson_b.MOV": REJECT_CUT}.get(which(ctx, lesson), APPROVE)
    name = f"{lesson.code}-v{revision}.txt"
    inbox = ctx.mailbox.inbox
    if (inbox / name).exists() or (inbox / "read" / name).exists():
        return
    latest = lesson.data["sent_message_ids"][-1]
    head = [
        f"From: Rabbi <{OWNER}>", f"Subject: Re: [{lesson.code}] לאישור",
        f"Message-ID: <rig-reply-{lesson.code}-v{revision}@mail>", f"In-Reply-To: {latest}",
        "X-Thread-Id: T1", f"Authentication-Results: {AUTH}",
    ]
    text = "\n".join(head) + "\n\n" + body
    tmp = inbox / (name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(inbox / name)


def which(ctx, lesson) -> str:
    """The phone file of a lesson: lesson ids depend on discovery order, which a crash can change."""
    return Path(ctx.db.recordings_for(lesson.id)[0]["phone_path"]).name


def main(argv: list[str]) -> int:
    ctx = build(Path(argv[1]))
    try:
        discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
        orchestrator = Orchestrator(ctx, build_real_steps(), ctx.cfg.retry)
        poller = ReplyPoller(
            ctx, ReplyInterpreter(ScriptedLLM(interpret)), PolicyConfig(frozenset({OWNER})),
            Addresses(ctx.cfg.mail.sender, ctx.cfg.mail.to, ctx.cfg.mail.message_id_domain),
        )
        orchestrator.run_until_idle()
        for _round in range(20):  # the owner answers every waiting lesson; a reply that is never applied ends it
            waiting = ctx.db.list_lessons(states=[State.AWAITING_REPLY])
            if not waiting:
                break
            for lesson in waiting:
                write_reply(ctx, lesson)
            poller.poll()  # the real reply path: read, interpret, apply, confirm, mark read
            orchestrator.run_until_idle()
        for code in orchestrator.run_guard():
            print(f"privacy guard: {code}")
    finally:
        ctx.db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
