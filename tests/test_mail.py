import base64
import re
from pathlib import Path

import pytest

from shiur.approval import text as T
from shiur.approval.apply import ApplyResult
from shiur.approval.handler import process_reply
from shiur.approval.interpreter import ReplyInterpreter
from shiur.approval.policy import Action, PolicyConfig
from shiur.fakes.llm import ScriptedLLM
from shiur.fakes.mailbox import FakeMailbox
from shiur.fakes.seed import seed_fake_lessons
from shiur.mail import compose as C
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.steps.fake_steps import build_fake_steps

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
ADDR = C.Addresses("בוט <bot@shiur.invalid>", "owner@example.org")
SRC = Path(__file__).resolve().parent.parent / "src" / "shiur"
HEBREW = re.compile("[֐-׿]")


def content(**kw):
    base = dict(
        code="BM-2026-0001",
        version=1,
        subject_title="שיעור על פרק ראשון",
        video_name="שיעור על פרק ראשון (טיוטה)",
        preview_url="https://youtube.com/watch?v=abc123",
        playlist_name="שיעורי גמרא",
        other_playlists=["שיעורי הלכה"],
        titles=["כותרת ראשונה", "כותרת שנייה", "כותרת שלישית"],
        description="00:00 פתיחה\n05:30 הסוגיה\n20:10 סיכום",
        shorts=[C.Short(125, 170, "משל יפה")],
        trim_start=14.5,
        trim_end=3300,
        warnings=["hdr_tonemapped", "no_audio"],
    )
    base.update(kw)
    return C.ApprovalContent(**base)


def parts(msg):
    return {p.get_content_type(): p.get_content() for p in msg.walk() if p.get_content_type() in ("text/plain", "text/html")}


# ---------------------------------------------------------------- the rule: no Hebrew in Python


def test_no_hebrew_appears_in_the_mail_code():
    for path in (SRC / "mail").glob("*.py"):
        assert not HEBREW.search(path.read_text(encoding="utf-8")), f"{path.name} contains Hebrew"


# ---------------------------------------------------------------- the approval email


def test_subject_carries_the_lesson_code_and_the_working_title():
    msg = C.compose_approval(content(), ADDR)
    assert msg["Subject"] == "[BM-2026-0001] לאישור: שיעור על פרק ראשון"
    assert msg["Message-ID"] == "<BM-2026-0001.v1@shiur.invalid>"
    assert msg["To"] == "owner@example.org" and "In-Reply-To" not in msg


def test_both_a_text_and_an_html_version_are_sent_right_to_left():
    msg = C.compose_approval(content(), ADDR)
    both = parts(msg)
    assert set(both) == {"text/plain", "text/html"}
    assert 'dir="rtl"' in both["text/html"] and 'lang="he"' in both["text/html"]


@pytest.mark.parametrize("kind", ["text/plain", "text/html"])
def test_the_seven_sections_appear_in_order(kind):
    body = parts(C.compose_approval(content(), ADDR))[kind]
    headings = ["1. הסרטון", "2. פלייליסט", "3. כותרות", "4. תמונה ממוזערת", "5. תיאור", "6. קטעים ל-Shorts", "7. פרסום"]
    positions = [body.index(h) for h in headings]
    assert positions == sorted(positions)


def test_the_reply_marker_comes_first_and_is_one_our_reader_recognises():
    both = parts(C.compose_approval(content(), ADDR))
    assert both["text/plain"].splitlines()[0].strip() in T.REPLY_MARKERS
    assert any(marker in both["text/html"] for marker in T.REPLY_MARKERS)


def test_the_content_is_all_there():
    text = parts(C.compose_approval(content(), ADDR))["text/plain"]
    for expected in ["https://youtube.com/watch?v=abc123", "1. כותרת ראשונה", "2. כותרת שנייה", "3. כותרת שלישית",
                     "שיעורי גמרא", "שיעורי הלכה", "05:30 הסוגיה", "02:05–02:50: משל יפה",
                     "00:14", "55:00", "ממיר" if False else "הוצב" if False else "HDR", "אין בקובץ ערוץ שמע"]:
        assert expected in text, expected


