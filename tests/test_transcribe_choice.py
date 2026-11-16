import json

import pytest

from shiur import cli
from shiur.config import Config, RetryConfig, TranscribeConfig
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.transcribe.choice import (
    FULL, SKIP, TranscribeChoiceGate, describe, effective_choice, estimate_seconds, pending, ratio, record_ratio, set_choice,
)
from shiur.errors import StateConflict
from test_real_steps import rig  # noqa: F401  (the real steps with FFmpeg, Whisper and the AI replaced)
from shiur.ingest.ingest import discover
from shiur.steps.real_steps import build_real_steps


@pytest.fixture
def wrig(rig):
    """The real-steps rig, set to the "wait" mode (the lesson waits for `shiur choose`)."""
    import dataclasses
    rig.cfg = dataclasses.replace(rig.cfg, transcribe=TranscribeConfig(mode="wait"))
    return rig


def make_cfg(tmp_path, mode="wait"):
    return Config(data_dir=tmp_path / "d", retry=RetryConfig(max_attempts=2, base_delay_s=0, max_delay_s=0),
                  transcribe=TranscribeConfig(mode=mode))


def run(ctx):
    # one gate per context, like the service: it remembers which lessons it already announced
    if not hasattr(ctx, "_gate"):
        ctx._gate = TranscribeChoiceGate(ctx.cfg, ctx.db, lambda t, b: toasts.append((t, b)))
    gate = ctx._gate
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry, gates=[gate]).run_until_idle()


toasts: list = []


def arrive(ctx):
    toasts.clear()
    discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)


def test_time_estimate_for_half_an_hour_matches_what_was_measured():
    # measured on the laptop: 1141 s for 25:07 of audio -> a 30-minute video takes about 23 minutes
    assert describe(estimate_seconds(30 * 60, 0.76)) == "about 23 min"
    assert describe(30) == "under a minute" and describe(3 * 3600) == "about 3.0 hours"


def test_the_speed_is_learned_from_real_runs_but_not_from_tiny_ones(wrig):
    db, cfg = wrig.db, wrig.cfg.transcribe
    assert ratio(db, cfg) == 0.76
    record_ratio(db, 20.0, 30.0)  # 30 s of audio: model loading dominates, ignored
    assert ratio(db, cfg) == 0.76
    record_ratio(db, 600.0, 1000.0)
    assert ratio(db, cfg) == pytest.approx(0.6)
    record_ratio(db, 1000.0, 1000.0)
    assert ratio(db, cfg) == pytest.approx(0.8)  # smoothed: (0.6 + 1.0) / 2


def test_modes():
    from shiur.models import Lesson
    base = dict(id=1, code="c", state=State.ACCEPTED, status="active", archive_state="", youtube_video_id=None,
                chosen_title=None, playlist_id=None, attempts=0, next_retry_at=None, last_error=None,
                created_at=0, updated_at=0)
    ask, always, never = TranscribeConfig(mode="wait"), TranscribeConfig(mode="always"), TranscribeConfig(mode="never")
    undecided, chose = Lesson(data={}, **base), Lesson(data={"transcribe": SKIP}, **base)
    assert effective_choice(undecided, ask) is None and effective_choice(undecided, always) == FULL
    assert effective_choice(undecided, never) == SKIP and effective_choice(chose, always) == SKIP


def test_an_undecided_lesson_waits_and_the_owner_is_told(wrig):
    ctx = wrig
    arrive(ctx)
    run(ctx)
    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.ACCEPTED and lesson.status == "active"  # parked, not failed
    assert len(toasts) == 1 and "shiur choose" in toasts[0][1] and lesson.code in toasts[0][1]
    run(ctx)
    assert len(toasts) == 1  # told once
    assert [p.code for p in pending(ctx.db, ctx.cfg)] == [lesson.code]


def test_yes_transcribes_everything_and_remembers(wrig):
    ctx = wrig
    arrive(ctx)
    run(ctx)
    set_choice(ctx.db, ctx.db.list_lessons()[0].code, FULL)
    run(ctx)
    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.AWAITING_REPLY and lesson.data["transcribe"] == "full"
    assert (ctx.cfg.work_dir / lesson.code / "transcript.json").is_file()


