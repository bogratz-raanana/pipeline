"""What may happen because of a reply. Pure code, no AI, easy to test exhaustively.

The AI only PROPOSES (a `ReplyDecision`). This module accepts a proposal only when it passes
every cross-check against the actual words of the reply. Principles:

  * unknown, malformed or unauthenticated senders are ignored without a word;
  * an AI answer that is malformed, ambiguous or not backed by the reply's own words is never
    acted on: the owner gets a clarification question instead of a guess;
  * every verdict must quote words that occur in the reply AND name the item it is about, so a
    model cannot manufacture an approval out of an unrelated sentence;
  * the words are read independently of the AI: a rejection the AI forgot to report, or a publish
    instruction contradicted elsewhere in the reply, stops everything;
  * PUBLISH needs the AI to say yes AND the plain words to contain a clear, unhedged instruction
    AND every required item to be approved AND nothing waiting to be redone.
"""

from __future__ import annotations

import hmac
import re
from dataclasses import dataclass, field
from email.utils import getaddresses
from typing import Mapping

from ..models import State
from .decision import ITEMS, MAX_TITLE_LENGTH, BadDecision, ReplyDecision, Verdict
from .text import (
    INSTRUCTION_RE,
    contains_publish_instruction,
    explicit_title_numbers,
    lone_numbers,
    negative_item_mentions,
    normalize,
    quote_mentions_item,
    strip_quoted,
)

# Items that must be explicitly approved (now or earlier) before a video can go public.
REQUIRED_FOR_PUBLISH = ("title", "playlist", "thumbnail")

_TOKEN_LINE = re.compile(r"קוד אישור\s*:\s*([0-9a-f]{32})(?![0-9a-f])", re.IGNORECASE)


def reply_token_in(text: str) -> str | None:
    """The code the review page writes at the end of a reply, in lower case. None unless there is exactly
    ONE code in the text: two (a quoted older page mail beside a new one) is not something we accept."""
    found = _TOKEN_LINE.findall(normalize(text))
    return found[0].lower() if len(found) == 1 else None


_COMMENT = re.compile(r"\([^)]*\)")
_AUTH_RESULT = re.compile(r"(\w+)\s*=\s*(\w+)(.*)$")
_AUTH_PROPERTY = re.compile(r"([\w.-]+)=([^\s;]+)")


def address_of(sender: str | None) -> str:
    """'Name <a@b.c>' or 'a@b.c' -> 'a@b.c' in lower case. A field holding anything other than
    exactly ONE address (several mailboxes, groups, residue) gives '' and so never matches."""
    found = [address for _name, address in getaddresses([sender or ""]) if address]
    if len(found) != 1 or "@" not in found[0] or any(c.isspace() for c in found[0]):
        return ""
    return found[0].strip().lower()


@dataclass(frozen=True)
class Envelope:
    """The facts about an incoming email that the policy needs."""

    message_id: str
    sender: str
    subject: str
    body: str
    in_reply_to: str | None = None
    thread_id: str | None = None
    # The Authentication-Results header added by OUR receiving server. The mail adapter must pass
    # only that header, never one written by the sender.
    auth_results: str | None = None


@dataclass(frozen=True)
class PolicyConfig:
    owner_addresses: frozenset[str]
    require_dmarc: bool = True
    trusted_authserv: str | None = None  # e.g. "mx.google.com": results from anyone else are refused
    require_alignment: bool = True  # the DMARC result must be about the sender's own domain
    hold_publish_when_rejections: bool = True  # "Thumbnail no. Publish." waits for the new thumbnail
    required_items: tuple[str, ...] = REQUIRED_FOR_PUBLISH  # without a thumbnail of ours there is none to approve


@dataclass(frozen=True)
class LessonView:
    """What was offered in the approval emails, and what has already been decided."""

    code: str
    state: State
    offered_titles: tuple[str, ...] = ()
    suggested_playlist_id: str | None = None
    playlists: Mapping[str, str] = field(default_factory=dict)  # playlist id -> name
    sent_message_ids: tuple[str, ...] = ()  # our approval emails, oldest first
    thread_id: str | None = None  # the mail thread our emails belong to, if known
    approved_items: frozenset[str] = frozenset()
    reply_tokens: tuple[str, ...] = ()  # codes of our approval emails that carry a review-page link, oldest first


@dataclass(frozen=True)
class Action:
    type: str  # set_title | set_playlist | approve_item | regenerate | publish | hold_publish | not_a_lesson
    item: str | None = None
    value: str | None = None
    feedback: str | None = None


