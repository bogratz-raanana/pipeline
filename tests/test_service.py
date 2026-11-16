import dataclasses
import datetime as dt
import logging
import threading
import time
from zoneinfo import ZoneInfo

import pytest

from shiur.config import QuietConfig
from shiur.errors import InstanceLocked
from shiur.fakes.seed import seed_fake_lessons
from shiur.locking import InstanceLock
from shiur.logging_setup import setup_logging
from shiur.mail.compose import Addresses
from shiur.models import State
from shiur.notify import build_digest, send_digest, toast
from shiur.power import KeepAwake
from shiur.quiet import OUTWARD_STATES, QuietGate, is_quiet
from shiur.service import run_service

IL = ZoneInfo("Asia/Jerusalem")
Q = QuietConfig()  # Ra'anana, candle lighting 40 min before sunset, havdalah 42 after


def at(y, mo, d, h, mi=0):
    return dt.datetime(y, mo, d, h, mi, tzinfo=IL)


@pytest.mark.parametrize(
    "when,expected",
    [
        (at(2026, 11, 11, 12), False),  # an ordinary Wednesday
        (at(2026, 11, 13, 12), False),  # Friday noon
        (at(2026, 11, 13, 16, 30), True),  # Friday after candle lighting
        (at(2026, 11, 14, 12), True),  # Shabbat day
        (at(2026, 11, 14, 17, 0), True),  # Shabbat, before havdalah
        (at(2026, 11, 14, 17, 45), False),  # after havdalah
        (at(2026, 11, 14, 22), False),  # Motzei Shabbat evening
        (at(2026, 9, 12, 12), True),  # Rosh Hashana, first day (2026)
        (at(2026, 9, 13, 12), True),  # Rosh Hashana, second day
    ],
)
def test_shabbat_and_yom_tov(when, expected):
    assert is_quiet(when, Q) is expected


def test_naive_time_is_taken_as_local_time():
    assert is_quiet(dt.datetime(2026, 11, 14, 12), Q) is True


def test_utc_time_is_converted():
    # 10:30 UTC on Shabbat is 12:30 in Israel
    assert is_quiet(dt.datetime(2026, 11, 14, 10, 30, tzinfo=dt.timezone.utc), Q) is True


def test_fixed_hours_crossing_midnight():
    cfg = dataclasses.replace(Q, fixed_hours="23:00-06:00")
    assert is_quiet(at(2026, 11, 11, 23, 30), cfg)
    assert is_quiet(at(2026, 11, 12, 5, 59), cfg)
    assert not is_quiet(at(2026, 11, 12, 6, 0), cfg)
    assert not is_quiet(at(2026, 11, 11, 12), cfg)


def test_fixed_hours_same_day():
    cfg = dataclasses.replace(Q, fixed_hours="13:00-15:00")
    assert is_quiet(at(2026, 11, 11, 14), cfg)
    assert not is_quiet(at(2026, 11, 11, 15), cfg)


def test_disabled_is_never_quiet():
    assert not is_quiet(at(2026, 11, 14, 12), dataclasses.replace(Q, enabled=False))


def _gate(cfg, when):
    return QuietGate(cfg, lambda: when.timestamp())


def test_gate_blocks_only_outward_steps_by_default():
    assert _gate(Q, at(2026, 11, 14, 12)).blocked_states() == OUTWARD_STATES
    assert _gate(Q, at(2026, 11, 11, 12)).blocked_states() == frozenset()
    assert not (OUTWARD_STATES & {State.DISCOVERED, State.TRIM_PLANNED, State.TRANSCRIBED})


def test_gate_can_pause_everything():
    cfg = dataclasses.replace(Q, pause_processing=True)
    assert _gate(cfg, at(2026, 11, 14, 12)).blocked_states() == frozenset(State)


# ---------------------------------------------------------------- orchestrator integration


def test_quiet_window_holds_upload_but_not_local_work(ctx, clock):
    from shiur.orchestrator import Orchestrator
    from shiur.steps.fake_steps import build_fake_steps

    clock.t = at(2026, 11, 14, 12).timestamp()  # Shabbat
    seed_fake_lessons(ctx.db, 1)
    orch = Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry, gates=[QuietGate(Q, ctx.clock)])
    orch.run_until_idle()
    (lesson,) = ctx.db.list_lessons()
    assert lesson.state == State.EDITED  # processed locally, upload waits
    assert not ctx.mailbox.attempts()

    clock.t = at(2026, 11, 14, 18).timestamp()  # after havdalah
    orch.run_until_idle()
    assert ctx.db.list_lessons()[0].state == State.AWAITING_REPLY


# ---------------------------------------------------------------- digest


ADDR = Addresses(sender="bot@example.com", to="me@example.com")


def test_digest_lists_each_group(ctx):
    seed_fake_lessons(ctx.db, 2)
    from shiur.orchestrator import Orchestrator
    from shiur.steps.fake_steps import build_fake_steps

    Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry).run_until_idle()
    codes = [x.code for x in ctx.db.list_lessons()]
    msg = build_digest(ctx, "daily", ADDR, free_bytes=42_500_000_000)
    body = msg.get_content()
    assert all(code in body for code in codes)
    assert "42.5" in body
    assert "ממתינים לאישור" in body
    assert "יומי" in msg["Subject"]


def test_digest_is_sent_once_per_day(ctx):
    assert send_digest(ctx, "weekly", ADDR) is True
    assert send_digest(ctx, "weekly", ADDR) is False


