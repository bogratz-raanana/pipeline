"""The review page: the link in the approval email, the code that ties a page reply to its email, and
the page's own logic (web/review/logic.js, run with Node) producing replies the system reads correctly."""

import dataclasses
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from shiur.approval import text as T
from shiur.approval.policy import reply_token_in
from shiur.models import State
from shiur.review import payload as P
from test_replies import CFG, V1, V2, env, view
from test_real_steps import rig  # noqa: F401  (a fixture)
from test_revising import email, reject, to_review

ROOT = Path(__file__).resolve().parent.parent
LOGIC = ROOT / "web" / "review" / "logic.js"
NODE = shutil.which("node")


def page_reply(body, token, **kw):
    """What the page's mail looks like to the system: not threaded, with the code as its last line."""
    kw.setdefault("in_reply_to", None)
    return env(f"{body}\n\nקוד אישור: {token}", **kw)


# ---------------------------------------------------------------- the link

def test_the_link_roundtrips_and_the_code_is_derived_not_random():
    data = P.build_payload(
        code="BM-2026-0002", version=1, to="bot@x", subject="Re: [BM-2026-0002] לאישור", token="t" * 32,
        preview_url="https://youtu.be/x", titles=["א", "ב", "ג"], playlists={"PL1": "גמרא"}, playlist_id="PL1",
        description="תיאור\n\n00:00 פתיחה", shorts=[], trim_start=None, trim_end="48:10", notes=["הערה"],
    )
    link = P.review_url("https://example.org/review/", data)
    assert link.startswith("https://example.org/review/#z.") and P.decode(link.split("#", 1)[1]) == data
    assert "+" not in link and "/" not in link.split("#", 1)[1] and "=" not in link  # nothing a mail client rewrites

    one, again, two = (P.reply_token("secret", "BM-1", v) for v in (1, 1, 2))
    assert one == again and one != two and re.fullmatch(r"[0-9a-f]{32}", one)
    assert P.reply_token("other secret", "BM-1", 1) != one and P.reply_token("secret", "BM-2", 1) != one


def test_the_installations_secret_is_made_once(ctx):
    first = P.install_secret(ctx.db)
    assert re.fullmatch(r"[0-9a-f]{64}", first) and P.install_secret(ctx.db) == first


def test_only_a_proposal_the_ai_was_not_sure_of_becomes_a_question():
    assert P.trim_questions({"proposed_start": None, "proposed_end": 2890.0}) == [
        {"id": "trim_end", "side": "end", "time": "48:10"}]
    assert P.trim_questions({"start": 0.0}) == []


# ---------------------------------------------------------------- the code that ties a page reply to its email

T1, T2 = P.reply_token("s", "BM-2026-0001", 1), P.reply_token("s", "BM-2026-0001", 2)


def test_a_page_reply_needs_no_thread_but_the_code_of_the_latest_email():
    v = view(reply_tokens=(T1, T2), sent_message_ids=(V1, V2), thread_id="T-real")
    assert pre_checks_of(page_reply("כותרת 2.", T2), v) is None  # a new mail, not a threaded reply, and still accepted
    assert pre_checks_of(page_reply("כותרת 2.", T2.upper()), v) is None
    assert pre_checks_of(page_reply("כותרת 2.", T1), v).reasons == ("reply_to_older_version",)


def test_without_a_valid_code_the_thread_rules_apply_as_before():
    v = view(reply_tokens=(T1,))
    wrong = "0" * 32
    assert pre_checks_of(page_reply("כותרת 2.", wrong), v).reasons == ("not_our_thread",)
    assert pre_checks_of(env("כותרת 2."), v) is None  # a normal threaded reply still works
    quoted = env("כותרת 2.\n> קוד אישור: " + T1, in_reply_to=None)  # the code only inside a quote does not count
    assert pre_checks_of(quoted, v).reasons == ("not_our_thread",)


def test_the_code_never_replaces_the_senders_checks():
    v = view(reply_tokens=(T1,))
    stranger = page_reply("פרסם.", T1, sender="Someone <mallory@evil.example>")
    assert pre_checks_of(stranger, v).reasons == ("unknown_sender",)
    unauthenticated = page_reply("פרסם.", T1, auth=None)
    assert pre_checks_of(unauthenticated, v).reasons == ("failed_authentication",)
    assert pre_checks_of(page_reply("פרסם.", T1), view(reply_tokens=(T1,), state=State.PUBLISHED)).reasons == (
        "not_awaiting_reply",)


