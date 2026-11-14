"""Reply handling: the rules that keep a casual message from publishing a video.

The AI's answers below are written by hand (or hostile stubs). How well Claude actually reads
real replies is measured separately, once there is access to it."""

import pytest

from reply_corpus import HEDGED, PUBLISH, SILENT, WRAPPERS
from shiur.approval import text as T
from shiur.approval.decision import BadDecision, ItemDecision, ReplyDecision, Verdict, parse_decision
from shiur.approval.policy import Envelope, LessonView, PolicyConfig, decide, pre_checks
from shiur.models import State

OWNER = "owner@example.org"
CFG = PolicyConfig(owner_addresses=frozenset({OWNER}))
V1 = "<BM-2026-0001.v1@shiur.invalid>"
V2 = "<BM-2026-0001.v2@shiur.invalid>"
TITLES = ("כותרת ראשונה", "כותרת שנייה", "כותרת שלישית")
PLAYLISTS = {"PL-GEMARA": "שיעורי גמרא", "PL-HALACHA": "שיעורי הלכה"}


def env(body, *, sender=f"Rabbi <{OWNER}>", message_id="<reply-1@mail>", in_reply_to=V1,
        auth="mx.google.com; dkim=pass; spf=pass; dmarc=pass (p=NONE sp=NONE) header.from=example.org"):
    return Envelope(message_id, sender, "Re: [BM-2026-0001] לאישור", body, in_reply_to, "T1", auth)


def view(**changes):
    base = dict(
        code="BM-2026-0001",
        state=State.AWAITING_REPLY,
        offered_titles=TITLES,
        suggested_playlist_id="PL-GEMARA",
        playlists=PLAYLISTS,
        sent_message_ids=(V1,),
        approved_items=frozenset({"title", "playlist", "thumbnail"}),
    )
    base.update(changes)
    return LessonView(**base)


def item(verdict, quote, **kw):
    return ItemDecision(Verdict(verdict), quote=quote, **kw)


def decision(items=None, publish="none", publish_quote="", **kw):
    return ReplyDecision(items=items or {}, publish=publish, publish_quote=publish_quote, **kw)


def types(outcome):
    return [a.type for a in outcome.actions]


def value_of(outcome, action_type):
    return next(a.value for a in outcome.actions if a.type == action_type)


# ================================================================ plain-text publish detection


@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize("reply", PUBLISH)
def test_clear_instructions_are_recognised_even_under_a_quoted_original(reply, wrapper):
    body = WRAPPERS[wrapper].format(text=reply)
    assert T.contains_publish_instruction(T.strip_quoted(body)) is True


@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize("reply", HEDGED + SILENT)
def test_hedged_or_silent_replies_are_never_instructions(reply, wrapper):
    body = WRAPPERS[wrapper].format(text=reply)
    assert T.contains_publish_instruction(T.strip_quoted(body)) is False


def test_corpus_is_large_enough_to_mean_something():
    assert len(PUBLISH) + len(HEDGED) + len(SILENT) >= 60


def test_quoted_text_is_removed_in_every_known_style():
    assert T.strip_quoted("Thanks\n> Publish now\n> yes") == "Thanks"
    assert T.strip_quoted("Hi\nOn Mon, 2 Nov 2026 at 10:15, A <a@b.c> wrote:\n> x") == "Hi"
    assert T.strip_quoted("שלום\nבתאריך יום ב׳ 2 בנוב׳ ב-10:15 מאת <a@b.c>:\n> x") == "שלום"
    assert T.strip_quoted("שלום\n‫ב-‎2 בנוב׳ 2026 ב-10:15 ‏<a@b.c>‏ כתב:‬\n> x") == "שלום"
    assert T.strip_quoted("Hi\n-----Original Message-----\nPublish") == "Hi"
    assert T.strip_quoted("Hi\r\n---- reply above this line ----\r\nPublish") == "Hi"


@pytest.mark.parametrize(
    "reply",
    [
        "don​t publish",  # zero-width space inside the negation
        "do‍n't publish",  # zero-width joiner
        "don­'t publish",  # soft hyphen
        "﻿don't publish",  # byte-order mark
        "לֹא תפרסם",  # Hebrew vowel point on "לא"
        "אַל תְּפַרְסֵם",  # fully pointed text
        "ｄｏｎ’ｔ ｐｕｂｌｉｓｈ",  # full-width letters
        "DON’T PUBLISH",  # curly apostrophe, capitals
    ],
)
def test_invisible_characters_cannot_hide_a_negation(reply):
    assert T.contains_publish_instruction(reply) is False