def test_digest_rejects_unknown_kind(ctx):
    with pytest.raises(ValueError):
        build_digest(ctx, "hourly", ADDR, None)


def test_toast_never_raises(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "platform", "linux")
    assert toast("t", "b") is False


# ---------------------------------------------------------------- power, logging


def test_keep_awake_tracks_state():
    k = KeepAwake()
    k.set(True)
    assert k.active
    k.set(False)
    assert not k.active


def test_logging_rotates(tmp_path):
    path = setup_logging(tmp_path / "logs")
    handler = next(h for h in logging.getLogger().handlers if getattr(h, "_shiur", False))
    assert handler.maxBytes > 0 and handler.backupCount >= 1
    logging.getLogger("shiur").info("hello")
    handler.flush()
    assert "hello" in path.read_text(encoding="utf-8")
    setup_logging(tmp_path / "logs")  # calling again must not stack handlers
    assert sum(getattr(h, "_shiur", False) for h in logging.getLogger().handlers) == 1


# ---------------------------------------------------------------- the service itself


def test_service_runs_work_and_refuses_a_second_instance(cfg):
    cfg = dataclasses.replace(cfg, quiet=dataclasses.replace(cfg.quiet, enabled=False))
    from shiur.context import build_fake_context

    ctx = build_fake_context(cfg)
    seed_fake_lessons(ctx.db, 1)
    ctx.db.close()

    stop = threading.Event()
    result: list[int] = []
    t = threading.Thread(target=lambda: result.append(run_service(cfg, stop, poll_seconds=0.05)))
    t.start()
    try:
        deadline = time.time() + 30
        state = None
        while time.time() < deadline:
            time.sleep(0.2)
            from shiur.db import Database

            db = Database(cfg.db_path)
            state = db.list_lessons()[0].state
            db.close()
            if state == State.AWAITING_REPLY:
                break
        assert state == State.AWAITING_REPLY
        with pytest.raises(InstanceLocked):
            InstanceLock(cfg.data_dir / "shiur.lock").acquire()
    finally:
        stop.set()
        t.join(10)
    assert result == [0]
    assert (cfg.data_dir / "logs" / "shiur.log").exists()
    # the lock is released again once the service has stopped
    lock = InstanceLock(cfg.data_dir / "shiur.lock")
    lock.acquire()
    lock.release()


# ---------------------------------------------------------------- digest schedule


def _schedule(ctx, **kw):
    from shiur.config import DigestConfig
    from shiur.notify import DigestSchedule

    return DigestSchedule(ctx, DigestConfig(**kw), ADDR, "Asia/Jerusalem")


def _set_time(clock, when):
    clock.t = when.timestamp()


def test_the_digest_goes_out_once_a_day_after_its_hour(ctx, clock):
    schedule = _schedule(ctx, hour=8)
    _set_time(clock, at(2026, 11, 17, 7, 30))  # a Tuesday, too early
    schedule()
    assert ctx.mailbox.attempts() == []
    _set_time(clock, at(2026, 11, 17, 8, 5))
    schedule()
    schedule()  # the next cycle: nothing more
    assert len(ctx.mailbox.attempts()) == 1 and "daily" in ctx.mailbox.attempts()[0]
    _set_time(clock, at(2026, 11, 18, 9, 0))
    schedule()
    assert len(ctx.mailbox.attempts()) == 2


def test_a_restart_does_not_send_the_digest_again(ctx, clock):
    _set_time(clock, at(2026, 11, 17, 9, 0))
    _schedule(ctx)()
    _schedule(ctx)()  # a new object, as after a restart: the database remembers
    assert len(ctx.mailbox.attempts()) == 1


def test_the_weekly_digest_replaces_the_daily_on_its_day(ctx, clock):
    _set_time(clock, at(2026, 11, 15, 9, 0))  # a Sunday
    _schedule(ctx, weekly_weekday=6)()
    assert "weekly" in ctx.mailbox.attempts()[0]


def test_no_digest_during_quiet_hours_or_when_switched_off(ctx, clock):
    from shiur.config import DigestConfig
    from shiur.notify import DigestSchedule

    _set_time(clock, at(2026, 11, 17, 9, 0))
    DigestSchedule(ctx, DigestConfig(), ADDR, "Asia/Jerusalem", quiet=lambda: True)()
    DigestSchedule(ctx, DigestConfig(enabled=False), ADDR, "Asia/Jerusalem")()
    assert ctx.mailbox.attempts() == []


def test_a_failing_hook_does_not_stop_the_hooks_after_it():
    from shiur.service import _run_hooks

    ran = []

    def broken():
        raise RuntimeError("device error")

    _run_hooks([broken, lambda: ran.append("replies"), lambda: ran.append("digest")])
    assert ran == ["replies", "digest"]


def test_the_digest_lists_copied_and_verified_lessons_as_safe_to_clear(ctx):
    from shiur.models import ArtifactSpec, StepResult

    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    raw = ctx.cfg.work_dir / lesson.code / "raw.mov"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(b"video")
    ctx.db.commit_step(lesson.id, lesson.state, StepResult(State.COPIED, [ArtifactSpec("raw", raw, sha256="ab" * 32)]))
    body = build_digest(ctx, "daily", ADDR, free_bytes=1).get_content()
    assert lesson.code in body  # listed as safe to clear from the phone