def test_an_email_sent_without_a_link_leaves_no_valid_code_behind():
    """Review finding 1: v1 had a link, v2 went out without one. A page reply made for v1 must not
    be applied to v2 (its choices, such as "כותרת 2", would mean other titles)."""
    v = view(reply_tokens=(T1, ""), sent_message_ids=(V1, V2))
    assert pre_checks_of(page_reply("כותרת 2.\nפרסם.", T1), v).reasons == ("reply_to_older_version",)
    assert pre_checks_of(env("כותרת 1.", in_reply_to=V2), v) is None  # an ordinary threaded reply still works


def test_the_codes_are_kept_one_per_version_even_when_a_version_has_no_link():
    from types import SimpleNamespace

    from shiur.steps.real_steps import _token_updates

    def review(token):
        return SimpleNamespace(token=token)

    def lesson(*tokens):
        return SimpleNamespace(data={"reply_tokens": list(tokens)} if tokens else {})

    assert _token_updates(lesson(), None, 1) == {}  # no review page was ever used
    assert _token_updates(lesson(), review("a"), 1) == {"reply_tokens": ["a"]}
    assert _token_updates(lesson("a"), None, 2) == {"reply_tokens": ["a", ""]}
    assert _token_updates(lesson("a", ""), None, 2) == {"reply_tokens": ["a", ""]}  # a send repeated after a crash
    assert _token_updates(lesson("a", "b"), review("b"), 2) == {"reply_tokens": ["a", "b"]}
    assert _token_updates(lesson("a", ""), review("c"), 3) == {"reply_tokens": ["a", "", "c"]}
    assert _token_updates(lesson("a"), review("c"), 3) == {"reply_tokens": ["a", "", "c"]}  # a missing entry is an email with no link


def test_a_threaded_reply_never_takes_the_code_road():
    """Review finding 2: the owner replies to his OWN earlier page mail (its text and code quoted in a way the
    quote reader does not recognise). It is a threaded reply, so the thread rules decide, not the code."""
    v = view(reply_tokens=(T1,), sent_message_ids=(V1,))
    own_earlier = "<own-page-mail@gmail.com>"
    quoted_and_current = page_reply("ok\nפרסם.\nקוד אישור: " + T1, T1, in_reply_to=own_earlier)
    assert pre_checks_of(quoted_and_current, v).reasons == ("not_our_thread",)
    two_codes = page_reply("כותרת 2.", T1)
    assert reply_token_in(two_codes.body) == T1  # one code: fine
    assert reply_token_in(two_codes.body + "\nקוד אישור: " + T2) is None  # two codes: not accepted
    assert pre_checks_of(page_reply("כותרת 2.\nקוד אישור: " + T2, T1), view(reply_tokens=(T1, T2), sent_message_ids=(V1, V2))) \
        .reasons == ("not_our_thread",)  # falls back to the thread rules, which a new mail cannot satisfy


def test_the_code_is_read_only_when_it_is_exactly_32_hex_characters():
    assert reply_token_in("קוד אישור: " + "A" * 32) == "a" * 32
    assert reply_token_in("קוד אישור: abc") is None and reply_token_in("קוד אישור: " + "a" * 33) is None
    assert reply_token_in("הקוד " + "a" * 32) is None  # without its label it is just a word


def pre_checks_of(envelope, v):
    from shiur.approval.policy import pre_checks
    return pre_checks(envelope, v, CFG)


# ---------------------------------------------------------------- the approval email carries the link

def link_in(msg):
    html = msg.get_body(("html",)).get_content()
    found = re.search(r'href="(https://[^"]+#z\.[A-Za-z0-9_-]+)"', html)
    assert found, "no review link in the email"
    return found.group(1)


