import hashlib
import os

import pytest

from shiur.capture import ProbeError
from shiur.errors import DeviceGone, RetryableError
from shiur.ingest.folder_device import FolderDevice
from shiur.ingest.ingest import DeviceLocked, copy_verified, discover, step_discovered
from shiur.models import State
from test_capture import probe

NOW = 1_800_000_000.0


def make_phone(tmp_path, files, age=3600):
    root = tmp_path / "phone"
    for name, data in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (NOW - age, NOW - age))
    return FolderDevice(root, "PHONE-1")


def test_each_video_becomes_one_lesson_and_replugging_adds_nothing(ctx, tmp_path):
    dev = make_phone(tmp_path, {"DCIM/a.MOV": b"a" * 10, "DCIM/b.mp4": b"b" * 10, "notes.txt": b"x"})
    assert discover(ctx.db, dev, ctx.clock, sleep=lambda s: None) == 2
    assert discover(ctx.db, dev, ctx.clock, sleep=lambda s: None) == 0
    assert len(ctx.db.list_lessons()) == 2


def test_a_file_still_being_recorded_is_skipped(ctx, tmp_path):
    dev = make_phone(tmp_path, {"new.MOV": b"a" * 10}, age=5)  # modified 5 s ago
    assert discover(ctx.db, dev, ctx.clock, sleep=lambda s: None) == 0


def test_a_file_that_grows_between_listings_is_skipped(ctx, tmp_path):
    dev = make_phone(tmp_path, {"growing.MOV": b"a" * 10})

    def grow(_):
        p = dev.root / "growing.MOV"
        p.write_bytes(b"a" * 20)
        os.utime(p, (NOW - 3600, NOW - 3600))

    assert discover(ctx.db, dev, ctx.clock, sleep=grow) == 0


def test_a_locked_phone_calls_the_notifier_once_and_does_not_raise(ctx):
    class Locked:
        def list_videos(self):
            raise DeviceLocked("phone is locked")

    seen = []
    assert discover(ctx.db, Locked(), ctx.clock, on_locked=seen.append) == 0
    assert seen == ["phone is locked"]
    with pytest.raises(DeviceLocked):
        discover(ctx.db, Locked(), ctx.clock)