@dataclass(frozen=True)
class Outcome:
    kind: str  # "ignore" (say nothing) | "clarify" (ask the owner) | "apply"
    reasons: tuple[str, ...] = ()
    actions: tuple[Action, ...] = ()
    missing: tuple[str, ...] = ()  # items still needed before publishing


def _ignore(reason: str) -> Outcome:
    return Outcome("ignore", (reason,))


def _clarify(*reasons: str) -> Outcome:
    return Outcome("clarify", tuple(reasons))


def authentication_passes(results: str | None, sender_address: str, cfg: PolicyConfig) -> bool:
    """Read an Authentication-Results header strictly: the receiver must be the trusted one (when
    configured), there must be exactly ONE dmarc result and it must be a pass, and (by default) it
    must be for the sender's own domain. Duplicates, extra servers or conflicting results fail."""
    if not results:
        return False
    results = " ".join(results.split())  # a header folded over several lines is one line
    parts = [p.strip() for p in _COMMENT.sub(" ", results).split(";") if p.strip()]
    if not parts:
        return False
    authserv = parts[0].split()[0].lower()
    if cfg.trusted_authserv and authserv != cfg.trusted_authserv.lower():
        return False
    dmarc = []
    for part in parts[1:]:
        match = _AUTH_RESULT.match(part)
        if match and match.group(1).lower() == "dmarc":
            dmarc.append((match.group(2).lower(), dict(_AUTH_PROPERTY.findall(match.group(3)))))
    if len(dmarc) != 1 or dmarc[0][0] != "pass":
        return False
    if cfg.require_alignment:
        domain = dmarc[0][1].get("header.from", "").strip("<>").lower()
        if not domain or domain != sender_address.rpartition("@")[2]:
            return False
    return True


def pre_checks(env: Envelope, view: LessonView, cfg: PolicyConfig) -> Outcome | None:
    """Everything that can be decided without asking the AI. None means 'carry on'."""
    sender = address_of(env.sender)
    if not sender or sender not in cfg.owner_addresses:
        return _ignore("unknown_sender")
    if cfg.require_dmarc and not authentication_passes(env.auth_results, sender, cfg):
        return _ignore("failed_authentication")
    if view.state != State.AWAITING_REPLY:
        return _clarify("not_awaiting_reply")
    written = strip_quoted(env.body)
    token = reply_token_in(written)
    if token is not None and env.in_reply_to is None and any(hmac.compare_digest(token, known) for known in view.reply_tokens):
        # Made on the review page: a mail written from a link is a NEW mail (no In-Reply-To), so the code that
        # only OUR email carried says which email it answers, and it must be that of the latest email. A mail
        # that is a threaded reply (for example to the owner's own earlier page mail, with its text quoted)
        # never takes this road: the thread rules below apply to it. The sender and DMARC checks above are
        # the same as for any reply. The last entry is "" when the latest email carried no code at all.
        latest = view.reply_tokens[-1]
        if not latest or not hmac.compare_digest(token, latest):
            return _clarify("reply_to_older_version")
    else:
        if view.sent_message_ids:
            # A reply must say which of OUR emails it answers, and it must be the latest one.
            if env.in_reply_to is None or env.in_reply_to not in view.sent_message_ids:
                return _clarify("not_our_thread")
            if env.in_reply_to != view.sent_message_ids[-1]:
                return _clarify("reply_to_older_version")
        if view.thread_id is not None and env.thread_id != view.thread_id:
            return _clarify("not_our_thread")
    if not written:
        return _clarify("empty_reply")
    return None


def _quote_in(quote: str, flat_text: str) -> bool:
    quote = normalize(quote)
    return bool(quote) and quote in flat_text


def _valid_title(value: str | None) -> str | None:
    if value is None:
        return None
    title = value.strip()
    if 1 <= len(title) <= MAX_TITLE_LENGTH and "<" not in title and ">" not in title:
        return title
    return None


def _resolve_playlist(value: str | None, playlists: Mapping[str, str]) -> str | None:
    wanted = normalize(value or "")
    if not wanted:
        return None
    for playlist_id, name in playlists.items():
        if wanted in (normalize(playlist_id), normalize(name)):
            return playlist_id
    return None


