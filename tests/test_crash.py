"""Kill the real process at every step and every moment that matters, then resume.

For each (state, point) the pipeline is started in a subprocess that dies instantly
(os._exit, like a power cut) the first time it reaches that point. A second, undisturbed
process then resumes. The final database and the outside world (videos, emails) must be
identical to a run that was never interrupted: nothing lost, duplicated or published early.
"""

import os
import subprocess
import sys

import pytest

from helpers import effects, snapshot, video_ids_match_lessons
from shiur.faults import CRASH_EXIT_CODE

STATES = [
    "DISCOVERED",
    "COPIED",
    "ACCEPTED",
    "TRANSCRIBED",
    "TRIM_PLANNED",
    "EDITED",
    "UPLOADED_PRIVATE",
    "READY_FOR_REVIEW",
    "PUBLISH_APPROVED",
]
POINTS = ["before_step", "after_effect", "before_commit", "after_commit"]


def run_cli(data_dir, crash=None):
    env = os.environ.copy()
    env.pop("SHIUR_CRASH_AT", None)
    if crash:
        env["SHIUR_CRASH_AT"] = crash
    return subprocess.run(
        [sys.executable, "-m", "shiur", "--data-dir", str(data_dir), "run", "--fake", "--seed", "3", "--auto-approve"],
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    data_dir = tmp_path_factory.mktemp("undisturbed")
    done = run_cli(data_dir)
    assert done.returncode == 0, done.stderr
    return snapshot(data_dir), effects(data_dir)


def test_the_reference_run_is_what_we_expect(reference):
    snap, seen = reference
    states = sorted(row[1] for row in snap["lessons"])
    assert states == ["PUBLISHED", "PUBLISHED", "REJECTED"]
    assert len(seen["videos"]) == 2 and len(seen["mails"]) == 2
    assert len(seen["mail_attempts"]) == 2  # each email attempted exactly once
    assert all(history == ("private", "public") for _, history in seen["videos"])


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("state", STATES)
def test_killing_the_process_loses_nothing_and_duplicates_nothing(tmp_path, reference, state, point):
    data_dir = tmp_path / "data"
    crashed = run_cli(data_dir, crash=f"{state}:{point}")
    assert crashed.returncode == CRASH_EXIT_CODE, (
        f"the crash point {state}:{point} was never reached\n{crashed.stdout}\n{crashed.stderr}"
    )
    resumed = run_cli(data_dir)
    assert resumed.returncode == 0, resumed.stderr

    ref_snapshot, ref_effects = reference
    assert snapshot(data_dir) == ref_snapshot
    assert effects(data_dir) == ref_effects
    assert video_ids_match_lessons(data_dir) == []
    assert not list((data_dir / "work").rglob("*.tmp")), "a half-written file was left behind"


def test_two_crashes_in_a_row_still_end_correctly(tmp_path, reference):
    data_dir = tmp_path / "data"
    assert run_cli(data_dir, crash="EDITED:after_effect").returncode == CRASH_EXIT_CODE
    assert run_cli(data_dir, crash="PUBLISH_APPROVED:after_effect").returncode == CRASH_EXIT_CODE
    assert run_cli(data_dir).returncode == 0
    ref_snapshot, ref_effects = reference
    assert snapshot(data_dir) == ref_snapshot
    assert effects(data_dir) == ref_effects
    assert video_ids_match_lessons(data_dir) == []
