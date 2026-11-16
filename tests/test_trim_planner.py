import random

import pytest

from shiur.config import TrimConfig
from shiur.edit.trim_planner import plan_trim, snap_end, snap_start
from shiur.errors import RetryableError
from shiur.fakes.llm import ScriptedLLM
from shiur.models import Transcript

CFG = TrimConfig()


def transcript(words, duration):
    """words: list of (start, end). One segment per word keeps the test simple."""
    segs = tuple(
        {"start": s, "end": e, "text": f"w{i}", "words": [{"start": s, "end": e, "word": f"w{i}"}]}
        for i, (s, e) in enumerate(words)
    )
    return Transcript("he", duration, segs)


def speech(start, end, step=0.5):
    """Continuous speech: words of 0.4 s, 0.1 s apart (no pause long enough to cut at)."""
    out, t = [], start
    while t + 0.4 <= end:
        out.append((t, t + 0.4))
        t += step
    return out


def ai(start=None, end=None, sc=0.95, ec=0.95):
    return ScriptedLLM(lambda p: {"start_s": start, "end_s": end, "start_confidence": sc,
                                  "end_confidence": ec, "reason_he": "חתכתי הקדמה"})


def lesson_words():
    # chatter 0-30, pause 30-33, lesson 33-3500 with a pause now and then, pause 3500-3505, chatter to 3600
    return speech(0, 30) + speech(33, 3500) + speech(3505, 3600)


def test_cuts_land_in_the_pauses_and_keep_the_lesson():
    tr = transcript(lesson_words(), 3600.0)
    plan = plan_trim(tr, 3600.0, CFG, ai(start=33.0, end=3500.0))
    assert plan.trimmed_start and plan.trimmed_end and plan.flags == ()
    assert 30.0 <= plan.start <= 33.0 and 3500.0 <= plan.end <= 3505.0
    assert plan.reason_he


def test_the_ai_boundary_in_the_middle_of_a_word_never_cuts_that_word():
    tr = transcript(lesson_words(), 3600.0)
    # the AI says "lesson starts at 33.2": inside the first lesson word (33.0-33.4)
    plan = plan_trim(tr, 3600.0, CFG, ai(start=33.2))
    assert plan.start <= 33.0


def test_property_no_word_inside_the_lesson_is_ever_removed():
    rng = random.Random(7)
    for _ in range(300):
        words, t = [], 0.0
        while t < 1200:
            t += rng.choice([0.1, 0.1, 0.1, 0.8, 2.5])  # sometimes a real pause
            words.append((t, t + rng.uniform(0.2, 0.6)))
            t = words[-1][1]
        dur = t + rng.uniform(0, 5)
        a = rng.uniform(0, 300)
        b = rng.uniform(dur - 300, dur)
        plan = plan_trim(transcript(words, dur), dur, TrimConfig(min_keep_fraction=0.0), ai(a, b))
        for s, e in words:
            if s >= a:
                assert s >= plan.start, (a, plan.start, s)
            if e <= b:
                assert e <= plan.end, (b, plan.end, e)


def test_unsure_side_is_left_uncut_and_flagged():
    tr = transcript(lesson_words(), 3600.0)
    plan = plan_trim(tr, 3600.0, CFG, ai(start=33.0, end=3500.0, sc=0.5, ec=0.95))
    assert not plan.trimmed_start and plan.start == 0.0
    assert plan.trimmed_end and plan.flags == ("low_confidence_start",)


def test_no_pause_near_the_boundary_means_no_cut():
    tr = transcript(speech(0, 3600), 3600.0)  # no pauses anywhere
    plan = plan_trim(tr, 3600.0, CFG, ai(start=40.0, end=3550.0))
    assert not plan.trimmed and plan.start == 0.0 and plan.end == 3600.0
    assert plan.flags == ("no_pause_near_start", "no_pause_near_end")


def test_null_means_the_lesson_already_starts_or_ends_there():
    plan = plan_trim(transcript(lesson_words(), 3600.0), 3600.0, CFG, ai())
    assert not plan.trimmed and plan.flags == () and plan.reason_he == ""


def test_a_plan_that_throws_away_most_of_the_video_is_not_trusted():
    tr = transcript(speech(0, 100) + speech(103, 200) + speech(2000, 3600), 3600.0)
    plan = plan_trim(tr, 3600.0, CFG, ai(start=2000.0))  # would keep only 44%
    assert not plan.trimmed and "start_outside_excerpt" in plan.flags


def test_a_cut_outside_the_part_the_ai_was_shown_is_never_believed():
    """The AI reads only the first and last minutes. A start at 25:00 of a 60-minute lesson would keep
    58% (so the 50% rule alone would let it through): it is a guess, not something it saw."""
    tr = transcript(speech(0, 100) + speech(103, 1499) + speech(1501, 3600), 3600.0)
    plan = plan_trim(tr, 3600.0, CFG, ai(start=1500.0))
    assert not plan.trimmed and plan.start == 0.0 and "start_outside_excerpt" in plan.flags
    plan = plan_trim(tr, 3600.0, CFG, ai(end=1500.0))
    assert not plan.trimmed and plan.end == 3600.0 and "end_outside_excerpt" in plan.flags


@pytest.mark.parametrize("bad", [
    {"start_s": 10, "end_s": 5, "start_confidence": 0.9, "end_confidence": 0.9, "reason_he": ""},
    {"start_s": -1, "end_s": None, "start_confidence": 0.9, "end_confidence": 0.9, "reason_he": ""},
    {"start_s": 99999, "end_s": None, "start_confidence": 0.9, "end_confidence": 0.9, "reason_he": ""},
    {"start_s": "10", "end_s": None, "start_confidence": 0.9, "end_confidence": 0.9, "reason_he": ""},
    {"start_s": None, "end_s": None, "start_confidence": 2, "end_confidence": 0.9, "reason_he": ""},
    {"start_s": None, "end_s": None}, "nope", None,
])
def test_a_bad_ai_answer_is_retryable_not_silently_no_trim(bad):
    with pytest.raises(RetryableError):
        plan_trim(transcript(lesson_words(), 3600.0), 3600.0, CFG, ScriptedLLM(lambda p: bad))


def test_an_ai_failure_is_retryable():
    def boom(p):
        raise ConnectionError("down")

    with pytest.raises(RetryableError):
        plan_trim(transcript(lesson_words(), 3600.0), 3600.0, CFG, ScriptedLLM(boom))


def test_prompt_has_only_the_beginning_and_end_and_escapes_the_text():
    words = lesson_words()
    tr = transcript(words, 3600.0)
    llm = ai()
    plan_trim(tr, 3600.0, CFG, llm)
    prompt = llm.prompts[0]
    assert "[0.0-0.4] w0" in prompt and "[1800.0-1800.4]" not in prompt
    assert "3600 seconds" in prompt


def test_segments_without_word_timestamps_still_work():
    segs = tuple({"start": s, "end": e, "text": "x"} for s, e in speech(0, 30) + speech(33, 3600))
    plan = plan_trim(Transcript("he", 3600.0, segs), 3600.0, CFG, ai(start=33.0))
    assert plan.trimmed_start and plan.start <= 33.0


def test_snap_helpers_respect_the_window():
    gaps = [(10.0, 12.0)]
    assert snap_start(50.0, gaps, CFG) is None  # too far
    assert snap_start(12.5, gaps, CFG) == pytest.approx(11.6)
    assert snap_end(5.0, gaps, CFG) == pytest.approx(10.4)
    assert snap_end(11.0, gaps, CFG) is None  # the pause's cut point is before it
