"""Kill the REAL steps at every step and every moment that matters, then resume.

Same idea as test_crash.py, but with the real ingest, filter, transcription step, trim planner,
metadata, thumbnail and approval email (only FFmpeg, Whisper, the AI, YouTube and Gmail are
stand-ins, see real_rig.py). A killed-and-resumed run must end exactly like an undisturbed one.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import effects, snapshot, video_ids_match_lessons
from shiur.faults import CRASH_EXIT_CODE

RIG = Path(__file__).parent / "real_rig.py"
STATES = ["DISCOVERED", "COPIED", "ACCEPTED", "TRANSCRIBED", "TRIM_PLANNED", "EDITED",
          "UPLOADED_PRIVATE", "READY_FOR_REVIEW", "REVISING", "PUBLISH_APPROVED"]
POINTS = ["before_step", "after_effect", "before_commit", "after_commit"]


def run_rig(data_dir, crash=None):
    env = os.environ.copy()
    env.pop("SHIUR_CRASH_AT", None)
    if crash:
        env["SHIUR_CRASH_AT"] = crash
    return subprocess.run([sys.executable, str(RIG), str(data_dir)], env=env, capture_output=True,
                          text=True, encoding="utf-8", timeout=180)


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("undisturbed_real")
    done = run_rig(data_dir)
    assert done.returncode == 0, done.stderr
    return snapshot(data_dir), effects(data_dir)


def test_the_reference_run_is_what_we_expect(reference):
    snap, seen = reference
    assert sorted(row[1] for row in snap["lessons"]) == ["PUBLISHED", "PUBLISHED", "REJECTED"]
    assert all(row[2] == "active" for row in snap["lessons"])  # nothing halted
    # three videos: the second lesson was cut again, so its first video stays behind, private
    assert len(seen["videos"]) == 3 and len(seen["mails"]) == 8  # 4 approval emails and 4 answers to the owner's replies
    assert sorted(h for _, h in seen["videos"]) == [("private",), ("private", "public"), ("private", "public")]
    assert sum(1 for c, h in seen["videos"] if h == ("private",) and c.endswith("-r2")) == 0  # the OLD one is left
    published = [d for d in seen["details"] if d[1]]  # the old private video never got details
    assert len(published) == 2
    for _code, title, playlists, thumbnail, description in published:  # what was put on the video
        assert title and playlists == ("PL-G",) and thumbnail and description
    assert {t for _, t, *_ in published} == {"כותרת ד", "כותרת א"}  # the first lesson's title was redone
    kinds = {a[1] for a in snap["artifacts"]}
    assert {"raw", "transcript", "edl", "edited", "metadata", "thumbnail", "filter_verdict"} <= kinds
    assert any(a[1] == "metadata" and a[2] == 2 for a in snap["artifacts"]), "the revised version was not stored"


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("state", STATES)
def test_killing_the_real_pipeline_loses_nothing_and_duplicates_nothing(tmp_path, reference, state, point):
    data_dir = tmp_path / "data"
    crashed = run_rig(data_dir, crash=f"{state}:{point}")
    assert crashed.returncode == CRASH_EXIT_CODE, (
        f"the crash point {state}:{point} was never reached\n{crashed.stdout}\n{crashed.stderr}")
    resumed = run_rig(data_dir)
    assert resumed.returncode == 0, resumed.stderr

    ref_snapshot, ref_effects = reference
    assert snapshot(data_dir) == ref_snapshot
    assert effects(data_dir) == ref_effects
    assert video_ids_match_lessons(data_dir) == []
    assert not list((data_dir / "work").rglob("*.tmp")), "a half-written file was left behind"
    assert not list((data_dir / "work").rglob("*.part")), "a half-copied video was left behind"


@pytest.mark.parametrize("point", ["before_apply", "after_apply", "after_send"])
def test_killing_the_reply_reader_loses_no_answer_and_applies_nothing_twice(tmp_path, reference, point):
    """Killed while the owner's reply is being read: after the next start the reply is applied once and
    answered once (the answer is rebuilt from the stored outcome if the crash came before it was sent)."""
    data_dir = tmp_path / "data"
    crashed = run_rig(data_dir, crash=f"REPLY:{point}")
    assert crashed.returncode == CRASH_EXIT_CODE, f"never reached REPLY:{point}: {crashed.stderr}"
    assert run_rig(data_dir).returncode == 0
    ref_snapshot, ref_effects = reference
    assert snapshot(data_dir) == ref_snapshot and effects(data_dir) == ref_effects
    assert not list((data_dir / "fake" / "inbox").glob("*.txt")), "a reply was left unread"


def test_two_crashes_in_a_row_still_end_correctly(tmp_path, reference):
    data_dir = tmp_path / "data"
    assert run_rig(data_dir, crash="TRIM_PLANNED:after_effect").returncode == CRASH_EXIT_CODE
    assert run_rig(data_dir, crash="COPIED:after_effect").returncode == CRASH_EXIT_CODE
    assert run_rig(data_dir).returncode == 0
    ref_snapshot, ref_effects = reference
    assert snapshot(data_dir) == ref_snapshot and effects(data_dir) == ref_effects