def test_copy_has_a_verified_hash(tmp_path):
    data = os.urandom(5000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"
    assert copy_verified(dev, video, dest) == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data and not dest.with_name("a.MOV.part").exists()


def test_an_interrupted_copy_resumes_and_gives_the_same_file(tmp_path):
    data = os.urandom(5000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"
    dest.parent.mkdir()
    (dest.parent / "a.MOV.part").write_bytes(data[:1234])
    calls = []
    real_copy = dev.copy
    dev.copy = lambda v, d, resume_from=0: (calls.append(resume_from), real_copy(v, d, resume_from))[1]
    copy_verified(dev, video, dest, redo_bytes=0)
    assert calls == [1234] and dest.read_bytes() == data


def test_a_resume_continues_from_the_cut_not_from_zero_and_redoes_only_the_tail(tmp_path):
    data = os.urandom(300_000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"
    dest.parent.mkdir()
    (dest.parent / "a.MOV.part").write_bytes(data[:200_000])
    calls = []
    real_copy = dev.copy
    dev.copy = lambda v, d, resume_from=0: (calls.append(resume_from), real_copy(v, d, resume_from))[1]
    copy_verified(dev, video, dest, redo_bytes=50_000)
    assert calls == [150_000] and dest.read_bytes() == data


def test_a_tail_damaged_by_a_power_cut_is_repaired_by_the_resume(tmp_path):
    data = os.urandom(300_000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"
    dest.parent.mkdir()
    # the right length, but the last bytes never reached the disk (zeros), as after a power cut
    (dest.parent / "a.MOV.part").write_bytes(data[:150_000] + bytes(50_000))
    assert copy_verified(dev, video, dest, redo_bytes=100_000) == hashlib.sha256(data).hexdigest()
    assert dest.read_bytes() == data


def test_the_cable_coming_out_mid_read_waits_and_keeps_what_was_copied(tmp_path):
    data = os.urandom(5000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"

    def cut(v, d, resume_from=0):
        d.write_bytes(data[:3000])
        raise OSError("device disconnected")

    real_copy, dev.copy = dev.copy, cut
    with pytest.raises(DeviceGone):
        copy_verified(dev, video, dest, redo_bytes=1000)
    assert dest.with_name("a.MOV.part").stat().st_size == 3000
    dev.copy = real_copy  # plugged in again
    assert copy_verified(dev, video, dest, redo_bytes=1000) == hashlib.sha256(data).hexdigest()


def test_an_unplugged_phone_never_uses_up_the_attempts(ctx, tmp_path):
    from shiur.orchestrator import Orchestrator
    from shiur.steps.real_steps import build_real_steps

    dev = make_phone(tmp_path, {"a.MOV": b"a" * 100})
    discover(ctx.db, dev, ctx.clock, sleep=lambda s: None)
    ctx.device, ctx.ffprobe = dev, lambda path: probe()

    def gone(v, d, resume_from=0):
        raise OSError("device disconnected")

    dev.copy = gone
    orchestrator = Orchestrator(ctx, build_real_steps(), ctx.cfg.retry)
    for _ in range(ctx.cfg.retry.max_attempts + 3):
        ctx.clock.advance(3600)
        orchestrator.run_once()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "active" and lesson.state == State.DISCOVERED and lesson.attempts == 0


def test_a_cut_off_transfer_toasts_once_in_hebrew_and_a_locked_phone_not_at_all():
    from shiur.ingest.watcher import CutOffNotice

    seen, now = [], [0.0]
    notice = CutOffNotice(lambda title, body: seen.append((title, body)), lambda: now[0], quiet_s=600)
    notice(None, DeviceLocked("locked"))
    assert seen == []
    notice(None, DeviceGone("cut"))
    notice(None, DeviceGone("cut again"))  # the retry a few seconds later
    assert len(seen) == 1 and "נקטעה" in seen[0][0] and "%" not in seen[0][1]  # progress unknown here
    seen.clear()
    now[0] = 5000
    notice(None, DeviceGone("cut", done=620, total=1000))
    assert "62%" in seen[0][1]
    notice(None, DeviceGone("cut", done=700, total=1000))  # 10 s later: quiet
    assert len(seen) == 1
    now[0] = 5601
    notice(None, DeviceGone("cut", done=700, total=1000))
    assert len(seen) == 2 and "70%" in seen[1][1]


def test_replugging_after_a_cut_says_copying_continues_once():
    from shiur.ingest.watcher import CutOffNotice

    seen = []
    notice = CutOffNotice(lambda title, body: seen.append(title), lambda: 0.0)
    notice.resumed()  # nothing was cut: no message
    assert seen == []
    notice(None, DeviceGone("cut"))
    notice.resumed()
    notice.resumed()
    assert seen == ["שיעורים: ההעברה נקטעה", "שיעורים: ההעתקה ממשיכה"]


def test_the_watcher_calls_on_connect_when_a_connection_starts(ctx, tmp_path):
    from shiur.ingest.watcher import PlugInWatcher

    dev = make_phone(tmp_path, {"a.MOV": b"a" * 10})
    ctx.device = dev
    calls = []
    watcher = PlugInWatcher(ctx, ask=lambda r, t: False, on_connect=lambda: calls.append(1), sleep=lambda s: None)
    watcher.tick()
    assert calls == [1]


def test_the_progress_of_a_cut_copy_is_measured_from_the_part_file(tmp_path):
    data = os.urandom(10_000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"

    def cut(v, d, resume_from=0):
        d.write_bytes(data[:2500])
        raise OSError("device disconnected")

    dev.copy = cut
    with pytest.raises(DeviceGone) as caught:
        copy_verified(dev, video, dest)
    assert caught.value.percent == 25


def test_the_orchestrator_tells_the_notice_when_a_lesson_waits(ctx, tmp_path):
    from shiur.orchestrator import Orchestrator
    from shiur.steps.real_steps import build_real_steps

    dev = make_phone(tmp_path, {"a.MOV": b"a" * 100})
    discover(ctx.db, dev, ctx.clock, sleep=lambda s: None)
    ctx.device, ctx.ffprobe = dev, lambda path: probe()
    dev.copy = lambda v, d, resume_from=0: (_ for _ in ()).throw(OSError("unplugged"))
    told = []
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry, on_wait=lambda l, e: told.append(type(e))).run_once()
    assert told == [DeviceGone]


def test_the_gate_parks_copying_while_the_phone_is_away():
    from shiur.ingest.watcher import DeviceGate

    class Phone:
        plugged = False

        def connected(self):
            return self.plugged

    phone = Phone()
    gate = DeviceGate(phone)
    assert State.DISCOVERED in gate.blocked_states()
    phone.plugged = True
    assert gate.blocked_states() == frozenset()


def test_unplugging_mid_copy_is_retryable_and_leaves_a_resumable_part(tmp_path):
    data = os.urandom(5000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dest = tmp_path / "raw" / "a.MOV"

    def cut(v, d, resume_from=0):  # writes half, then the cable comes out
        d.write_bytes(data[:2000])

    dev.copy = cut
    with pytest.raises(RetryableError):
        copy_verified(dev, video, dest)
    assert not dest.exists() and dest.with_name("a.MOV.part").stat().st_size == 2000


def test_a_corrupt_copy_is_discarded(tmp_path):
    data = os.urandom(5000)
    dev = make_phone(tmp_path, {"a.MOV": data})
    video = dev.list_videos()[0]
    dev.sha256 = lambda v: "0" * 64
    with pytest.raises(RetryableError):
        copy_verified(dev, video, tmp_path / "raw" / "a.MOV")
    assert not (tmp_path / "raw" / "a.MOV.part").exists()


def test_step_copies_probes_and_stores_the_profile(ctx, tmp_path):
    dev = make_phone(tmp_path, {"a.MOV": b"a" * 100})
    discover(ctx.db, dev, ctx.clock, sleep=lambda s: None)
    ctx.device, ctx.ffprobe = dev, lambda path: probe(width=3840, height=2160, fps="60/1")
    lesson = ctx.db.list_lessons()[0]
    result = step_discovered(ctx, lesson)
    assert result.new_state == State.COPIED
    assert result.artifacts[0].path.read_bytes() == b"a" * 100
    assert len(ctx.db.profiles_for(lesson.id)) == 1
    assert result.data_updates["work_factor"] > 1.0
    step_discovered(ctx, lesson)  # running again is harmless


def test_a_file_with_no_video_stream_is_permanent(ctx, tmp_path):
    dev = make_phone(tmp_path, {"a.MOV": b"a" * 100})
    discover(ctx.db, dev, ctx.clock, sleep=lambda s: None)
    ctx.device, ctx.ffprobe = dev, lambda path: {"streams": [{"codec_type": "audio"}], "format": {}}
    with pytest.raises(ProbeError):
        step_discovered(ctx, ctx.db.list_lessons()[0])
