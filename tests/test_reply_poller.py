"""The service reads the owner's reply from the mailbox, applies it, and answers in the same thread."""

from email import policy
from email.parser import BytesParser

from test_reply_flow import GOOD_AUTH, OWNER, entry, raw, ready
from shiur.approval.interpreter import ReplyInterpreter
from shiur.approval.poller import ReplyPoller
from shiur.approval.policy import PolicyConfig
from shiur.errors import RetryableError
from shiur.fakes.llm import ScriptedLLM
from shiur.mail.compose import Addresses
from shiur.models import State

ADDR = Addresses("bot@shiur.invalid", OWNER, "shiur.invalid")


def drop(ctx, lesson, name, body, *, mid, sender=f"Rabbi <{OWNER}>", auth=GOOD_AUTH):
    latest = ctx.db.get_lesson(lesson.id).data["sent_message_ids"][-1]
    (ctx.mailbox.inbox / name).write_text(
        f"From: {sender}\nSubject: Re: [{lesson.code}] לאישור\nMessage-ID: {mid}\n"
        f"In-Reply-To: {latest}\nX-Thread-Id: T1\nAuthentication-Results: {auth}\n\n{body}",
        encoding="utf-8",
    )


def poller(ctx, answer, **kw):
    llm = ScriptedLLM(answer if callable(answer) else (lambda p: answer))
    return ReplyPoller(ctx, ReplyInterpreter(llm), PolicyConfig(frozenset({OWNER})), ADDR, **kw), llm


def sent(ctx, message_id):
    return BytesParser(policy=policy.default).parsebytes(ctx.mailbox._path(message_id).read_bytes())


def approve_all():
    return raw(
        {"title": entry("approve", "Title 1", choice=1), "playlist": entry("approve", "Playlist OK"),
         "thumbnail": entry("approve", "Thumbnail OK")}, publish="yes", publish_quote="Publish",
    )


def test_a_reply_in_the_inbox_is_applied_confirmed_and_marked_read(ctx):
    lesson, orchestrator = ready(ctx)
    drop(ctx, lesson, "a.txt", "Title 1. Playlist OK. Thumbnail OK. Publish.", mid="<r1@mail>")
    p, llm = poller(ctx, approve_all())
    assert p.poll() == 1
    assert ctx.db.get_lesson(lesson.id).state == State.PUBLISH_APPROVED
    assert not list(ctx.mailbox.inbox.glob("*.txt")) and (ctx.mailbox.inbox / "read" / "a.txt").is_file()
    confirm = f"<{lesson.code}.confirm."
    mails = [m for m in ctx.mailbox.attempts() if m.startswith(confirm)]
    assert len(mails) == 1
    assert sent(ctx, mails[0])["In-Reply-To"] == "<r1@mail>"
    orchestrator.run_until_idle()
    assert ctx.db.get_lesson(lesson.id).state == State.PUBLISHED


def test_polling_again_changes_nothing_and_sends_nothing_more(ctx):
    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "Title 1. Playlist OK. Thumbnail OK. Publish.", mid="<r1@mail>")
    p, llm = poller(ctx, approve_all())
    p.poll()
    before = len(ctx.mailbox.attempts())
    assert p.poll() == 0 and len(ctx.mailbox.attempts()) == before and len(llm.prompts) == 1


def test_an_unclear_reply_gets_a_question_not_an_action(ctx):
    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "hmm", mid="<r1@mail>")
    p, _ = poller(ctx, raw(ambiguities=["unclear"]))
    p.poll()
    assert ctx.db.get_lesson(lesson.id).state == State.AWAITING_REPLY
    assert any(m.startswith(f"<{lesson.code}.clarify.") for m in ctx.mailbox.attempts())


def test_a_forged_reply_is_ignored_silently_and_costs_no_ai_call(ctx):
    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "Publish", mid="<f@mail>", sender="evil@example.net")
    p, llm = poller(ctx, approve_all())
    before = len(ctx.mailbox.attempts())
    assert p.poll() == 1
    assert ctx.db.get_lesson(lesson.id).state == State.AWAITING_REPLY
    assert llm.prompts == [] and len(ctx.mailbox.attempts()) == before  # no answer goes to a stranger


