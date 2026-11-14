import hashlib

import pytest

from shiur.errors import InvalidTransition, StateConflict
from shiur.models import ArtifactSpec, State, StepResult
from shiur.statemachine import AUTOMATIC_STATES, TRANSITIONS, validate_transition


def register(ctx, i: int = 0):
    return ctx.db.register_recording("UDID", f"DCIM/IMG_{i}.MOV", 100 + i, 1000 + i)


# ---------------------------------------------------------------- discovery


def test_registering_the_same_recording_twice_makes_one_lesson(ctx):
    first, is_new_1 = register(ctx)
    second, is_new_2 = register(ctx)
    assert is_new_1 and not is_new_2
    assert first.id == second.id
    assert len(ctx.db.list_lessons()) == 1
    assert len(ctx.db.recordings_for(first.id)) == 1


def test_same_name_with_different_size_is_a_different_recording(ctx):
    a, _ = ctx.db.register_recording("U", "DCIM/IMG_1.MOV", 100, 5)
    b, is_new = ctx.db.register_recording("U", "DCIM/IMG_1.MOV", 200, 5)
    assert is_new and a.id != b.id


def test_codes_are_sequential_and_prefixed(ctx):
    codes = [register(ctx, i)[0].code for i in range(3)]
    assert [c.rsplit("-", 1)[1] for c in codes] == ["0001", "0002", "0003"]
    assert all(c.startswith("BM-20") for c in codes)


# ---------------------------------------------------------------- transactions


def _meta_keys(ctx):
    return {r["key"] for r in ctx.db.conn.execute("SELECT key FROM meta")}


def test_a_failed_inner_transaction_does_not_leak_into_the_outer_one(ctx):
    with ctx.db.tx():
        ctx.db.conn.execute("INSERT INTO meta(key, value) VALUES('outer', '1')")
        try:
            with ctx.db.tx():
                ctx.db.conn.execute("INSERT INTO meta(key, value) VALUES('inner', '1')")
                raise RuntimeError("boom")
        except RuntimeError:
            pass  # the caller swallows the error and carries on
    keys = _meta_keys(ctx)
    assert "outer" in keys and "inner" not in keys


def test_an_outer_failure_rolls_back_the_inner_work_too(ctx):
    with pytest.raises(RuntimeError):
        with ctx.db.tx():
            with ctx.db.tx():
                ctx.db.conn.execute("INSERT INTO meta(key, value) VALUES('inner', '1')")
            raise RuntimeError("boom")
    assert "inner" not in _meta_keys(ctx)


def test_the_database_is_usable_after_a_rolled_back_transaction(ctx):
    with pytest.raises(RuntimeError):
        with ctx.db.tx():
            raise RuntimeError("boom")
    lesson, _ = register(ctx)
    assert lesson.state == State.DISCOVERED


# ---------------------------------------------------------------- state machine


def test_allowed_and_forbidden_transitions():
    validate_transition(State.DISCOVERED, State.COPIED)
    validate_transition(State.AWAITING_REPLY, State.REVISING)
    with pytest.raises(InvalidTransition):
        validate_transition(State.DISCOVERED, State.PUBLISHED)
    with pytest.raises(InvalidTransition):
        validate_transition(State.UPLOADED_PRIVATE, State.PUBLISH_APPROVED)


def test_nothing_reaches_publish_without_passing_approval():
    """The only way into PUBLISH_APPROVED is from AWAITING_REPLY, i.e. after an email went out."""
    into_approved = {s for s, targets in TRANSITIONS.items() if State.PUBLISH_APPROVED in targets}
    assert into_approved == {State.AWAITING_REPLY}
    into_published = {s for s, targets in TRANSITIONS.items() if State.PUBLISHED in targets}
    assert into_published == {State.PUBLISH_APPROVED}


def test_every_state_is_covered():
    assert set(TRANSITIONS) == set(State)
    assert AUTOMATIC_STATES <= set(State)
    assert State.AWAITING_REPLY not in AUTOMATIC_STATES  # waits for a human


# ---------------------------------------------------------------- commit_step


def test_commit_records_state_artifacts_and_fields_together(ctx, tmp_path):
    lesson, _ = register(ctx)
    f = tmp_path / "raw.bin"
    f.write_bytes(b"hello")
    ctx.db.commit_step(
        lesson.id,
        State.DISCOVERED,
        StepResult(
            State.COPIED,
            [ArtifactSpec("raw", f)],
            updates={"chosen_title": "T"},
            data_updates={"k": 1},
        ),
    )
    after = ctx.db.get_lesson(lesson.id)
    assert after.state == State.COPIED and after.chosen_title == "T" and after.data == {"k": 1}
    rows = ctx.db.conn.execute("SELECT kind, sha256 FROM artifacts").fetchall()
    assert [(r["kind"], r["sha256"]) for r in rows] == [("raw", hashlib.sha256(b"hello").hexdigest())]


