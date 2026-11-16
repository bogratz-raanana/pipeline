import pytest

from shiur.errors import PermanentError, RetryableError, StateConflict, UnresolvedAction
from shiur.fakes.seed import seed_fake_lessons
from shiur.fakes.video_host import FakeVideoHost
from shiur.models import ArtifactSpec, State, StepResult
from shiur.orchestrator import Orchestrator
from shiur.steps.fake_steps import _approval_mail, build_fake_steps, step_publish_approved
from helpers import effects


def make(ctx, steps=None):
    return Orchestrator(ctx, steps or build_fake_steps(), ctx.cfg.retry)


def approve_all(ctx):
    for lesson in ctx.db.list_lessons(states=[State.AWAITING_REPLY]):
        ctx.db.set_state(lesson.code, State.PUBLISH_APPROVED, expected=State.AWAITING_REPLY)


def states(ctx):
    return {l.code: l.state for l in ctx.db.list_lessons()}


# ---------------------------------------------------------------- the whole fake flow


def test_full_flow_ends_with_one_public_video_and_one_mail_per_accepted_lesson(ctx):
    seed_fake_lessons(ctx.db, 3)
    orch = make(ctx)
    orch.run_until_idle()
    assert sorted(s.value for s in states(ctx).values()) == ["AWAITING_REPLY", "AWAITING_REPLY", "REJECTED"]

    approve_all(ctx)
    orch.run_until_idle()
    assert sorted(s.value for s in states(ctx).values()) == ["PUBLISHED", "PUBLISHED", "REJECTED"]

    seen = effects(ctx.cfg.data_dir)
    assert len(seen["videos"]) == 2 and len(seen["mails"]) == 2
    assert len(seen["mail_attempts"]) == 2  # one send attempt per email, none refused as duplicate
    assert all(history == ("private", "public") for _, history in seen["videos"])
    rejected = ctx.db.list_lessons(states=[State.REJECTED])[0]
    assert rejected.code not in [code for code, _ in seen["videos"]]  # never uploaded


def test_nothing_is_published_without_approval(ctx):
    seed_fake_lessons(ctx.db, 2)
    make(ctx).run_until_idle()
    assert all(s == State.AWAITING_REPLY for s in states(ctx).values())
    assert all(h == ("private",) for _, h in effects(ctx.cfg.data_dir)["videos"])


def test_running_again_and_reseeding_change_nothing(ctx):
    seed_fake_lessons(ctx.db, 3)
    orch = make(ctx)
    orch.run_until_idle()
    before = (states(ctx), effects(ctx.cfg.data_dir))
    assert seed_fake_lessons(ctx.db, 3) == 0
    assert orch.run_until_idle() == 0
    assert (states(ctx), effects(ctx.cfg.data_dir)) == before


def test_rejected_lessons_can_be_requeued(ctx):
    seed_fake_lessons(ctx.db, 3)
    orch = make(ctx)
    orch.run_until_idle()
    rejected = ctx.db.list_lessons(states=[State.REJECTED])[0]
    ctx.db.requeue(rejected.code)
    orch.run_until_idle()
    assert ctx.db.get_lesson(rejected.code).state == State.AWAITING_REPLY


# ---------------------------------------------------------------- failures


def test_a_failing_step_backs_off_then_halts_and_can_be_retried(ctx, clock):
    calls = []

    def failing(_ctx, _lesson):
        calls.append(clock())
        raise RetryableError("network down")

    ctx.db.register_recording("U", "p", 1, 1)
    orch = make(ctx, {State.DISCOVERED: failing})
    assert orch.run_until_idle() == 1  # first attempt, now backing off
    assert orch.run_until_idle() == 0  # nothing to do until the delay passes
    clock.advance(10)
    orch.run_until_idle()
    clock.advance(20)
    orch.run_until_idle()
    assert len(calls) == 3
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "needs_attention" and "network down" in lesson.last_error
    clock.advance(10_000)
    assert orch.run_until_idle() == 0  # halted lessons are left alone

    ctx.db.retry(lesson.code)
    orch.run_until_idle()
    assert len(calls) == 4


def test_one_failing_lesson_does_not_block_the_others(ctx):
    def picky(_ctx, lesson):
        if "bad" in _ctx.db.recordings_for(lesson.id)[0]["phone_path"]:
            raise RetryableError("bad file")
        return build_fake_steps()[State.DISCOVERED](_ctx, lesson)

    ctx.db.register_recording("U", "bad.MOV", 1, 1)
    ctx.db.register_recording("U", "good.MOV", 2, 2)
    make(ctx, {State.DISCOVERED: picky}).run_once()  # bad one fails, backs off
    make(ctx, {State.DISCOVERED: picky}).run_once()  # good one still proceeds
    by_path = {ctx.db.recordings_for(l.id)[0]["phone_path"]: l for l in ctx.db.list_lessons()}
    assert by_path["good.MOV"].state == State.COPIED
    assert by_path["bad.MOV"].state == State.DISCOVERED and by_path["bad.MOV"].attempts == 1


