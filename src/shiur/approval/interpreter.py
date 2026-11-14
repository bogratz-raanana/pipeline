"""Ask Claude what a reply says. The answer is validated but never trusted: `policy.decide`
cross-checks it against the reply's own words."""

from __future__ import annotations

import json
from typing import Mapping, Sequence

from ..errors import RetryableError
from ..llm import load_prompt
from ..ports import LLM
from .decision import DECISION_SCHEMA, BadDecision, ReplyDecision, parse_decision


def build_prompt(
    reply_text: str,
    offered_titles: Sequence[str],
    suggested_playlist_id: str | None,
    playlists: Mapping[str, str],
) -> str:
    titles = "\n".join(f"{i}. {t}" for i, t in enumerate(offered_titles, 1)) or "(none)"
    listing = "\n".join(f"{pid}: {name}" for pid, name in playlists.items()) or "(none)"
    suggested = (
        f"{suggested_playlist_id}: {playlists.get(suggested_playlist_id, '?')}"
        if suggested_playlist_id
        else "(none)"
    )
    return (
        load_prompt("parse_reply")
        .replace("{{OFFERED_TITLES}}", titles)
        .replace("{{SUGGESTED_PLAYLIST}}", suggested)
        .replace("{{PLAYLISTS}}", listing)
        # The reply goes in as a JSON string: quotes and line breaks are escaped, so nothing in it
        # can close a wrapper and pose as part of the instructions.
        .replace("{{REPLY_JSON}}", json.dumps(reply_text, ensure_ascii=False))
    )


class ReplyInterpreter:
    def __init__(self, llm: LLM, model: str | None = None) -> None:
        self.llm = llm
        self.model = model

    def interpret(
        self,
        reply_text: str,
        offered_titles: Sequence[str],
        suggested_playlist_id: str | None,
        playlists: Mapping[str, str],
    ) -> ReplyDecision | BadDecision:
        """A decision, or a BadDecision (never an exception) when the AI answers badly.
        If the AI service itself is down (RetryableError) that propagates: try again later,
        do not ask the owner a question just because our side was unavailable."""
        prompt = build_prompt(reply_text, offered_titles, suggested_playlist_id, playlists)
        try:
            raw = self.llm.complete_json(prompt, DECISION_SCHEMA, model=self.model)
        except RetryableError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken answer must never become an action
            return BadDecision(f"{type(exc).__name__}: {exc}")
        try:
            return parse_decision(raw)
        except BadDecision as bad:
            return bad
        except json.JSONDecodeError as exc:  # defensive: raw may be a string
            return BadDecision(str(exc))
