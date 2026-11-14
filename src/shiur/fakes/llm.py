"""A fake Claude for tests: you decide what it answers."""

from __future__ import annotations

from typing import Any, Callable


class ScriptedLLM:
    """`respond(prompt)` returns the JSON to answer with (or raises to simulate a failure)."""

    def __init__(self, respond: Callable[[str], Any]) -> None:
        self.respond = respond
        self.prompts: list[str] = []

    def complete_json(self, prompt: str, schema: dict[str, Any], *, model: str | None = None) -> Any:
        self.prompts.append(prompt)
        return self.respond(prompt)
