"""A PC without network for hours: connection failures are waited out, never counted as attempts."""

import io
import logging
import socket
import urllib.error

import pytest

from shiur.errors import NetworkDown, RetryableError
from shiur.fakes.seed import seed_fake_lessons
from shiur.models import State
from shiur.orchestrator import NETWORK_MAX_WAIT_S, Orchestrator
from shiur.steps.fake_steps import build_fake_steps
from shiur.youtube.http import UrllibTransport


# ---------------------------------------------------------------- the shared transport (YouTube, Gmail, sign-in)

@pytest.mark.parametrize("failure", [
    urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")),  # no DNS: the evidence from the field
    urllib.error.URLError(TimeoutError(10060, "connection attempt failed")),
    TimeoutError("timed out"),
    ConnectionRefusedError(10061, "refused"),
    OSError(10013, "access forbidden by its access permissions"),
])
def test_no_connection_is_network_down(monkeypatch, failure):
    transport = UrllibTransport()

    def fail(req, timeout):
        raise failure

    monkeypatch.setattr(transport._opener, "open", fail)
    with pytest.raises(NetworkDown, match="network problem"):
        transport.request("GET", "https://example.invalid/", {}, None)


def test_an_http_error_answer_is_still_an_answer(monkeypatch):
    transport = UrllibTransport()

    def busy(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 503, "busy", {"Retry-After": "5"}, io.BytesIO(b"{}"))

    monkeypatch.setattr(transport._opener, "open", busy)
    assert transport.request("GET", "https://example.invalid/", {}, None).status == 503  # not NetworkDown


def test_gmail_and_youtube_pass_network_down_on(ctx, clock):
    from shiur.mail.gmail import GmailMailbox
    from shiur.youtube.client import DbUploadSessions, StaticToken, YouTubeClient
    from shiur.youtube.quota import QuotaLedger

    class Offline:
        def request(self, *a, **kw):
            raise NetworkDown("network problem: getaddrinfo failed")

    with pytest.raises(NetworkDown):
        GmailMailbox(StaticToken("t"), "owner@x", transport=Offline()).fetch_new()
    client = YouTubeClient(Offline(), StaticToken("t"), QuotaLedger(ctx.db, clock), DbUploadSessions(ctx.db))
    with pytest.raises(NetworkDown):
        client.privacy("vid")


# ---------------------------------------------------------------- the AI

class APIConnectionError(Exception):  # named like the SDK's, as `_translate` reads the class name
    pass


class APITimeoutError(APIConnectionError):
    pass


class RateLimitError(Exception):
    status_code = 429


@pytest.mark.parametrize("error, kind", [
    (APIConnectionError("Connection error."), NetworkDown),
    (APITimeoutError("Request timed out."), NetworkDown),
    (RateLimitError("slow down"), RetryableError),
])
def test_the_ai_unreachable_is_network_down_but_a_rate_limit_is_not(error, kind):
    from shiur.llm.claude import ClaudeLLM
    from test_claude_llm import SCHEMA, FakeClient

    with pytest.raises(RetryableError) as info:
        ClaudeLLM(client=FakeClient(error=error)).complete_json("x", SCHEMA)
    assert type(info.value) is kind


# ---------------------------------------------------------------- the orchestrator

def offline_steps(states, down):
    steps = dict(build_fake_steps())

    def wrap(real):
        def step(c, lesson):
            if down():
                raise NetworkDown("network problem: <urlopen error [Errno 11001] getaddrinfo failed>")
            return real(c, lesson)
        return step

    for state in states:
        steps[state] = wrap(steps[state])
    return steps


def test_hours_offline_use_no_attempts_and_the_lesson_resumes_by_itself(ctx, clock, caplog):
    seed_fake_lessons(ctx.db, 1)
    offline = [True]
    orch = Orchestrator(ctx, offline_steps([State.DISCOVERED], lambda: offline[0]), ctx.cfg.retry)
    waits = []
    with caplog.at_level(logging.WARNING, logger="shiur"):
        for _ in range(60):  # far more than max_attempts (3 here)
            if orch.run_once():
                lesson = ctx.db.list_lessons()[0]
                waits.append(round(lesson.next_retry_at - clock()))
            clock.advance(NETWORK_MAX_WAIT_S)  # about five hours in all
    lesson = ctx.db.list_lessons()[0]
    assert (lesson.state, lesson.status, lesson.attempts) == (State.DISCOVERED, "active", 0)
    assert "getaddrinfo" in lesson.last_error
    assert waits[:6] == [30, 60, 120, 240, 300, 300]  # growing, capped at five minutes
    assert max(waits) == NETWORK_MAX_WAIT_S
    events = [e["kind"] for e in ctx.db.events(lesson.id, limit=500)]
    assert events.count("waiting") == 1 and "failed" not in events and "halted" not in events
    assert len([r for r in caplog.records if "no network" in r.getMessage()]) == 1  # one line per outage
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]  # no tracebacks

    offline[0] = False  # the network is back
    clock.advance(NETWORK_MAX_WAIT_S)
    orch.run_until_idle()
    assert ctx.db.list_lessons()[0].state != State.DISCOVERED  # carried on by itself