def test_when_the_ai_is_down_the_reply_stays_unread_and_is_tried_again(ctx):
    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "Title 1. Playlist OK. Thumbnail OK. Publish.", mid="<r1@mail>")
    calls = []

    def answer(prompt):
        calls.append(1)
        if len(calls) == 1:
            raise RetryableError("AI down")
        return approve_all()

    p, _ = poller(ctx, answer)
    assert p.poll() == 0 and (ctx.mailbox.inbox / "a.txt").is_file()
    assert ctx.db.get_lesson(lesson.id).state == State.AWAITING_REPLY
    assert p.poll() == 1 and ctx.db.get_lesson(lesson.id).state == State.PUBLISH_APPROVED


def test_it_looks_only_every_so_often_and_not_during_quiet_hours(ctx, clock):
    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "Title 1. Playlist OK. Thumbnail OK. Publish.", mid="<r1@mail>")
    quiet = {"on": True}
    p, llm = poller(ctx, approve_all(), every_s=30, quiet=lambda: quiet["on"])
    p()
    assert llm.prompts == []  # quiet: the reply waits in the mailbox
    quiet["on"] = False
    p()
    assert len(llm.prompts) == 1  # looked now
    drop(ctx, lesson, "b.txt", "again", mid="<r2@mail>")
    p()
    assert (ctx.mailbox.inbox / "b.txt").is_file()  # too soon after the last look


def test_the_service_builds_a_poller_only_when_there_is_an_ai(ctx):
    import dataclasses

    from shiur.config import MailConfig
    from shiur.service import _reply_poller

    assert ctx.llm is None and _reply_poller(ctx.cfg, ctx, lambda: False) is None
    ctx.llm = ScriptedLLM(lambda p: {})
    cfg = dataclasses.replace(ctx.cfg, mail=MailConfig(to="Owner@Example.org", reply_poll_s=5.0))
    built = _reply_poller(cfg, ctx, lambda: False)
    assert built is not None and built.every_s == 5.0
    assert built.policy.owner_addresses == frozenset({"owner@example.org"})


def test_the_mail_section_of_the_config_keeps_booleans_and_numbers(tmp_path):
    from shiur.config import load_config

    path = tmp_path / "c.toml"
    path.write_text('[mail]\nrequire_dmarc = false\nreply_poll_s = 12\ntrusted_authserv = "mx.google.com"\n', encoding="utf-8")
    mail = load_config(path, data_dir=tmp_path).mail
    assert mail.require_dmarc is False and mail.reply_poll_s == 12.0 and mail.trusted_authserv == "mx.google.com"


def test_a_confirmation_lost_to_a_crash_is_sent_on_the_next_round(ctx):
    from shiur.approval.handler import process_reply

    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "Title 1. Playlist OK. Thumbnail OK. Publish.", mid="<r1@mail>")
    p, llm = poller(ctx, approve_all())
    process_reply(ctx, ctx.mailbox.fetch_new()[0], p.interpreter, p.policy)  # recorded; the process "died" here
    assert not [m for m in ctx.mailbox.attempts() if ".confirm." in m]
    assert p.poll() == 1
    mails = [m for m in ctx.mailbox.attempts() if ".confirm." in m]
    assert len(mails) == 1 and len(llm.prompts) == 1  # the answer exists now, and the AI was asked once
    assert p.poll() == 0 and len([m for m in ctx.mailbox.attempts() if ".confirm." in m]) == 1


def test_one_bad_email_does_not_block_the_ones_after_it(ctx, monkeypatch):
    from shiur.approval import poller as poller_module
    from shiur.errors import PermanentError

    lesson, _ = ready(ctx)
    drop(ctx, lesson, "a.txt", "first", mid="<r1@mail>")
    drop(ctx, lesson, "b.txt", "Title 1. Playlist OK. Thumbnail OK. Publish.", mid="<r2@mail>")
    real = poller_module.process_reply

    def process(c, env, interpreter, policy):
        if env.message_id == "<r1@mail>":
            raise PermanentError("cannot handle this one")
        return real(c, env, interpreter, policy)

    monkeypatch.setattr(poller_module, "process_reply", process)
    p, _ = poller(ctx, approve_all())
    assert p.poll() == 1  # the second was handled although the first fails
    assert ctx.db.get_lesson(lesson.id).state == State.PUBLISH_APPROVED
    assert (ctx.mailbox.inbox / "a.txt").is_file()  # the bad one stays unread
    assert p.poll() == 0 and p._failed == {"<r1@mail>": 2}  # it keeps failing ...
    p.poll()
    calls = []
    real_process = poller_module.process_reply
    monkeypatch.setattr(poller_module, "process_reply", lambda *a: calls.append(1) or real_process(*a))
    p.poll()
    assert calls == []  # ... and after three failures no more AI calls are spent on it