def test_hours_are_shown_in_chapter_style():
    assert C._timestamp(0) == "00:00" and C._timestamp(65) == "01:05" and C._timestamp(3725) == "1:02:05"


def test_the_thumbnail_is_attached_inline(tmp_path):
    image = tmp_path / "thumb.png"
    image.write_bytes(PNG)
    msg = C.compose_approval(content(thumbnail_path=image), ADDR)
    related = [p for p in msg.walk() if p["Content-ID"] == "<thumbnail>"]
    assert len(related) == 1 and related[0].get_content_type() == "image/png"
    assert related[0].get_payload(decode=True) == PNG
    assert "cid:thumbnail" in parts(msg)["text/html"]


def test_without_a_thumbnail_the_email_says_so():
    both = parts(C.compose_approval(content(), ADDR))
    assert "עדיין אין תמונה ממוזערת" in both["text/plain"] and "cid:thumbnail" not in both["text/html"]
    placeholder = parts(C.compose_approval(content(thumbnail_is_placeholder=True), ADDR))["text/plain"]
    assert "תמונה זמנית" in placeholder


def test_a_later_version_explains_what_changed_and_stays_in_the_thread():
    v1 = "<BM-2026-0001.v1@shiur.invalid>"
    msg = C.compose_approval(
        content(version=2, revised=["thumbnail"], feedback={"thumbnail": "בהירה יותר"},
                approved_items=["title", "playlist"], publish_held=True),
        ADDR, in_reply_to=v1, references=[v1],
    )
    text = parts(msg)["text/plain"]
    assert msg["Message-ID"] == "<BM-2026-0001.v2@shiur.invalid>"
    assert msg["In-Reply-To"] == v1 and msg["References"] == v1
    assert msg["Subject"] == C.compose_approval(content(), ADDR)["Subject"]  # same subject keeps one thread
    assert "גרסה 2" in text and "מה השתנה בגרסה זו" in text
    assert "הוכנה גרסה חדשה של התמונה הממוזערת (לפי ההערה: בהירה יותר)" in text
    assert "כבר אושרו: הכותרת, הפלייליסט" in text and "כדי לפרסם כתבו ‘פרסם’ שוב" in text
    assert "מה השתנה" not in parts(C.compose_approval(content(), ADDR))["text/plain"]


def test_html_is_escaped_but_plain_text_is_not():
    nasty = content(video_name="a <script>alert(1)</script> & b", description="x < y & z")
    both = parts(C.compose_approval(nasty, ADDR))
    assert "<script>" not in both["text/html"] and "&lt;script&gt;" in both["text/html"]
    assert "a <script>alert(1)</script> & b" in both["text/plain"]


# ---------------------------------------------------------------- clarification and confirmation


def policy_reason_codes():
    source = (SRC / "approval" / "policy.py").read_text(encoding="utf-8")
    return sorted(set(re.findall(r'_clarify\(\s*"([a-z_]+)"', source)))


def test_every_clarification_reason_the_policy_can_give_has_hebrew_wording():
    codes = policy_reason_codes()
    assert len(codes) >= 10
    msg = C.compose_clarification("BM-2026-0001", "שיעור", codes, ADDR, reply_message_id="<r@mail>")
    both = parts(msg)
    for code in codes:
        assert code not in both["text/plain"] and code not in both["text/html"], f"{code} has no Hebrew text"
    assert HEBREW.search(both["text/plain"])


def test_clarification_lists_the_choices_it_asks_about():
    msg = C.compose_clarification(
        "BM-2026-0001", "שיעור", ["title_number_mismatch", "playlist_unknown"], ADDR,
        reply_message_id="<r@mail>", playlists=["שיעורי גמרא", "שיעורי הלכה"], titles=["כותרת א", "כותרת ב"],
    )
    text = parts(msg)["text/plain"]
    assert "1. כותרת א" in text and "שיעורי הלכה" in text and "הסרטון נשאר פרטי" in text