def test_the_approval_email_links_to_the_page_and_a_page_reply_is_accepted(rig):  # noqa: F811
    from shiur.approval.handler import view_of

    ctx = rig
    ctx.cfg = dataclasses.replace(ctx.cfg, mail=dataclasses.replace(ctx.cfg.mail, review_page_url="https://example.org/r/"))
    _, lesson = to_review(ctx)
    lesson = ctx.db.get_lesson(lesson.id)
    token = lesson.data["reply_tokens"][-1]
    assert token == P.reply_token(P.install_secret(ctx.db), lesson.code, 1)

    msg = email(ctx, lesson.data["sent_message_ids"][0])
    data = P.decode(link_in(msg).split("#", 1)[1])
    assert data["code"] == lesson.code and data["token"] == token and data["version"] == 1
    assert data["titles"] == lesson.data["offered"]["titles"] and data["to"] == ctx.cfg.mail.sender
    assert data["subject"].startswith(f"Re: [{lesson.code}]") and dict(data["playlists"]) == lesson.data["offered"]["playlists"]
    assert "example.org/r/#z." in msg.get_body(("plain",)).get_content()  # the plain text has the link too
    assert "הדף מציג" in msg.get_body(("html",)).get_content()

    reply = page_reply("כותרת 2.\nפלייליסט בסדר.\nפרסם.", token)
    assert pre_checks_of(reply, view_of(lesson)) is None


def test_every_new_version_gets_its_own_code_and_the_old_one_stops_working(rig):  # noqa: F811
    from shiur.approval.handler import view_of

    ctx = rig
    ctx.cfg = dataclasses.replace(ctx.cfg, mail=dataclasses.replace(ctx.cfg.mail, review_page_url="https://example.org/r/"))
    orch, lesson = to_review(ctx)
    first = ctx.db.get_lesson(lesson.id).data["reply_tokens"][-1]
    reject(ctx, lesson, {"title": "משהו אחר"})
    orch.run_until_idle()
    after = ctx.db.get_lesson(lesson.id)
    assert after.state == State.AWAITING_REPLY and after.data["reply_tokens"] == [first, P.reply_token(P.install_secret(ctx.db), lesson.code, 2)]
    assert pre_checks_of(page_reply("כותרת 1.", first), view_of(after)).reasons == ("reply_to_older_version",)
    assert pre_checks_of(page_reply("כותרת 1.", after.data["reply_tokens"][-1]), view_of(after)) is None


def test_without_a_page_url_the_email_is_as_before_and_has_no_codes(rig):  # noqa: F811
    ctx = rig
    _, lesson = to_review(ctx)
    lesson = ctx.db.get_lesson(lesson.id)
    assert "reply_tokens" not in lesson.data
    msg = email(ctx, lesson.data["sent_message_ids"][0])
    assert "#z." not in msg.get_body(("html",)).get_content() and "הדף מציג" not in msg.get_body(("html",)).get_content()
    assert "5. תיאור" in msg.get_body(("plain",)).get_content()


# ---------------------------------------------------------------- the page's own logic, run with Node

