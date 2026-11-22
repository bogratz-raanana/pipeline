"""The real `LLM` port: Claude through the official Anthropic SDK.

Written before the API key exists, so it is only tested against a stand-in client
(tests/test_claude_llm.py). The first real call is Phase 14.

Design:
- The caller's schema is shown to the model inside the prompt and the answer is parsed as JSON.
  Every caller validates the result in code anyway, so no provider-side schema feature is needed.
- A failure that may pass (rate limit, overload, network) is a RetryableError: the orchestrator
  waits and tries again. A bad key or a rejected request is a PermanentError, and so is a refusal;
  none of them is ever turned into a silent "reject".
- The SDK is imported when the first call is made, so the rest of the program (and the tests) do
  not need it installed.
"""

from __future__ import annotations

import json
import re
from typing import Any

from shiur.errors import AuthError, NetworkDown, PermanentError, RetryableError

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_TOKENS = 16000

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def extract_json(text: str) -> Any:
    """The JSON value in the model's text: plain, inside a code fence, or the first {...} / [...] in prose."""
    text = text.strip()
    candidates = [text]
    candidates += [m.strip() for m in _FENCE.findall(text)]
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start, end = text.find(open_ch), text.rfind(close_ch)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    raise RetryableError("the AI did not answer with valid JSON")


class ClaudeLLM:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        client: Any = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        effort: str = "high",
        api_key: str | None = None,
    ) -> None:
        self.api_key = api_key  # from the secret store; None = let the SDK look in the environment
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise PermanentError("the 'anthropic' package is not installed (uv add anthropic)") from exc
            # a stored key, else ANTHROPIC_API_KEY (or a logged-in profile)
            self._client = anthropic.Anthropic(api_key=self.api_key) if self.api_key else anthropic.Anthropic()
        return self._client

    def complete_json(self, prompt: str, schema: dict[str, Any], *, model: str | None = None) -> Any:
        client = self._get_client()
        full_prompt = (
            f"{prompt}\n\n"
            "Answer with one JSON value only, with no text before or after it. "
            f"It must match this JSON schema:\n{json.dumps(schema, ensure_ascii=False)}"
        )
        try:
            response = client.messages.create(
                model=model or self.model,
                max_tokens=self.max_tokens,
                output_config={"effort": self.effort},
                messages=[{"role": "user", "content": full_prompt}],
            )
        except Exception as exc:  # the SDK's own typed errors, sorted by what the pipeline should do
            raise _translate(exc) from exc
        if getattr(response, "stop_reason", None) == "refusal":
            raise PermanentError("the AI declined to answer this request")
        if getattr(response, "stop_reason", None) == "max_tokens":
            raise RetryableError("the AI's answer was cut off (max_tokens)")
        text = "".join(b.text for b in response.content if getattr(b, "type", None) == "text")
        return extract_json(text)


def _translate(exc: Exception) -> Exception:
    """Map an SDK error to the pipeline's kinds, by status code or class name so no import is needed."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if status in (401, 403) or name in ("AuthenticationError", "PermissionDeniedError"):
        return AuthError(f"AI authorization failed: {exc}")
    if status in (400, 404, 413, 422) or name in ("BadRequestError", "NotFoundError"):
        return PermanentError(f"the AI request was rejected: {exc}")
    if name in ("APIConnectionError", "APITimeoutError"):  # no answer at all: the PC is offline
        return NetworkDown(f"the AI cannot be reached (network problem): {exc}")
    # 408, 409, 429, 5xx, 529 (overloaded) may pass
    return RetryableError(f"the AI is not available right now: {exc}")