def test_clarification_and_confirmation_stay_in_the_same_thread_with_stable_ids():
    thread = ["<BM-2026-0001.v1@shiur.invalid>"]
    a = C.compose_clarification("BM-2026-0001", "שיעור", ["ambiguity"], ADDR, reply_message_id="<r1@mail>", thread_message_ids=thread)
    again = C.compose_clarification("BM-2026-0001", "שיעור", ["ambiguity"], ADDR, reply_message_id="<r1@mail>", thread_message_ids=thread)
    other = C.compose_clarification("BM-2026-0001", "שיעור", ["ambiguity"], ADDR, reply_message_id="<r2@mail>", thread_message_ids=thread)
    assert a["Message-ID"] == again["Message-ID"] != other["Message-ID"]
    assert a["In-Reply-To"] == "<r1@mail>" and a["References"] == "<BM-2026-0001.v1@shiur.invalid> <r1@mail>"
    assert a["Subject"] == "[BM-2026-0001] לאישור: שיעור"


def test_confirmation_states_what_was_understood_for_the_planned_reply():
    result = ApplyResult(
        "applied", State.REVISING, ("publish_held_pending_regeneration",),
        (Action("set_title", "title", "כותרת שנייה"), Action("set_playlist", "playlist", "PL-GEMARA"),
         Action("regenerate", "thumbnail", feedback="בהירה יותר"), Action("hold_publish")),
        ("thumbnail",),
    )
    msg = C.compose_confirmation("BM-2026-0001", "שיעור", result, ADDR, reply_message_id="<r@mail>",
                                 playlists={"PL-GEMARA": "שיעורי גמרא"})
    text = parts(msg)["text/plain"]
    for expected in ["נבחרה הכותרת: כותרת שנייה", "נבחר הפלייליסט: שיעורי גמרא",
                     "אכין גרסה חדשה של התמונה הממוזערת (לפי ההערה: בהירה יותר)",
                     "הפרסום בהמתנה: יש פריטים שנדחו וממתינים לגרסה חדשה", "עדיין חסר אישור ל: התמונה הממוזערת",
                     "אשלח מכתב אישור נוסף", "הסרטון נשאר פרטי עד שתכתבו שוב"]:
        assert expected in text, expected
    assert "ציבורי" not in text and "מפורסם" not in text


def test_confirmation_of_a_publish_and_of_a_discarded_video():
    published = ApplyResult("applied", State.PUBLISH_APPROVED, (), (Action("publish"),))
    text = parts(C.compose_confirmation("BM-2026-0001", "ש", published, ADDR, reply_message_id="<r@mail>"))["text/plain"]
    assert "הסרטון מפורסם עכשיו" in text and "הסרטון ציבורי" in text
    parked = ApplyResult("applied", State.REJECTED, ("not_a_lesson",), (Action("not_a_lesson"),))
    text = parts(C.compose_confirmation("BM-2026-0001", "ש", parked, ADDR, reply_message_id="<r@mail>"))["text/plain"]
    assert "הקבצים לא נמחקו" in text and "הסרטון נשאר פרטי" in text


# ---------------------------------------------------------------- our own email must never read as an instruction


def quoted_as_gmail_would(own_text, reply):
    header = "On Mon, 2 Nov 2026 at 10:15, בוט <bot@shiur.invalid> wrote:"
    return reply + "\n\n" + header + "\n" + "\n".join("> " + line for line in own_text.splitlines())


def test_our_own_email_contains_the_word_publish_so_quoting_it_must_be_cut_away():
    own = parts(C.compose_approval(content(), ADDR))["text/plain"]
    assert T.mentions_publishing(own)  # the danger is real...
    for reply in ["תודה", "Looks fine", "כותרת 2"]:
        stripped = T.strip_quoted(quoted_as_gmail_would(own, reply))
        assert stripped == reply
        assert T.contains_publish_instruction(stripped) is False  # ...and handled


def test_replying_below_our_whole_text_with_no_quote_header_is_also_cut_at_the_marker():
    own = parts(C.compose_approval(content(), ADDR))["text/plain"]
    assert T.strip_quoted("תפרסם\n\n" + own) == "תפרסם"