def test_a_second_outage_starts_again_from_the_short_wait(ctx, clock):
    seed_fake_lessons(ctx.db, 1)
    calls = []

    def down():
        calls.append(1)
        return len(calls) in (1, 2, 4)  # down, down, up (one step done), down again

    orch = Orchestrator(ctx, offline_steps([State.DISCOVERED, State.COPIED], down), ctx.cfg.retry)
    lesson_id = ctx.db.list_lessons()[0].id
    seen = []
    for _ in range(4):
        orch.run_once()
        lesson = ctx.db.get_lesson(lesson_id)
        seen.append(round(lesson.next_retry_at - clock()) if lesson.next_retry_at else None)
        clock.advance(NETWORK_MAX_WAIT_S)
    assert seen[0] == 30 and seen[1] == 60 and seen[3] == 30
    assert [e["kind"] for e in ctx.db.events(lesson_id)].count("waiting") == 2
    assert ctx.db.get_lesson(lesson_id).attempts == 0


def test_an_http_level_failure_still_uses_attempts(ctx, clock):
    seed_fake_lessons(ctx.db, 1)
    steps = dict(build_fake_steps())

    def server_error(c, lesson):
        raise RetryableError("YouTube answered 503 backendError")

    steps[State.DISCOVERED] = server_error
    orch = Orchestrator(ctx, steps, ctx.cfg.retry)
    for _ in range(10):
        orch.run_once()
        clock.advance(3600)
    assert ctx.db.list_lessons()[0].status == "needs_attention"  # today's behaviour, unchanged


def test_the_privacy_guard_says_once_that_the_network_is_down(ctx, caplog):
    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.db.conn.execute("UPDATE lessons SET youtube_video_id='v1' WHERE id=?", (lesson.id,))
    ctx.db.conn.commit()

    class OfflineHost:
        def privacy(self, video_id):
            raise NetworkDown("network problem: getaddrinfo failed")

    ctx.video_host = OfflineHost()
    orch = Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry)
    with caplog.at_level(logging.WARNING, logger="shiur"):
        assert orch.run_guard() == [] and orch.run_guard() == [] and orch.run_guard() == []
    lines = [r for r in caplog.records if "privacy guard" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.WARNING and lines[0].exc_info is None


def test_a_video_deleted_on_youtube_is_skipped_by_the_guard_and_reported_once(ctx, caplog):
    from shiur.errors import VideoNotFound

    seed_fake_lessons(ctx.db, 1)
    lesson = ctx.db.list_lessons()[0]
    ctx.db.conn.execute("UPDATE lessons SET youtube_video_id='gone1' WHERE id=?", (lesson.id,))
    ctx.db.conn.commit()

    class EmptyChannel:
        calls = 0

        def privacy(self, video_id):
            self.calls += 1
            raise VideoNotFound(f"video {video_id} not found")

    ctx.video_host = EmptyChannel()
    orch = Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry)
    with caplog.at_level(logging.WARNING, logger="shiur"):
        assert orch.run_guard() == [] and orch.run_guard() == [] and orch.run_guard() == []
    assert ctx.video_host.calls == 3  # still looked at each time (it may come back), without a traceback
    lines = [r for r in caplog.records if "not on the channel" in r.getMessage()]
    assert len(lines) == 1 and lines[0].exc_info is None
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


# ---------------------------------------------------------------- the service's hooks and the reply reader

def test_a_hook_without_network_is_reported_once_per_outage(caplog):
    from shiur.service import _run_hooks

    state = {"down": True}
    ran = []

    def digest():
        if state["down"]:
            raise NetworkDown("network problem: getaddrinfo failed")
        ran.append("digest")

    offline: set = set()
    with caplog.at_level(logging.WARNING, logger="shiur"):
        for _ in range(5):
            _run_hooks([digest, lambda: ran.append("other")], offline)
        state["down"] = False
        _run_hooks([digest], offline)
        state["down"] = True
        _run_hooks([digest], offline)
    warnings = [r for r in caplog.records if "waiting for the network" in r.getMessage()]
    assert len(warnings) == 2  # the first outage and the second, nothing in between
    assert not [r for r in caplog.records if r.exc_info]
    assert ran.count("other") == 5 and ran.count("digest") == 1


def test_the_reply_reader_waits_quietly_while_offline(ctx, caplog):
    from shiur.approval.interpreter import ReplyInterpreter
    from shiur.approval.poller import ReplyPoller
    from shiur.approval.policy import PolicyConfig
    from shiur.mail.compose import Addresses

    state = {"down": True}
    real_fetch = ctx.mailbox.fetch_new

    def fetch_new():
        if state["down"]:
            raise NetworkDown("network problem: getaddrinfo failed")
        return real_fetch()

    ctx.mailbox.fetch_new = fetch_new
    poller = ReplyPoller(ctx, ReplyInterpreter(ctx.llm), PolicyConfig(owner_addresses=frozenset({"o@x"})),
                         Addresses("b@x", "o@x", "x"))
    with caplog.at_level(logging.WARNING, logger="shiur.replies"):
        assert [poller.poll() for _ in range(4)] == [0, 0, 0, 0]
        state["down"] = False
        assert poller.poll() == 0
        state["down"] = True
        poller.poll()
    lines = [r for r in caplog.records if "network" in r.getMessage()]
    assert len(lines) == 2 and not [r for r in caplog.records if r.exc_info]