def test_commit_refuses_a_lesson_that_moved_on(ctx):
    lesson, _ = register(ctx)
    ctx.db.commit_step(lesson.id, State.DISCOVERED, StepResult(State.COPIED))
    with pytest.raises(StateConflict):
        ctx.db.commit_step(lesson.id, State.DISCOVERED, StepResult(State.COPIED))
    assert ctx.db.get_lesson(lesson.id).state == State.COPIED


def test_commit_with_a_missing_artifact_changes_nothing(ctx, tmp_path):
    lesson, _ = register(ctx)
    with pytest.raises(FileNotFoundError):
        ctx.db.commit_step(
            lesson.id, State.DISCOVERED, StepResult(State.COPIED, [ArtifactSpec("raw", tmp_path / "nope")])
        )
    assert ctx.db.get_lesson(lesson.id).state == State.DISCOVERED
    assert ctx.db.conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0


def test_commit_refuses_columns_outside_the_whitelist(ctx):
    lesson, _ = register(ctx)
    with pytest.raises(ValueError):
        ctx.db.commit_step(
            lesson.id, State.DISCOVERED, StepResult(State.COPIED, updates={"state": "PUBLISHED"})
        )


def test_commit_refuses_an_illegal_transition(ctx):
    lesson, _ = register(ctx)
    with pytest.raises(InvalidTransition):
        ctx.db.commit_step(lesson.id, State.DISCOVERED, StepResult(State.PUBLISHED))


# ---------------------------------------------------------------- failures and backoff


def _fail(ctx, lesson, *, retryable=True):
    return ctx.db.record_failure(
        lesson.id,
        State.DISCOVERED,
        "boom",
        retryable=retryable,
        max_attempts=ctx.cfg.retry.max_attempts,
        delay_for=ctx.cfg.retry.delay_for,
    )


def test_backoff_doubles_then_the_lesson_is_halted(ctx, clock):
    lesson, _ = register(ctx)
    assert _fail(ctx, lesson) == "retry"
    l1 = ctx.db.get_lesson(lesson.id)
    assert l1.attempts == 1 and l1.next_retry_at == clock() + 10
    clock.advance(10)
    assert _fail(ctx, lesson) == "retry"
    assert ctx.db.get_lesson(lesson.id).next_retry_at == clock() + 20
    clock.advance(20)
    assert _fail(ctx, lesson) == "halted"
    l3 = ctx.db.get_lesson(lesson.id)
    assert l3.status == "needs_attention" and l3.next_retry_at is None and l3.last_error == "boom"


def test_a_permanent_error_halts_at_once(ctx):
    lesson, _ = register(ctx)
    assert _fail(ctx, lesson, retryable=False) == "halted"
    assert ctx.db.get_lesson(lesson.id).status == "needs_attention"


def test_lessons_waiting_out_a_retry_are_not_runnable(ctx, clock):
    lesson, _ = register(ctx)
    _fail(ctx, lesson)
    assert ctx.db.runnable(clock(), [State.DISCOVERED]) == []
    clock.advance(10)
    assert [l.id for l in ctx.db.runnable(clock(), [State.DISCOVERED])] == [lesson.id]
    assert ctx.db.next_retry_time(clock()) is None


def test_success_clears_the_failure_record(ctx):
    lesson, _ = register(ctx)
    _fail(ctx, lesson)
    ctx.db.commit_step(lesson.id, State.DISCOVERED, StepResult(State.COPIED))
    after = ctx.db.get_lesson(lesson.id)
    assert after.attempts == 0 and after.last_error is None and after.next_retry_at is None


def test_retry_only_works_on_a_halted_lesson(ctx):
    lesson, _ = register(ctx)
    with pytest.raises(StateConflict):
        ctx.db.retry(lesson.id)
    _fail(ctx, lesson, retryable=False)
    revived = ctx.db.retry(lesson.id)
    assert revived.status == "active" and revived.attempts == 0


# ---------------------------------------------------------------- external transitions


def test_set_state_checks_the_state_machine_and_the_expected_state(ctx):
    lesson, _ = register(ctx)
    with pytest.raises(InvalidTransition):
        ctx.db.set_state(lesson.code, State.PUBLISHED)
    with pytest.raises(StateConflict):
        ctx.db.set_state(lesson.code, State.COPIED, expected=State.ACCEPTED)
    assert ctx.db.set_state(lesson.code, State.COPIED, expected=State.DISCOVERED).state == State.COPIED


def test_requeue_overrides_a_rejection_only(ctx):
    lesson, _ = register(ctx)
    with pytest.raises(StateConflict):
        ctx.db.requeue(lesson.code)
    ctx.db.commit_step(lesson.id, State.DISCOVERED, StepResult(State.COPIED))
    ctx.db.commit_step(lesson.id, State.COPIED, StepResult(State.REJECTED))
    assert ctx.db.requeue(lesson.code).state == State.ACCEPTED


def test_unknown_lesson_is_a_lookup_error(ctx):
    with pytest.raises(LookupError):
        ctx.db.get_lesson("BM-0000-0000")