def test_a_reply_written_below_the_quote_is_not_read_so_it_can_never_publish():
    """Bottom-posting is cut away with the quote. The safe outcome: nothing is understood, and the
    owner is asked (by the 'empty_reply' clarification) to answer above the line."""
    own = parts(C.compose_approval(content(), ADDR))["text/plain"]
    quoted = "\n".join("> " + line for line in own.splitlines())
    assert T.strip_quoted(quoted + "\n\nתפרסם") == ""
    assert T.strip_quoted("On Mon, 2 Nov 2026 at 10:15, A <a@b.c> wrote:\n" + quoted + "\n\nתפרסם") == ""


# ---------------------------------------------------------------- the fake mailbox, in both directions


def test_a_dropped_reply_file_is_read_with_its_headers_and_hebrew_body(tmp_path):
    box = FakeMailbox(tmp_path / "fake" / "outbox")
    (box.inbox / "001.txt").write_text(
        "From: הרב <owner@example.org>\nSubject: Re: [BM-2026-0001] לאישור: שיעור\nMessage-ID: <r1@mail>\n"
        "In-Reply-To: <BM-2026-0001.v1@shiur.invalid>\nAuthentication-Results: mx.google.com; dmarc=pass header.from=example.org\n\nכותרת 2. תפרסם\n",
        encoding="utf-8",
    )
    (envelope,) = box.fetch_new()
    assert envelope.message_id == "<r1@mail>" and envelope.in_reply_to == "<BM-2026-0001.v1@shiur.invalid>"
    assert "dmarc=pass" in envelope.auth_results and envelope.body.strip() == "כותרת 2. תפרסם"
    assert "owner@example.org" in envelope.sender
    box.mark_read("<r1@mail>")
    assert box.fetch_new() == []


def test_a_reply_file_flows_through_the_whole_reply_handler(ctx):
    seed_fake_lessons(ctx.db, 1)
    orchestrator = Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry)
    orchestrator.run_until_idle()
    lesson = ctx.db.list_lessons()[0]
    sent = lesson.data["sent_message_ids"][-1]
    ctx.mailbox.inbox.joinpath("001.txt").write_text(
        f"From: Rabbi <owner@example.org>\nSubject: Re: [{lesson.code}] לאישור\nMessage-ID: <r1@mail>\n"
        f"In-Reply-To: {sent}\nAuthentication-Results: mx.google.com; dmarc=pass header.from=example.org\n\nPlaylist OK\n",
        encoding="utf-8",
    )
    llm = ScriptedLLM(lambda p: {"items": {"playlist": {"verdict": "approve", "quote": "Playlist OK"}},
                                 "publish": "none", "publish_quote": "", "not_a_lesson": False,
                                 "not_a_lesson_quote": "", "ambiguities": []})
    cfg = PolicyConfig(frozenset({"owner@example.org"}))
    for envelope in ctx.mailbox.fetch_new():
        assert process_reply(ctx, envelope, ReplyInterpreter(llm), cfg).status == "applied"
        ctx.mailbox.mark_read(envelope.message_id)
    assert ctx.db.get_lesson(lesson.id).playlist_id == "PL-GEMARA"
    assert ctx.mailbox.fetch_new() == []


def test_plain_text_keeps_each_playlist_and_short_on_its_own_line():
    # found in the first full run: trim_blocks swallowed the line break after an {% endif %}
    from shiur.mail.compose import Addresses, ApprovalContent, Short, compose_approval

    c = ApprovalContent(code="BM-1", version=1, subject_title="כותרת", video_name="v", preview_url="u",
                        playlist_name="גמרא", titles=["א", "ב", "ג"], description="תיאור",
                        other_playlists=["הלכה"], shorts=[Short(10, 35, "סיבה"), Short(50, 80)])
    lines = compose_approval(c, Addresses("a@x.invalid", "b@x.invalid")).get_body(
        preferencelist=("plain",)).get_content().splitlines()
    assert "מוצע: גמרא" in lines and "קיימים גם: הלכה" in lines
    assert "- 00:10–00:35: סיבה" in lines and "- 00:50–01:20" in lines
    assert [l[:2] for l in lines if l[:2] in ("5.", "6.", "7.")] == ["5.", "6.", "7."]
