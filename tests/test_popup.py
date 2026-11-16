"""The window itself is a tkinter dialog (its buttons were pressed by hand, see PLAN.md); these
tests cover everything around it: the question, the safe default of No, and the watcher that
decides WHEN to ask and which videos the answer covers."""

import dataclasses
import json
import os
import subprocess
import threading

import pytest

from shiur.config import TranscribeConfig, load_config
from shiur.errors import RetryableError
from shiur.ingest.ingest import DeviceLocked
from shiur.ingest.watcher import PlugInWatcher
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.popup import ask_connection
from shiur.steps.real_steps import build_real_steps
from test_real_steps import rig  # noqa: F401


def runner(stdout="", returncode=0, raises=None):
    seen = {}

    def run(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, returncode, stdout, "boom")

    run.seen = seen
    return run


# ---------------------------------------------------------------- the question and the default

def test_a_yes_is_passed_through_and_the_window_is_told_the_speed():
    r = runner(json.dumps({"transcribe": True}))
    assert ask_connection(0.76, 120, runner=r) is True
    assert json.loads(r.seen["kw"]["input"]) == {"timeout_s": 120, "ratio": 0.76}


@pytest.mark.parametrize("bad", [
    dict(raises=subprocess.TimeoutExpired("x", 1)), dict(raises=FileNotFoundError()), dict(raises=OSError("no display")),
    dict(stdout="", returncode=1), dict(stdout="not json"), dict(stdout="[true]"),
    dict(stdout=json.dumps({"transcribe": "yes"})), dict(stdout=json.dumps({"transcribe": 1})),
    dict(stdout=json.dumps({"transcribe": False})), dict(stdout="{}"),
])
def test_everything_except_an_exact_yes_means_no(bad):
    assert ask_connection(0.76, 120, runner=runner(**bad)) is False


def test_default_mode_is_popup_and_no_answer_is_no():
    assert TranscribeConfig().mode == "popup"
    from shiur.models import Lesson
    from shiur.transcribe.choice import SKIP, effective_choice
    undecided = Lesson(1, "c", State.ACCEPTED, "active", "", None, None, None, 0, None, None, {}, 0, 0)
    assert effective_choice(undecided, TranscribeConfig()) == SKIP


