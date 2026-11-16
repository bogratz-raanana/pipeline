from shiur.config import DiskConfig
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.steps.fake_steps import build_fake_steps
from shiur.storage.disk_guard import HEAVY_STATES, DiskGuard, DiskLevel, classify_free_space

GB = 10**9
CFG = DiskConfig(largest_file_gb=4.0, pause_factor=2.5, warn_factor=5.0)  # pause <10 GB, warn <20 GB


def test_levels_at_the_thresholds():
    assert classify_free_space(9 * GB, CFG) == DiskLevel.PAUSE
    assert classify_free_space(10 * GB, CFG) == DiskLevel.WARN
    assert classify_free_space(19 * GB, CFG) == DiskLevel.WARN
    assert classify_free_space(20 * GB, CFG) == DiskLevel.OK


def test_blocked_states_only_when_paused(tmp_path):
    free = {"v": 50 * GB}
    guard = DiskGuard(tmp_path, CFG, free_bytes=lambda p: free["v"])
    assert guard.blocked_states() == frozenset()
    free["v"] = 15 * GB
    assert guard.blocked_states() == frozenset()
    free["v"] = 5 * GB
    assert guard.blocked_states() == HEAVY_STATES


def test_on_change_fires_only_on_changes(tmp_path):
    free = {"v": 50 * GB}
    seen = []
    guard = DiskGuard(tmp_path, CFG, free_bytes=lambda p: free["v"], on_change=lambda lvl, f: seen.append(lvl))
    guard.check()
    guard.check()
    free["v"] = 15 * GB
    guard.check()
    guard.check()
    free["v"] = 5 * GB
    guard.check()
    free["v"] = 50 * GB
    guard.check()
    assert seen == [DiskLevel.WARN, DiskLevel.PAUSE, DiskLevel.OK]


def test_unreadable_disk_does_not_pause(tmp_path):
    def boom(_):
        raise OSError("gone")

    assert DiskGuard(tmp_path, CFG, free_bytes=boom).blocked_states() == frozenset()


def test_status_line(tmp_path):
    guard = DiskGuard(tmp_path, CFG, free_bytes=lambda p: 5 * GB)
    assert "paused" in guard.status_line()


def test_pause_stops_ingest_then_resumes(ctx, tmp_path):
    free = {"v": 5 * GB}
    guard = DiskGuard(tmp_path, CFG, free_bytes=lambda p: free["v"])
    orch = Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry, gates=[guard])
    lesson, _ = ctx.db.register_recording("U", "DCIM/IMG_1.MOV", 100, 1)
    assert lesson.state == State.DISCOVERED

    assert orch.run_once() is False  # paused: ingest does not start
    assert ctx.db.get_lesson(lesson.id).state == State.DISCOVERED

    free["v"] = 50 * GB
    assert orch.run_once() is True  # space returned: resumes by itself
    assert ctx.db.get_lesson(lesson.id).state != State.DISCOVERED


def test_light_steps_still_run_while_paused(ctx, tmp_path):
    guard = DiskGuard(tmp_path, CFG, free_bytes=lambda p: 1 * GB)
    orch = Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry, gates=[guard])
    assert not ({State.COPIED, State.ACCEPTED, State.UPLOADED_PRIVATE} & HEAVY_STATES)
    assert guard.blocked_states() == HEAVY_STATES
