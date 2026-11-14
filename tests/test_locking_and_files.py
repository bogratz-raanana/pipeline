import os
import subprocess
import sys

import pytest

from shiur.errors import InstanceLocked
from shiur.fsutil import atomic_write_text, fsync_file, sha256_file
from shiur.locking import InstanceLock


def test_a_second_lock_on_the_same_folder_is_refused_until_the_first_is_released(tmp_path):
    first = InstanceLock(tmp_path / "shiur.lock")
    first.acquire()
    with pytest.raises(InstanceLocked):
        InstanceLock(tmp_path / "shiur.lock").acquire()
    first.release()
    again = InstanceLock(tmp_path / "shiur.lock")
    again.acquire()
    again.release()


def test_run_refuses_to_start_while_another_process_holds_the_lock(tmp_path):
    data_dir = tmp_path / "data"
    env = {k: v for k, v in os.environ.items() if k != "SHIUR_CRASH_AT"}
    with InstanceLock(data_dir / "shiur.lock"):
        result = subprocess.run(
            [sys.executable, "-m", "shiur", "--data-dir", str(data_dir), "run", "--fake", "--seed", "1"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert result.returncode == 1
    assert "already running" in result.stdout


def test_atomic_write_replaces_an_existing_file_and_leaves_no_temp_file(tmp_path):
    target = tmp_path / "sub" / "file.txt"
    atomic_write_text(target, "first")
    atomic_write_text(target, "second")
    assert target.read_text(encoding="utf-8") == "second"
    assert [p.name for p in target.parent.iterdir()] == ["file.txt"]


def test_atomic_write_handles_hebrew_text(tmp_path):
    target = tmp_path / "t.txt"
    atomic_write_text(target, "שיעור בגמרא")
    assert target.read_text(encoding="utf-8") == "שיעור בגמרא"


def test_fsync_of_a_missing_file_is_harmless_and_hashing_reports_it(tmp_path):
    missing = tmp_path / "nope"
    fsync_file(missing)  # best effort, must not raise
    with pytest.raises(FileNotFoundError):
        sha256_file(missing)