def test_config_is_checked_and_read(tmp_path):
    bad = tmp_path / "c.toml"
    bad.write_text('[transcribe]\nmode = "sometimes"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(bad)
    good = tmp_path / "g.toml"
    good.write_text('[transcribe]\npopup_timeout_s = 30\nconnect_check_s = 1\ndevice_check_s = 5\n', encoding="utf-8")
    cfg = load_config(good).transcribe
    assert (cfg.mode, cfg.popup_timeout_s, cfg.connect_check_s, cfg.device_check_s) == ("popup", 30.0, 1.0, 5.0)


# ---------------------------------------------------------------- the watcher


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Phone:
    """A phone that can be plugged in and out, with videos that appear while it is connected."""

    def __init__(self, folder):
        self.root, self.plugged = folder, True

    def connected(self):
        return self.plugged

    def list_videos(self):
        from shiur.ingest.folder_device import FolderDevice
        if not self.plugged:
            raise RetryableError("not connected")
        return FolderDevice(self.root, "P").list_videos()

    def copy(self, video, dest, resume_from=0):
        from shiur.ingest.folder_device import FolderDevice
        FolderDevice(self.root, "P").copy(video, dest, resume_from)


def make(ctx, answer=lambda: False, notify=None):
    asked = []

    def ask(ratio, timeout_s):
        asked.append((ratio, timeout_s))
        return answer()

    clock = Clock()
    phone = Phone(ctx.device.root)
    ctx.device = phone
    w = PlugInWatcher(ctx, ask=ask, notify=notify, monotonic=clock, sleep=lambda s: None)
    return w, phone, asked, clock


def add_video(phone, name):
    p = phone.root / "DCIM" / name
    p.write_bytes(b"v" * 10)
    os.utime(p, (3, 3))


def step(w, clock, seconds=31):
    clock.t += seconds
    w.tick()


def choices(ctx):
    return {l.code: l.data.get("transcribe") for l in ctx.db.list_lessons()}


def test_the_question_is_asked_the_moment_the_phone_connects_even_before_any_video_is_found(rig):
    ctx = rig
    shutil_root = ctx.device.root
    (shutil_root / "DCIM" / "a.MOV").unlink()  # a phone with no videos yet
    w, phone, asked, clock = make(ctx)
    w.tick()
    assert len(asked) == 1 and ctx.db.list_lessons() == []
    assert w.connection is not None and w.connection.choice == "skip"


def test_one_answer_covers_every_video_of_the_connection_including_later_ones(rig):
    ctx = rig
    w, phone, asked, clock = make(ctx, answer=lambda: True)
    w.tick()  # connect: yes; a.MOV is found and gets the answer
    add_video(phone, "b.MOV")
    step(w, clock)  # 31 s later: b.MOV appears during the same connection
    add_video(phone, "c.MOV")
    step(w, clock)
    assert len(asked) == 1  # asked once
    assert sorted(choices(ctx).values()) == ["full", "full", "full"]
    assert len({l.data["connection"] for l in ctx.db.list_lessons()}) == 1  # all tagged with the same connection


def test_a_no_covers_the_whole_connection_too(rig):
    ctx = rig
    w, phone, asked, clock = make(ctx, answer=lambda: False)
    w.tick()
    add_video(phone, "b.MOV")
    step(w, clock)
    assert len(asked) == 1 and set(choices(ctx).values()) == {"skip"}


def test_unplugging_and_plugging_in_again_is_a_new_connection_with_a_new_question(rig):
    ctx = rig
    answers = iter([True, False])
    w, phone, asked, clock = make(ctx, answer=lambda: next(answers))
    w.tick()  # connection 1: yes
    phone.plugged = False
    step(w, clock, 4)  # noticed within a few seconds
    assert w.connection is None
    phone.plugged = True
    add_video(phone, "b.MOV")
    step(w, clock, 4)  # connection 2
    assert len(asked) == 2
    by_name = {l.code: l.data for l in ctx.db.list_lessons()}
    assert [d["transcribe"] for d in by_name.values()] == ["full", "skip"]  # each video follows ITS connection
    assert len({d["connection"] for d in by_name.values()}) == 2  # two different connections


def test_a_video_never_takes_the_answer_of_a_later_connection(rig):
    ctx = rig
    w, phone, asked, clock = make(ctx, answer=lambda: True)
    w.tick()
    first = ctx.db.list_lessons()[0]
    assert first.data["transcribe"] == "full"
    phone.plugged = False
    step(w, clock, 4)
    phone.plugged = True
    w.ask = lambda ratio, t: False
    step(w, clock, 4)
    assert ctx.db.get_lesson(first.code).data["transcribe"] == "full"  # unchanged


def test_presence_is_checked_often_but_the_video_list_only_now_and_then(rig):
    ctx = rig
    w, phone, asked, clock = make(ctx, answer=lambda: True)
    w.tick()
    add_video(phone, "b.MOV")
    step(w, clock, 5)  # a presence check, but too soon to list the videos
    assert len(ctx.db.list_lessons()) == 1
    step(w, clock, 30)
    assert len(ctx.db.list_lessons()) == 2


def test_the_window_failing_means_no_not_a_stuck_pipeline(rig):
    ctx = rig
    w, phone, asked, clock = make(ctx, answer=lambda: False)  # ask_connection returns False when anything fails
    w.tick()
    Orchestrator(ctx, build_real_steps(), ctx.cfg.retry).run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.AWAITING_REPLY and lesson.data["transcribe"] == "skip"
    assert lesson.data["trim"]["flags"] == ["not_transcribed"]


def test_other_modes_do_not_ask(rig):
    for mode in ("always", "never", "wait"):
        rig.cfg = dataclasses.replace(rig.cfg, transcribe=TranscribeConfig(mode=mode))
        w, phone, asked, clock = make(rig)
        w.tick()
        assert asked == []


def test_a_locked_phone_is_connected_so_the_question_is_asked_and_one_toast_is_shown(rig):
    ctx = rig

    class Locked:
        def list_videos(self):
            raise DeviceLocked("locked")

    ctx.device = Locked()
    told = []
    asked = []
    clock = Clock()
    w = PlugInWatcher(ctx, ask=lambda r, t: asked.append(1) or True, notify=lambda t, b: told.append(t),
                      monotonic=clock, sleep=lambda s: None)
    for _ in range(3):
        step(w, clock)
    assert len(asked) == 1 and len(told) == 1 and ctx.db.list_lessons() == []


def test_a_phone_that_is_not_there_asks_nothing(rig):
    ctx = rig

    class Gone:
        def list_videos(self):
            raise RetryableError("not connected")

    ctx.device = Gone()
    asked = []
    w = PlugInWatcher(ctx, ask=lambda r, t: asked.append(1) or True, monotonic=Clock(), sleep=lambda s: None)
    w.tick()
    assert asked == [] and w.connection is None


def test_no_device_nothing_happens(rig):
    rig.device = None
    asked = []
    w = PlugInWatcher(rig, ask=lambda r, t: asked.append(1) or True, monotonic=Clock(), sleep=lambda s: None)
    w.tick()
    assert asked == []


def test_a_failing_watcher_does_not_stop_the_service_loop(rig):
    stop = threading.Event()
    calls = []

    def bad():
        calls.append(1)
        if len(calls) == 2:
            stop.set()
        raise RuntimeError("boom")

    Orchestrator(rig, build_real_steps(), rig.cfg.retry).run_forever(stop, poll_seconds=0.01, before_cycle=bad)
    assert len(calls) == 2


def test_in_the_background_the_service_goes_on_while_the_window_is_open(rig):
    import threading

    ctx = rig
    release, asked = threading.Event(), []

    def ask(ratio, timeout_s):
        asked.append(1)
        release.wait(5)
        return True

    clock = Clock()
    phone = Phone(ctx.device.root)
    ctx.device = phone
    add_video(phone, "a.MOV")
    w = PlugInWatcher(ctx, ask=ask, monotonic=clock, sleep=lambda s: None, background_ask=True)
    step(w, clock)  # returns at once although the window is still open
    step(w, clock)
    assert w.connection is None and ctx.db.list_lessons() == [] and asked == [1]
    release.set()
    w._asker.join(5)
    step(w, clock)  # the answer is in: the connection starts and the video is taken
    assert w.connection is not None and w.connection.choice == "full"
    assert len(ctx.db.list_lessons()) == 1


def test_no_window_during_quiet_hours_the_answer_is_no(rig):
    ctx = rig
    clock = Clock()
    phone = Phone(ctx.device.root)
    ctx.device = phone
    add_video(phone, "a.MOV")
    asked = []
    w = PlugInWatcher(ctx, ask=lambda r, t: asked.append(1) or True, monotonic=clock,
                      sleep=lambda s: None, quiet=lambda: True)
    step(w, clock)
    assert asked == [] and w.connection is not None and w.connection.choice == "skip"