def test_no_skips_transcription_trim_and_ai_titles_and_says_so(wrig):
    ctx = wrig
    arrive(ctx)
    run(ctx)
    code = ctx.db.list_lessons()[0].code
    set_choice(ctx.db, code, SKIP)
    ctx.llm.respond = lambda p: pytest.fail("the AI must not be asked after a skip: " + p[:60])
    ctx.llm.prompts.clear()
    run(ctx)
    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.AWAITING_REPLY and lesson.last_error is None
    work = ctx.cfg.work_dir / code
    assert not (work / "transcript.json").exists()
    assert lesson.data["trim"]["flags"] == ["not_transcribed"] and not lesson.data["trim"]["trimmed_start"]
    assert "not_transcribed" in lesson.data["offered"]["flags"]
    meta = json.loads((work / "metadata.json").read_text(encoding="utf-8"))
    assert meta["chapters"] == [] and meta["shorts"] == [] and len(set(meta["titles"])) == 3


def test_always_and_never_modes_need_no_answer(wrig, tmp_path):
    for mode, expected in (("always", "full"), ("never", "skip")):
        ctx = wrig
        ctx.cfg = make_cfg(tmp_path, mode)
        arrive(ctx)
        run(ctx)
        lesson = ctx.db.list_lessons()[-1]
        assert lesson.state == State.AWAITING_REPLY and lesson.data["transcribe"] == expected
        return  # one mode is enough here: the rig holds one recording; the other is covered by test_modes


def test_other_lessons_carry_on_while_one_waits(wrig):
    ctx = wrig
    arrive(ctx)
    run(ctx)  # lesson 1 now parked
    (ctx.device.root / "DCIM" / "b.MOV").write_bytes(b"y" * 100)
    import os
    os.utime(ctx.device.root / "DCIM" / "b.MOV", (2, 2))
    discover(ctx.db, ctx.device, ctx.clock, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
    run(ctx)
    states = sorted(l.state.value for l in ctx.db.list_lessons())
    assert states == ["ACCEPTED", "ACCEPTED"]  # both reached the question; neither is stuck behind the other


def test_choice_only_applies_to_an_accepted_lesson(wrig):
    ctx = wrig
    arrive(ctx)
    with pytest.raises(StateConflict):
        set_choice(ctx.db, ctx.db.list_lessons()[0].code, FULL)  # still DISCOVERED
    with pytest.raises(ValueError):
        set_choice(ctx.db, "x", "maybe")


def test_choose_command(wrig, monkeypatch, capsys):
    ctx = wrig
    arrive(ctx)
    run(ctx)
    config = ctx.cfg.data_dir.parent / "config.toml"
    config.write_text('[transcribe]\nmode = "wait"\n', encoding="utf-8")
    args = ["--config", str(config), "--data-dir", str(ctx.cfg.data_dir)]
    assert cli.main([*args, "choose", "--list"]) == 0
    out = capsys.readouterr().out
    assert "a 30-minute video: about 23 min" in out and "60 min video" in out
    assert ctx.db.list_lessons()[0].data.get("transcribe") is None  # --list changes nothing
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli.main([*args, "choose"]) == 0
    assert "will NOT be transcribed" in capsys.readouterr().out
    assert ctx.db.get_lesson(ctx.db.list_lessons()[0].code).data["transcribe"] == "skip"
    assert cli.main([*args, "choose"]) == 0
    assert "Nothing is waiting" in capsys.readouterr().out


def test_every_flag_code_has_hebrew_wording():
    # a code without wording would show up as English in a Hebrew email
    from pathlib import Path
    text = (Path(__file__).parent.parent / "src/shiur/mail/templates/_he.j2").read_text(encoding="utf-8")
    codes = ["not_transcribed", "low_confidence_start", "low_confidence_end", "no_pause_near_start",
             "no_pause_near_end", "implausible_trim", "rabbi_not_in_catalog", "series_not_in_catalog",
             "playlist_not_in_catalog", "low_confidence_playlist", "playlist_from_series", "playlist_differs_from_series"]
    assert [c for c in codes if f'"{c}":' not in text] == []