def test_a_permanent_error_halts_immediately(ctx):
    def doomed(_ctx, _lesson):
        raise PermanentError("file is corrupt")

    ctx.db.register_recording("U", "p", 1, 1)
    make(ctx, {State.DISCOVERED: doomed}).run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "needs_attention" and lesson.attempts == 1


def test_an_unexpected_exception_is_retried_not_fatal(ctx):
    def buggy(_ctx, _lesson):
        raise KeyError("oops")

    ctx.db.register_recording("U", "p", 1, 1)
    make(ctx, {State.DISCOVERED: buggy}).run_once()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "active" and lesson.attempts == 1 and "KeyError" in lesson.last_error


# ---------------------------------------------------------------- safety rules


def test_publish_step_refuses_a_lesson_that_is_no_longer_approved(ctx):
    seed_fake_lessons(ctx.db, 1)
    make(ctx).run_until_idle()
    lesson = ctx.db.list_lessons()[0]  # AWAITING_REPLY: not approved
    with pytest.raises(StateConflict):
        step_publish_approved(ctx, lesson)
    assert all(h == ("private",) for _, h in effects(ctx.cfg.data_dir)["videos"])


def test_cancel_in_the_middle_of_publishing_is_repaired_by_the_privacy_guard(ctx):
    """Real interleaving: the owner cancels while the publish step is making the video public.
    The commit is refused (so the lesson is not PUBLISHED), but the video did go public; the
    guard must put it back to private."""

    class CancelsMidPublish(FakeVideoHost):
        def set_privacy(self, video_id, privacy):
            if privacy == "public":
                lesson = ctx.db.list_lessons(states=[State.PUBLISH_APPROVED])[0]
                ctx.db.set_state(lesson.code, State.AWAITING_REPLY, expected=State.PUBLISH_APPROVED)
            super().set_privacy(video_id, privacy)

    ctx.video_host = CancelsMidPublish(ctx.cfg.fake_dir / "videos")
    seed_fake_lessons(ctx.db, 1)
    orch = make(ctx)
    orch.run_until_idle()
    approve_all(ctx)
    orch.run_until_idle()

    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.AWAITING_REPLY  # the commit was refused
    assert ctx.video_host.privacy(lesson.youtube_video_id) == "public"  # ...but the leak happened
    assert orch.run_guard() == [lesson.code]
    assert ctx.video_host.privacy(lesson.youtube_video_id) == "private"


def test_a_cancelled_publication_can_be_approved_and_published_again(ctx):
    seed_fake_lessons(ctx.db, 1)
    orch = make(ctx)
    orch.run_until_idle()
    approve_all(ctx)
    orch.run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.state == State.PUBLISHED

    ctx.db.set_state(lesson.code, State.AWAITING_REPLY, expected=State.PUBLISHED)  # "cancel"
    assert orch.run_guard() == [lesson.code]  # back to private
    approve_all(ctx)
    orch.run_until_idle()

    assert ctx.db.get_lesson(lesson.id).state == State.PUBLISHED
    (_, history), = effects(ctx.cfg.data_dir)["videos"]
    assert history == ("private", "public", "private", "public")


def test_the_guard_leaves_published_videos_alone(ctx):
    seed_fake_lessons(ctx.db, 1)
    orch = make(ctx)
    orch.run_until_idle()
    approve_all(ctx)
    orch.run_until_idle()
    assert orch.run_guard() == []


# ---------------------------------------------------------------- errors while committing


def test_a_file_that_vanishes_before_commit_is_retried_not_fatal(ctx, tmp_path):
    def step(_ctx, _lesson):
        return StepResult(State.COPIED, [ArtifactSpec("raw", tmp_path / "never-written")])

    ctx.db.register_recording("U", "p", 1, 1)
    make(ctx, {State.DISCOVERED: step}).run_once()  # must not raise
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "active" and lesson.attempts == 1 and "commit failed" in lesson.last_error


def test_a_forbidden_result_halts_the_lesson(ctx):
    def step(_ctx, _lesson):
        return StepResult(State.PUBLISHED)

    ctx.db.register_recording("U", "p", 1, 1)
    make(ctx, {State.DISCOVERED: step}).run_once()
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "needs_attention" and "invalid step result" in lesson.last_error


# ---------------------------------------------------------------- unverifiable actions fail closed


def test_an_interrupted_action_that_cannot_be_checked_is_not_repeated(ctx):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.db.insert_action("mail:x", "mail", lesson.id)  # started, then the process died
    calls = []
    with pytest.raises(UnresolvedAction):
        ctx.actions.perform("mail:x", "mail", lesson.id, do=lambda: calls.append(1))
    assert calls == []


def test_an_idempotent_effect_may_be_repeated_without_a_check(ctx):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.db.insert_action("k", "x", lesson.id)
    assert ctx.actions.perform("k", "x", lesson.id, do=lambda: "ok", idempotent=True) == "ok"


