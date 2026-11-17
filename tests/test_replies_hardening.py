"""One test per weakness found by the independent Codex review of reply handling.

Each of these started as a concrete way to make a video public, or to misread an owner, that the
first version allowed."""

import pytest

from reply_corpus import PUBLISH_BUT_REJECTS_AN_ITEM
from shiur.approval import text as T
from shiur.approval.policy import PolicyConfig, address_of, authentication_passes, decide, pre_checks
from test_replies import CFG, OWNER, V1, V2, decision, env, item, types, view

GMAIL = "mx.google.com; dkim=pass; spf=pass; dmarc=pass (p=NONE sp=NONE) header.from=example.org"


# ---- 1. an AI cannot manufacture approvals out of an unrelated sentence


def test_approvals_quoting_only_the_word_publish_are_refused():
    hostile = decision(
        {
            "title": item("approve", "Publish", choice=1),
            "playlist": item("approve", "Publish"),
            "thumbnail": item("approve", "Publish"),
        },
        publish="yes",
        publish_quote="Publish",
    )
    outcome = decide(env("Publish"), view(approved_items=frozenset()), hostile, CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("item_not_grounded",)


@pytest.mark.parametrize(
    "name,quote",
    [("title", "כותרת 2"), ("playlist", "פלייליסט בסדר"), ("thumbnail", "תמונה בסדר"), ("description", "תיאור טוב"),
     ("shorts", "קטעי shorts מעולים")],
)
def test_a_quote_that_names_its_item_is_grounded(name, quote):
    kwargs = {"choice": 2} if name == "title" else {}
    outcome = decide(env(quote), view(), decision({name: item("approve", quote, **kwargs)}), CFG)
    assert outcome.kind == "apply"


# ---- 2. a rejection the AI forgot cannot hide behind an old approval


@pytest.mark.parametrize("reply", PUBLISH_BUT_REJECTS_AN_ITEM)
def test_a_textual_rejection_the_ai_did_not_report_stops_the_publish(reply):
    forgetful = decision(publish="yes", publish_quote=reply)
    outcome = decide(env(reply), view(), forgetful, CFG)  # everything was approved earlier
    assert "publish" not in types(outcome) and outcome.reasons == ("rejection_unreported",)


def test_when_the_ai_does_report_the_rejection_the_publish_is_held_instead():
    reply = "Thumbnail no. Publish."
    d = decision({"thumbnail": item("reject", "Thumbnail no")}, publish="yes", publish_quote="Publish")
    outcome = decide(env(reply), view(), d, CFG)
    assert types(outcome) == ["regenerate", "hold_publish"]


@pytest.mark.parametrize("approving_instead", ["approve", "none"])
def test_an_ai_that_calls_a_rejected_item_approved_is_caught(approving_instead):
    items = {"thumbnail": item("approve", "Thumbnail no")} if approving_instead == "approve" else {}
    outcome = decide(env("Thumbnail no"), view(), decision(items), CFG)
    assert outcome.reasons == ("rejection_unreported",)


def test_negatives_are_found_per_clause_so_other_items_are_not_blamed():
    assert T.negative_item_mentions("Title 2, playlist OK, thumbnail no") == {"thumbnail"}
    assert T.negative_item_mentions("כותרת 2 ותמונה לא") == {"thumbnail"}
    assert T.negative_item_mentions("Title 2. Playlist OK. Thumbnail OK.") == set()
    assert T.negative_item_mentions("don't publish") == set()


# ---- 3 and 10. who sent it, and was it really them


@pytest.mark.parametrize(
    "header",
    [
        "attacker.invalid; dmarc=pass header.from=evil.test; mx.google.com; dmarc=fail header.from=example.org",
        "mx.google.com; dmarc=pass header.from=example.org; dmarc=fail header.from=example.org",
        "mx.google.com; dmarc=pass header.from=evil.test",  # passes, but for someone else's domain
        "mx.google.com; dmarc=pass",  # no domain to align with
        "mx.google.com; dmarc=fail header.from=example.org",
        "mx.google.com; spf=pass",
        "",
    ],
)
def test_authentication_results_are_read_strictly(header):
    assert authentication_passes(header, OWNER, CFG) is False


def test_a_genuine_gmail_header_passes_even_with_comments():
    assert authentication_passes(GMAIL, OWNER, CFG) is True


def test_a_trusted_receiver_can_be_required():
    strict = PolicyConfig(frozenset({OWNER}), trusted_authserv="mx.google.com")
    assert authentication_passes(GMAIL, OWNER, strict) is True
    assert authentication_passes(GMAIL.replace("mx.google.com", "mx.evil.test", 1), OWNER, strict) is False


@pytest.mark.parametrize(
    "sender",
    [
        "Owner <owner@example.org>, Attacker <attacker@evil.test>",
        "owner@example.org, attacker@evil.test",
        "Owner <owner@example.org> Attacker <attacker@evil.test>",
        "",
        "owner",
        "owner@example.org.evil.example",
    ],
)
def test_only_exactly_one_matching_address_is_the_owner(sender):
    assert address_of(sender) != OWNER
    assert pre_checks(env("Publish", sender=sender), view(), CFG).kind == "ignore"


def test_an_authenticated_stranger_is_still_a_stranger():
    """Valid DMARC for their OWN domain proves who they are, not that they are the owner."""
    stranger = env("Publish", sender="attacker@evil.test", auth="mx.google.com; dmarc=pass header.from=evil.test")
    outcome = pre_checks(stranger, view(), CFG)
    assert outcome.kind == "ignore" and outcome.reasons == ("unknown_sender",)


def test_a_display_name_that_looks_like_an_address_does_not_matter():
    assert address_of('"attacker@evil.test" <owner@example.org>') == OWNER
    assert address_of('"owner@example.org" <attacker@evil.test>') == "attacker@evil.test"


# ---- 4, 5, 6. what counts as an instruction


@pytest.mark.parametrize(
    "reply",
    ["Unpublish this", "republish it", "publishing soon", "It was published", "פורסם", "פרסמתי", "אפרסם", "פרסום ברשת",
     "Should we publish", "Please avoid publishing", "Publish. Actually, don't publish.", "Publish, then undo"],
)
def test_forms_that_are_not_commands_do_not_count(reply):
    assert T.contains_publish_instruction(reply) is False


@pytest.mark.parametrize("reply", ["Publish", "go live", "ופרסם", "פרסמו", "תפרסמו", "ותפרסם", "תעלו לאוויר"])
def test_genuine_command_forms_do_count(reply):
    assert T.contains_publish_instruction(reply) is True


def test_a_second_publishing_sentence_that_contradicts_the_first_cancels_it():
    d = decision(publish="yes", publish_quote="Publish")
    outcome = decide(env("Publish. Actually, don't publish."), view(), d, CFG)
    assert "publish" not in types(outcome)


# ---- 7. forwarded messages and other quoting styles


def test_forwarded_and_outlook_quotes_are_cut_away():
    forwarded = 'FYI\n---------- Forwarded message ---------\nFrom: Bot <bot@shiur.invalid>\nReply "Publish" to make it public.'
    assert T.strip_quoted(forwarded) == "FYI"
    assert T.strip_quoted("thanks\nBegin forwarded message:\nPublish") == "thanks"
    outlook = "ok\nFrom: Bot <bot@x.invalid>\nSent: Monday\nTo: Owner\nSubject: x\n\nPublish now"
    assert T.strip_quoted(outlook) == "ok"
    assert T.strip_quoted("ok\nמאת: בוט\nנשלח: יום שני\nנושא: x\nפרסם") == "ok"
    assert T.strip_quoted("ok\n&gt; Publish\n&gt; yes") == "ok"


def test_a_line_starting_with_from_in_the_owners_own_words_is_kept():
    assert T.strip_quoted("From now on, title 2") == "From now on, title 2"


# ---- 8. the reply must say which of our emails it answers


def test_a_reply_without_in_reply_to_is_not_trusted_to_belong_to_the_lesson():
    outcome = pre_checks(env("Publish", in_reply_to=None), view(), CFG)
    assert outcome.kind == "clarify" and outcome.reasons == ("not_our_thread",)


def test_the_mail_thread_must_match_when_it_is_known():
    known = view(thread_id="T1")
    assert pre_checks(env("x"), known, CFG) is None
    other = env("x")
    other = type(other)(other.message_id, other.sender, other.subject, other.body, other.in_reply_to, "OTHER", other.auth_results)
    assert pre_checks(other, known, CFG).reasons == ("not_our_thread",)


def test_replying_to_the_newest_email_is_fine():
    assert pre_checks(env("x", in_reply_to=V2), view(sent_message_ids=(V1, V2)), CFG) is None


# ---- 11. look-alike letters


@pytest.mark.parametrize(
    "reply",
    ["dоn't publish", "puбlish", "don't pυblish"],  # Cyrillic о and б, Greek υ inside a word
)
def test_a_word_mixing_alphabets_makes_the_reply_unclear(reply):
    assert T.has_mixed_script_word(reply)
    assert T.contains_publish_instruction(reply) is False


def test_ordinary_mixed_language_text_is_not_mistaken_for_a_trick():
    assert T.has_mixed_script_word("Publish from my iPhone") is False
    assert T.has_mixed_script_word("תפרסם מה-iPhone") is False
    assert T.contains_publish_instruction("Publish from my iPhone") is True


def test_a_header_folded_over_several_lines_still_passes():
    folded = "mx.google.com;\r\n       dkim=pass;\r\n       dmarc=pass (p=NONE sp=NONE)\r\n\theader.from=example.org"
    assert authentication_passes(folded, OWNER, CFG) is True
