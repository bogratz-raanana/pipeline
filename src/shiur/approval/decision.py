"""The structured answer Claude gives about a reply, validated before anything trusts it."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping

from ..errors import ShiurError

ITEMS = ("playlist", "title", "thumbnail", "description", "shorts", "trim")
MAX_TITLE_LENGTH = 100  # YouTube limit


class BadDecision(ShiurError):
    """The AI's answer is missing, malformed or inconsistent. Never acted on."""


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    CHANGE = "change"
    NONE = "none"


@dataclass(frozen=True)
class ItemDecision:
    verdict: Verdict = Verdict.NONE
    choice: int | None = None  # which of the offered titles (1-based)
    value: str | None = None  # a replacement title, or the name of another playlist
    feedback: str | None = None  # what to do differently when regenerating
    quote: str = ""  # the exact words of the reply this verdict rests on


@dataclass(frozen=True)
class ReplyDecision:
    items: Mapping[str, ItemDecision] = field(default_factory=dict)
    publish: str = "none"  # "yes" | "no" | "none"
    publish_quote: str = ""
    not_a_lesson: bool = False
    not_a_lesson_quote: str = ""
    ambiguities: tuple[str, ...] = ()


# JSON schema handed to the model (structured output).
DECISION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["items", "publish", "publish_quote", "not_a_lesson", "not_a_lesson_quote", "ambiguities"],
    "properties": {
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                name: {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["verdict", "quote"],
                    "properties": {
                        "verdict": {"enum": [v.value for v in Verdict]},
                        "choice": {"type": ["integer", "null"]},
                        "value": {"type": ["string", "null"]},
                        "feedback": {"type": ["string", "null"]},
                        "quote": {"type": "string"},
                    },
                }
                for name in ITEMS
            },
        },
        "publish": {"enum": ["yes", "no", "none"]},
        "publish_quote": {"type": "string"},
        "not_a_lesson": {"type": "boolean"},
        "not_a_lesson_quote": {"type": "string"},
        "ambiguities": {"type": "array", "items": {"type": "string"}},
    },
}


def _text(value: Any, what: str, *, allow_none: bool = False) -> str | None:
    if value is None and allow_none:
        return None
    if not isinstance(value, str):
        raise BadDecision(f"{what} must be text")
    return value


def parse_decision(raw: Any) -> ReplyDecision:
    """Validate the model's JSON strictly. Anything unexpected raises BadDecision."""
    if not isinstance(raw, Mapping):
        raise BadDecision("the answer is not an object")
    try:
        raw_items = raw.get("items", {})
        if not isinstance(raw_items, Mapping):
            raise BadDecision("items must be an object")
        unknown = set(raw_items) - set(ITEMS)
        if unknown:
            raise BadDecision(f"unknown items {sorted(unknown)}")
        items: dict[str, ItemDecision] = {}
        for name, entry in raw_items.items():
            if not isinstance(entry, Mapping):
                raise BadDecision(f"item {name} must be an object")
            try:
                verdict = Verdict(entry.get("verdict", "none"))
            except ValueError as exc:
                raise BadDecision(f"item {name}: bad verdict {entry.get('verdict')!r}") from exc
            choice = entry.get("choice")
            if choice is not None and (isinstance(choice, bool) or not isinstance(choice, int)):
                raise BadDecision(f"item {name}: choice must be a whole number")
            items[name] = ItemDecision(
                verdict=verdict,
                choice=choice,
                value=_text(entry.get("value"), f"{name}.value", allow_none=True),
                feedback=_text(entry.get("feedback"), f"{name}.feedback", allow_none=True),
                quote=_text(entry.get("quote", ""), f"{name}.quote") or "",
            )
        publish = raw.get("publish", "none")
        if publish not in ("yes", "no", "none"):
            raise BadDecision(f"bad publish value {publish!r}")
        ambiguities = raw.get("ambiguities", [])
        if not isinstance(ambiguities, list) or not all(isinstance(a, str) for a in ambiguities):
            raise BadDecision("ambiguities must be a list of text")
        not_a_lesson = raw.get("not_a_lesson", False)
        if not isinstance(not_a_lesson, bool):
            raise BadDecision("not_a_lesson must be true or false")
        return ReplyDecision(
            items=items,
            publish=publish,
            publish_quote=_text(raw.get("publish_quote", ""), "publish_quote") or "",
            not_a_lesson=not_a_lesson,
            not_a_lesson_quote=_text(raw.get("not_a_lesson_quote", ""), "not_a_lesson_quote") or "",
            ambiguities=tuple(ambiguities),
        )
    except BadDecision:
        raise
    except (TypeError, AttributeError) as exc:  # defensive: never let a odd shape escape as a crash
        raise BadDecision(f"unreadable answer: {exc}") from exc