def run_logic(link_fragment, choices):
    script = (
        "require(process.argv[1]);const L=globalThis.ReviewLogic;"
        "(async()=>{const p=await L.decodePayload(process.argv[2]);const c=JSON.parse(process.argv[3]);"
        "process.stdout.write(JSON.stringify({p:p,r:L.composeReply(p,c),problems:L.problems(p,c),"
        "href:L.mailtoHref(p,L.composeReply(p,c).text)}));})().catch(e=>{process.stdout.write(JSON.stringify({error:e.message}));});"
    )
    out = subprocess.run([NODE, "-e", script, str(LOGIC), link_fragment, json.dumps(choices)],
                         capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(out.stdout)


def sample(**over):
    base = dict(
        code="BM-2026-0002", version=1, to="bot@example.org", subject="Re: [BM-2026-0002] לאישור: כותרת", token=T1,
        preview_url="https://youtu.be/x", titles=["הרב אוהד תירוש - ספירת העומר | טועמיה", "ב", "ג"],
        playlists={"PL1": "טועמיה | רבנים אורחים", "PL2": "גמרא"}, playlist_id="PL1", description="תיאור",
        shorts=[{"start": "01:00", "end": "01:40", "why": "שלם"}], trim_start=None, trim_end=None, notes=[],
        questions=[{"id": "trim_end", "side": "end", "time": "48:10"}],
    )
    base.update(over)
    return P.build_payload(**base)


node_only = pytest.mark.skipif(NODE is None, reason="Node is not installed")


@node_only
def test_the_page_reads_the_link_and_writes_a_reply_the_system_understands():
    fragment = P.encode(sample())
    choices = {"title": {"kind": "pick", "n": 1}, "playlist": {"kind": "ok"}, "description": {"kind": "ok"},
               "shorts": {"kind": "ok"}, "trim": {"kind": "ok"}, "thumbnail": None, "publish": True}
    out = run_logic(fragment, choices)
    assert out["p"]["code"] == "BM-2026-0002" and out["problems"] == []
    text = out["r"]["text"]
    assert text.splitlines()[:6] == ["כותרת 1.", "פלייליסט בסדר.", "תיאור בסדר.", "קטעי Shorts בסדר.", "חיתוך בסדר.", "פרסם."]
    new = T.strip_quoted(text)
    assert T.contains_publish_instruction(new) and T.negative_item_mentions(new) == set()
    assert reply_token_in(new) == T1 and T.explicit_title_numbers(new) == {1}
    assert out["href"].startswith("mailto:bot@example.org?subject=Re%3A%20%5BBM-2026-0002%5D") and "body=" in out["href"]
    assert pre_checks_of(page_reply(text.split("\n\nקוד")[0], T1), view(reply_tokens=(T1,))) is None


@node_only
def test_rejections_and_other_choices_are_written_so_the_words_alone_show_them():
    fragment = P.encode(sample(thumbnail="provider"))
    choices = {"title": {"kind": "custom", "text": "הרב  אוהד <b>תירוש</b>\n- ספירת העומר"},
               "playlist": {"kind": "other", "name": "גמרא"}, "description": {"kind": "reject", "note": "קצר יותר"},
               "shorts": None, "trim": {"kind": "reject", "note": "הסוף ב-48:10"}, "thumbnail": {"kind": "reject", "note": ""},
               "publish": False}
    out = run_logic(fragment, choices)
    text = out["r"]["text"]
    assert "כותרת משלי: הרב אוהד bתירוש/b - ספירת העומר" in text and "<" not in text and ">" not in text.replace("\n", "")
    assert "פלייליסט אחר: גמרא." in text and "תיאור לא: קצר יותר." in text and "חיתוך לא: הסוף ב-48:10." in text
    assert "תמונה לא." in text and "פרסם" not in text
    new = T.strip_quoted(text)
    assert {"playlist", "description", "trim", "thumbnail"} <= T.negative_item_mentions(new)
    assert not T.contains_publish_instruction(new)


@node_only
def test_the_page_refuses_to_publish_before_the_required_items_are_decided():
    fragment = P.encode(sample(thumbnail="provider"))
    out = run_logic(fragment, {"title": {"kind": "pick", "n": 2}, "playlist": None, "publish": True})
    assert any("פלייליסט" in p for p in out["problems"]) and any("תמונה" in p for p in out["problems"])
    assert not any("כותרת" in p for p in out["problems"])
    earlier = run_logic(P.encode(sample(approved=["playlist", "thumbnail"], thumbnail="provider")),
                        {"title": {"kind": "pick", "n": 2}, "publish": True})
    assert earlier["problems"] == []  # what an earlier version already approved still counts
    nothing = run_logic(fragment, {"publish": False})
    assert nothing["problems"] and "שום סעיף" in nothing["problems"][0]


@node_only
def test_a_title_that_is_too_long_or_empty_is_a_problem_and_a_damaged_link_is_reported():
    fragment = P.encode(sample())
    assert run_logic(fragment, {"title": {"kind": "custom", "text": "א" * 101}})["problems"][0].startswith("הכותרת ארוכה")
    assert run_logic(fragment, {"title": {"kind": "custom", "text": "  "}})["problems"][0].startswith("כתבו את הכותרת")
    assert run_logic("z.not-a-real-payload", {})["error"] == "damaged"
    assert run_logic("", {})["error"] == "empty"
    assert run_logic("q.abc", {})["error"] == "damaged"
    # a link edited by someone else: another recipient, extra recipients, a header-looking address, a short code
    for field, value in (("to", "a@b.org,evil@z.org"), ("to", "a@b.org?cc=evil@z.org"), ("to", "not an address"),
                         ("token", "abc"), ("token", "G" * 32), ("subject", 5)):
        assert run_logic(P.encode({**sample(), field: value}), {})["error"] == "damaged", (field, value)