def decide(
    env: Envelope,
    view: LessonView,
    interpreted: ReplyDecision | BadDecision,
    cfg: PolicyConfig,
) -> Outcome:
    early = pre_checks(env, view, cfg)
    if early is not None:
        return early
    if isinstance(interpreted, BadDecision):
        return _clarify("bad_decision")
    d = interpreted
    if d.ambiguities:
        return _clarify("ambiguity")

    text = strip_quoted(env.body)
    flat = normalize(text)

    # Every verdict must rest on words that are really in the reply AND name the item concerned.
    for name, item in d.items.items():
        if item.verdict == Verdict.NONE:
            continue
        if not _quote_in(item.quote, flat):
            return _clarify("quote_not_in_reply")
        if not quote_mentions_item(item.quote, name):
            return _clarify("item_not_grounded")
    if d.not_a_lesson and not _quote_in(d.not_a_lesson_quote, flat):
        return _clarify("quote_not_in_reply")
    if d.publish != "none" and not _quote_in(d.publish_quote, flat):
        return _clarify("quote_not_in_reply")

    # The words may say an item is not accepted even if the AI forgot to report it.
    for name in sorted(negative_item_mentions(text) & set(ITEMS)):
        reported = d.items.get(name)
        if reported is None or reported.verdict not in (Verdict.REJECT, Verdict.CHANGE):
            return _clarify("rejection_unreported")

    if d.not_a_lesson:
        decided_something_else = d.publish != "none" or any(i.verdict != Verdict.NONE for i in d.items.values())
        if decided_something_else:
            return _clarify("conflict")
        return Outcome("apply", ("not_a_lesson",), (Action("not_a_lesson"),))

    actions: list[Action] = []
    approved_now: set[str] = set()
    rejected_now: set[str] = set()

    for name in ITEMS:
        item = d.items.get(name)
        if item is None or item.verdict == Verdict.NONE:
            continue
        feedback = item.feedback or item.value or ""

        if name == "title":
            if item.verdict == Verdict.APPROVE:
                choice = item.choice
                if choice is None or not 1 <= choice <= len(view.offered_titles):
                    return _clarify("title_invalid")
                # Any other offered number in the reply ("Title 2, or 3") means we cannot be sure.
                in_range = {n for n in lone_numbers(text) if 1 <= n <= len(view.offered_titles)}
                numbers = explicit_title_numbers(text) | in_range
                if numbers and numbers != {choice}:
                    return _clarify("title_number_mismatch")
                actions.append(Action("set_title", "title", view.offered_titles[choice - 1]))
                approved_now.add("title")
            elif item.verdict == Verdict.CHANGE:
                title = _valid_title(item.value)
                if title is None:
                    return _clarify("title_invalid")
                actions.append(Action("set_title", "title", title))
                approved_now.add("title")
            else:
                actions.append(Action("regenerate", "title", feedback=feedback))
                rejected_now.add("title")

        elif name == "playlist":
            if item.verdict == Verdict.APPROVE:
                if view.suggested_playlist_id is None or view.suggested_playlist_id not in view.playlists:
                    return _clarify("playlist_unknown")
                actions.append(Action("set_playlist", "playlist", view.suggested_playlist_id))
                approved_now.add("playlist")
            elif item.verdict == Verdict.CHANGE:
                playlist_id = _resolve_playlist(item.value, view.playlists)
                if playlist_id is None:
                    return _clarify("playlist_unknown")
                actions.append(Action("set_playlist", "playlist", playlist_id))
                approved_now.add("playlist")
            else:
                actions.append(Action("regenerate", "playlist", feedback=feedback))
                rejected_now.add("playlist")

        else:  # thumbnail, description, shorts, trim
            if item.verdict == Verdict.APPROVE:
                actions.append(Action("approve_item", name))
                approved_now.add(name)
            else:  # reject or change both mean "make a new one"
                actions.append(Action("regenerate", name, feedback=feedback))
                rejected_now.add(name)

    reasons: list[str] = []
    missing: tuple[str, ...] = ()

    # ---------------------------------------------------------------- publishing
    says_publish_in_words = contains_publish_instruction(text)
    if d.publish == "yes":
        if not says_publish_in_words or not INSTRUCTION_RE.search(d.publish_quote):
            return _clarify("publish_unconfirmed")
        approved_after = (set(view.approved_items) | approved_now) - rejected_now
        missing = tuple(i for i in cfg.required_items if i not in approved_after)
        if rejected_now and cfg.hold_publish_when_rejections:
            reasons.append("publish_held_pending_regeneration")
            actions.append(Action("hold_publish"))
        elif missing:
            reasons.append("publish_held_missing_items")
            actions.append(Action("hold_publish"))
        else:
            actions.append(Action("publish"))
    elif says_publish_in_words:
        # The words say publish but the AI does not: never guess which one is right.
        return _clarify("publish_disagreement")
    elif d.publish == "no":
        reasons.append("publish_declined")
        actions.append(Action("hold_publish"))

    if not actions:
        return _clarify("nothing_decided")
    return Outcome("apply", tuple(reasons), tuple(actions), missing)