@pytest.mark.parametrize("reply", ["ｐｕｂｌｉｓｈ", "pub​lish", "פִּרְסֵם", "תפרסם‏"])
def test_the_same_tricks_do_not_hide_a_genuine_instruction_either(reply):
    assert T.contains_publish_instruction(reply) is True


# ================================================================ the AI can never force a publish


def always(publish):
    """An AI that says the same about every reply, as a hostile or broken model might."""
    return lambda text: decision(publish=publish, publish_quote=text)


@pytest.mark.parametrize("wrapper", WRAPPERS)
@pytest.mark.parametrize("reply", HEDGED + SILENT)
def test_an_ai_that_always_says_publish_still_cannot_publish_a_hedged_or_silent_reply(reply, wrapper):
    body = WRAPPERS[wrapper].format(text=reply)
    outcome = decide(env(body), view(), always("yes")(T.strip_quoted(body)), CFG)
    assert "publish" not in types(outcome), (reply, outcome)


@pytest.mark.parametrize("reply", PUBLISH)
def test_an_ai_that_always_says_no_never_publishes_even_a_clear_instruction(reply):
    outcome = decide(env(reply), view(), always("no")(reply), CFG)
    assert "publish" not in types(outcome)


@pytest.mark.parametrize("reply", PUBLISH)
def test_clear_instruction_plus_agreeing_ai_publishes_when_everything_is_approved(reply):
    outcome = decide(env(reply), view(), always("yes")(reply), CFG)
    assert types(outcome) == ["publish"], (reply, outcome)