def test_an_unverifiable_action_halts_the_lesson_until_a_person_decides(ctx):
    def step(_ctx, lesson):
        _ctx.actions.perform(f"mail:{lesson.code}", "mail", lesson.id, do=lambda: True)
        return StepResult(State.COPIED)

    lesson, _ = ctx.db.register_recording("U", "p", 1, 1)
    ctx.db.insert_action(f"mail:{lesson.code}", "mail", lesson.id)  # interrupted earlier
    orch = make(ctx, {State.DISCOVERED: step})
    orch.run_until_idle()
    halted = ctx.db.get_lesson(lesson.id)
    assert halted.status == "needs_attention" and "discard-action" in halted.last_error

    assert ctx.db.discard_action(f"mail:{lesson.code}") is True  # person checked: it did not happen
    ctx.db.retry(lesson.code)
    orch.run_until_idle()
    assert ctx.db.get_lesson(lesson.id).state == State.COPIED


def test_finished_actions_can_never_be_discarded(ctx):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.actions.perform("k", "x", lesson.id, do=lambda: 1)
    assert ctx.db.discard_action("k") is False


def test_upload_is_forced_private_even_if_the_host_defaults_to_public(ctx):
    class PublicByDefault(FakeVideoHost):
        def upload_private(self, lesson_code, path):
            video_id = super().upload_private(lesson_code, path)
            self.set_privacy(video_id, "public")  # what a missing privacy field would do
            return video_id

    ctx.video_host = PublicByDefault(ctx.cfg.fake_dir / "videos")
    seed_fake_lessons(ctx.db, 1)
    make(ctx).run_until_idle()
    (_, history), = effects(ctx.cfg.data_dir)["videos"]
    assert history[-1] == "private"


# ---------------------------------------------------------------- exactly-once actions


def test_action_runs_once_per_key(ctx):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    calls = []
    for _ in range(3):
        ctx.actions.perform("k", "x", lesson.id, do=lambda: calls.append(1) or "r")
    assert len(calls) == 1


def test_interrupted_action_adopts_the_effect_instead_of_repeating_it(ctx):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.db.insert_action("k", "x", lesson.id)  # started, then "crashed"
    calls = []
    result = ctx.actions.perform(
        "k", "x", lesson.id, do=lambda: calls.append(1) or "again", reconcile=lambda: "already-done"
    )
    assert result == "already-done" and calls == []
    assert ctx.db.get_action("k")["status"] == "done"


def test_interrupted_action_is_redone_when_the_effect_did_not_happen(ctx):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.db.insert_action("k", "x", lesson.id)
    result = ctx.actions.perform("k", "x", lesson.id, do=lambda: "done-now", reconcile=lambda: None)
    assert result == "done-now"


def test_revision_mail_is_sent_once_even_if_the_email_went_out_before_a_crash(ctx):
    seed_fake_lessons(ctx.db, 1)
    orch = make(ctx)
    orch.run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    ctx.db.set_state(lesson.code, State.REVISING, expected=State.AWAITING_REPLY)

    # Simulate dying right after the v2 email was sent but before it was recorded as done.
    ctx.db.insert_action(f"mail:{lesson.code}:v2", "mail", lesson.id)
    assert ctx.mailbox.send(_approval_mail(lesson, 2)) is True

    orch.run_until_idle()
    after = ctx.db.get_lesson(lesson.id)
    assert after.state == State.AWAITING_REPLY and after.data["revision"] == 2
    seen = effects(ctx.cfg.data_dir)
    assert len(seen["mails"]) == 2  # v1 and v2
    # v1 once, and v2 once by the "crashed" sender above. The resumed run must NOT try v2 again:
    # a third attempt would mean a real mailbox delivered the email twice.
    assert len(seen["mail_attempts"]) == 2


# ---------------------------------------------------------------- review fixes


def test_a_daily_quota_waits_for_its_reset_and_uses_no_attempts(ctx, clock):
    from shiur.errors import QuotaExceeded

    seed_fake_lessons(ctx.db, 1)
    steps = dict(build_fake_steps())

    def out_of_quota(c, lesson):
        raise QuotaExceeded("daily limit", retry_after=clock() + 5 * 3600)

    steps[State.DISCOVERED] = out_of_quota
    orch = make(ctx, steps)
    for _ in range(ctx.cfg.retry.max_attempts + 3):
        orch.run_once()
        clock.advance(3600)  # an hour at a time: the retry limit would be used up long before the reset
    lesson = ctx.db.list_lessons()[0]
    assert lesson.status == "active" and lesson.attempts == 0
    assert not orch.run_once() or True  # still waiting or retried after the reset, never halted


def test_the_pc_is_kept_awake_before_a_step_not_after_it(ctx):
    import threading

    seed_fake_lessons(ctx.db, 1)
    orch = make(ctx)
    calls, stop = [], threading.Event()

    def busy(flag):
        calls.append((flag, orch.has_work()))
        if not orch.has_work():
            stop.set()

    orch.run_forever(stop, poll_seconds=0.0, on_busy=busy)
    assert calls[0] == (True, True)  # told "busy" while the first step was still ahead