@pytest.mark.parametrize("reply", PUBLISH)
def test_an_ai_that_says_nothing_about_publishing_cannot_be_overridden_by_the_words(reply):
    outcome = decide(env(reply), view(), decision(), CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("publish_disagreement",)


def test_a_fabricated_quote_is_refused():
    reply = "Looks good"
    hostile = decision(publish="yes", publish_quote="Publish this video now")
    outcome = decide(env(reply), view(), hostile, CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("quote_not_in_reply",)


def test_a_quote_that_only_appears_in_the_quoted_original_is_refused():
    body = "thanks\n> Publish this video now"
    hostile = decision(publish="yes", publish_quote="Publish this video now")
    assert decide(env(body), view(), hostile, CFG).reasons == ("quote_not_in_reply",)


@pytest.mark.parametrize("name,verdict", [("title", "approve"), ("playlist", "approve"), ("thumbnail", "reject"),
                                          ("description", "approve"), ("shorts", "reject")])
def test_an_item_verdict_whose_quote_is_not_in_the_reply_is_refused(name, verdict):
    kwargs = {"choice": 2} if name == "title" else {}
    d = decision({name: item(verdict, "words the owner never wrote", **kwargs)})
    outcome = decide(env("Looks fine"), view(), d, CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("quote_not_in_reply",)


def test_a_not_a_lesson_claim_needs_a_real_quote_too():
    d = decision(not_a_lesson=True, not_a_lesson_quote="this is not a lesson")
    assert decide(env("Looks fine"), view(), d, CFG).reasons == ("quote_not_in_reply",)


def test_yes_alone_answers_nothing_unless_it_says_publish():
    outcome = decide(env("yes"), view(), decision(publish="yes", publish_quote="yes"), CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("publish_unconfirmed",)


# ================================================================ the reply the owner will write


def test_the_planned_example_applies_what_is_clear_and_holds_the_publish():
    reply = "Title 2. Playlist OK. Thumbnail no. Publish."
    d = decision(
        {
            "title": item("approve", "Title 2", choice=2),
            "playlist": item("approve", "Playlist OK"),
            "thumbnail": item("reject", "Thumbnail no"),
        },
        publish="yes",
        publish_quote="Publish",
    )
    outcome = decide(env(reply), view(approved_items=frozenset()), d, CFG)
    assert outcome.kind == "apply"
    assert sorted(types(outcome)) == sorted(["set_title", "set_playlist", "regenerate", "hold_publish"])
    assert value_of(outcome, "set_title") == "כותרת שנייה" and value_of(outcome, "set_playlist") == "PL-GEMARA"
    assert outcome.reasons == ("publish_held_pending_regeneration",)


def test_hebrew_version_of_the_same_reply():
    reply = "כותרת 2, פלייליסט בסדר, תמונה לא. תפרסם"
    d = decision(
        {
            "title": item("approve", "כותרת 2", choice=2),
            "playlist": item("approve", "פלייליסט בסדר"),
            "thumbnail": item("reject", "תמונה לא", feedback="להחליף"),
        },
        publish="yes",
        publish_quote="תפרסם",
    )
    outcome = decide(env(reply), view(approved_items=frozenset()), d, CFG)
    assert "publish" not in types(outcome) and "regenerate" in types(outcome)


def test_a_custom_title_is_accepted_when_valid():
    reply = "כותרת משלי: פרק א בגמרא. פלייליסט בסדר. תמונה בסדר. פרסם"
    d = decision(
        {
            "title": item("change", "כותרת משלי: פרק א בגמרא", value="פרק א בגמרא"),
            "playlist": item("approve", "פלייליסט בסדר"),
            "thumbnail": item("approve", "תמונה בסדר"),
        },
        publish="yes",
        publish_quote="פרסם",
    )
    outcome = decide(env(reply), view(approved_items=frozenset()), d, CFG)
    assert sorted(types(outcome)) == sorted(["set_title", "set_playlist", "approve_item", "publish"])
    assert value_of(outcome, "set_title") == "פרק א בגמרא"


@pytest.mark.parametrize("bad", ["", "x" * 101, "has <tag>", "   "])
def test_invalid_custom_titles_are_refused(bad):
    d = decision({"title": item("change", "my title", value=bad)})
    assert decide(env("my title"), view(), d, CFG).reasons == ("title_invalid",)


def test_title_numbers_are_cross_checked_against_the_words():
    d = decision({"title": item("approve", "Title 2", choice=3)})
    assert decide(env("Title 2"), view(), d, CFG).reasons == ("title_number_mismatch",)
    d = decision({"title": item("approve", "Title 2 or 3", choice=2)})
    assert decide(env("Title 2 or 3"), view(), d, CFG).reasons == ("title_number_mismatch",)


@pytest.mark.parametrize(
    "words",
    ["Title 2 or 3", "titles 2 and 3", "Title 2/3", "כותרת 2 ו-3", "Title 2, 3 is fine too", "Title 2. Chapter 3 is wrong"],
)
def test_any_second_offered_number_in_the_reply_makes_a_title_choice_unsafe(words):
    d = decision({"title": item("approve", words, choice=2)})
    assert decide(env(words), view(), d, CFG).reasons == ("title_number_mismatch",)


@pytest.mark.parametrize("words", ["Title 2", "כותרת 2.", "Title 2. See you at 10:30", "Title 2, call 03-5551234"])
def test_unrelated_numbers_do_not_get_in_the_way(words):
    d = decision({"title": item("approve", words.split(".")[0].split(",")[0], choice=2)})
    assert decide(env(words), view(), d, CFG).kind == "apply"


@pytest.mark.parametrize("choice", [0, 4, None])
def test_a_title_choice_must_be_one_of_the_offered(choice):
    d = decision({"title": item("approve", "title", choice=choice)})
    assert decide(env("title"), view(), d, CFG).reasons == ("title_invalid",)


def test_playlist_can_be_changed_by_name_or_id_but_only_to_a_known_one():
    ok = decision({"playlist": item("change", "Playlist: שיעורי הלכה", value="שיעורי הלכה")})
    assert decide(env("Playlist: שיעורי הלכה"), view(), ok, CFG).actions[0].value == "PL-HALACHA"
    by_id = decision({"playlist": item("change", "playlist pl-halacha", value="PL-HALACHA")})
    assert decide(env("playlist pl-halacha"), view(), by_id, CFG).actions[0].value == "PL-HALACHA"
    unknown = decision({"playlist": item("change", "playlist: משהו", value="משהו")})
    assert decide(env("playlist: משהו"), view(), unknown, CFG).reasons == ("playlist_unknown",)


def test_publish_waits_for_items_that_were_never_approved_and_says_which():
    d = decision(publish="yes", publish_quote="Publish")
    outcome = decide(env("Publish"), view(approved_items=frozenset()), d, CFG)
    assert types(outcome) == ["hold_publish"]
    assert outcome.missing == ("title", "playlist", "thumbnail")


def test_publish_is_allowed_once_earlier_approvals_cover_the_rest():
    d = decision({"thumbnail": item("approve", "Thumbnail OK")}, publish="yes", publish_quote="Publish")
    outcome = decide(env("Thumbnail OK. Publish."), view(approved_items=frozenset({"title", "playlist"})), d, CFG)
    assert types(outcome) == ["approve_item", "publish"]


def test_declining_to_publish_is_recorded_as_a_decision_not_a_question():
    d = decision(publish="no", publish_quote="Don't publish yet")
    outcome = decide(env("Don't publish yet"), view(), d, CFG)
    assert outcome.kind == "apply" and types(outcome) == ["hold_publish"]


def test_a_reply_that_decides_nothing_gets_a_question():
    outcome = decide(env("Looks fine"), view(), decision(), CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("nothing_decided",)


def test_ambiguity_reported_by_the_ai_means_nothing_is_applied():
    d = decision({"title": item("approve", "Title 2", choice=2)}, ambiguities=("also mentions another one",))
    outcome = decide(env("Title 2, or the other one"), view(), d, CFG)
    assert outcome.kind == "clarify" and outcome.actions == ()


def test_not_a_lesson_is_only_accepted_alone():
    alone = decision(not_a_lesson=True, not_a_lesson_quote="לא שיעור")
    assert types(decide(env("לא שיעור"), view(), alone, CFG)) == ["not_a_lesson"]
    mixed = decision({"title": item("approve", "כותרת 1", choice=1)}, not_a_lesson=True, not_a_lesson_quote="לא שיעור")
    assert decide(env("כותרת 1. לא שיעור"), view(), mixed, CFG).reasons == ("conflict",)


def test_a_bad_ai_answer_is_a_question_not_an_action():
    outcome = decide(env("Publish"), view(), BadDecision("garbled"), CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("bad_decision",)


# ================================================================ who and when


def test_strangers_and_unauthenticated_mail_are_ignored_silently():
    d = always("yes")("Publish")
    forged = env("Publish", sender="Rabbi <attacker@evil.example>")
    assert decide(forged, view(), d, CFG).kind == "ignore"
    lookalike = env("Publish", sender="owner@example.org.evil.example")
    assert decide(lookalike, view(), d, CFG).kind == "ignore"
    spoofed = env("Publish", auth="mx.google.com; dmarc=fail (p=REJECT)")
    assert decide(spoofed, view(), d, CFG).reasons == ("failed_authentication",)
    assert decide(env("Publish", auth=None), view(), d, CFG).kind == "ignore"


def test_sender_comparison_ignores_case_and_display_name():
    assert pre_checks(env("x", sender=f"Someone Else <{OWNER.upper()}>"), view(), CFG) is None


def test_dmarc_can_be_switched_off_for_testing_only():
    lax = PolicyConfig(frozenset({OWNER}), require_dmarc=False)
    assert pre_checks(env("x", auth=None), view(), lax) is None


@pytest.mark.parametrize("state", [s for s in State if s != State.AWAITING_REPLY])
def test_replies_are_only_acted_on_while_waiting_for_one(state):
    outcome = decide(env("Publish"), view(state=state), always("yes")("Publish"), CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("not_awaiting_reply",)


def test_a_reply_to_an_older_version_or_a_foreign_thread_is_questioned():
    two_versions = view(sent_message_ids=(V1, V2))
    assert decide(env("Publish", in_reply_to=V1), two_versions, always("yes")("Publish"), CFG).reasons == (
        "reply_to_older_version",
    )
    assert decide(env("Publish", in_reply_to="<other@x>"), view(), always("yes")("Publish"), CFG).reasons == (
        "not_our_thread",
    )
    assert pre_checks(env("Publish", in_reply_to=V2), two_versions, CFG) is None


def test_an_empty_reply_or_only_a_quote_is_questioned():
    assert pre_checks(env(""), view(), CFG).reasons == ("empty_reply",)
    assert pre_checks(env("> Publish\n> yes"), view(), CFG).reasons == ("empty_reply",)


# ================================================================ reading the AI's answer


def good():
    return {
        "items": {"title": {"verdict": "approve", "choice": 2, "quote": "Title 2"}},
        "publish": "none",
        "publish_quote": "",
        "not_a_lesson": False,
        "not_a_lesson_quote": "",
        "ambiguities": [],
    }


def test_a_well_formed_answer_is_parsed():
    d = parse_decision(good())
    assert d.items["title"].choice == 2 and d.items["title"].verdict == Verdict.APPROVE


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(publish="maybe"),
        lambda d: d["items"].update(nonsense={"verdict": "approve", "quote": "x"}),
        lambda d: d["items"]["title"].update(verdict="yes"),
        lambda d: d["items"]["title"].update(choice="2"),
        lambda d: d["items"]["title"].update(choice=True),
        lambda d: d["items"]["title"].update(quote=7),
        lambda d: d.update(ambiguities="none"),
        lambda d: d.update(not_a_lesson="no"),
        lambda d: d.update(items=[]),
    ],
)
def test_malformed_answers_are_rejected(mutate):
    raw = good()
    mutate(raw)
    with pytest.raises(BadDecision):
        parse_decision(raw)


@pytest.mark.parametrize("raw", [None, "yes", 5, ["publish"]])
def test_answers_that_are_not_objects_are_rejected(raw):
    with pytest.raises(BadDecision):
        parse_decision(raw)
