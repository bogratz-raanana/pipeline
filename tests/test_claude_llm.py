"""The Claude adapter against a stand-in client (the real one needs a key: Phase 14)."""

from types import SimpleNamespace as NS

import pytest

from shiur.errors import AuthError, PermanentError, RetryableError
from shiur.llm.claude import ClaudeLLM, extract_json


class StatusError(Exception):
    def __init__(self, status_code, message="boom"):
        super().__init__(message)
        self.status_code = status_code


class FakeClient:
    def __init__(self, *, text=None, stop_reason="end_turn", error=None):
        self.calls = []
        self.messages = self
        self._text, self._stop, self._error = text, stop_reason, error

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self._error:
            raise self._error
        blocks = [NS(type="thinking", thinking=""), NS(type="text", text=self._text)]
        return NS(content=blocks, stop_reason=self._stop)


SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}}


def test_a_plain_json_answer_is_returned_and_the_request_is_well_formed():
    client = FakeClient(text='{"ok": true, "reason_he": "שיעור"}')
    llm = ClaudeLLM(client=client)
    assert llm.complete_json("decide", SCHEMA) == {"ok": True, "reason_he": "שיעור"}
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5" and call["output_config"] == {"effort": "high"}
    assert "temperature" not in call and "thinking" not in call and "tool_choice" not in call
    prompt = call["messages"][0]["content"]
    assert prompt.startswith("decide") and '"ok"' in prompt  # the schema is shown to the model


def test_the_caller_can_choose_the_model():
    client = FakeClient(text="{}")
    ClaudeLLM(client=client).complete_json("x", SCHEMA, model="claude-sonnet-5-5")
    assert client.calls[0]["model"] == "claude-sonnet-5-5"


@pytest.mark.parametrize("text", [
    '```json\n{"a": 1}\n```',
    'Here it is: {"a": 1} Hope that helps.',
    '  {"a": 1}  ',
])
def test_json_is_found_in_a_fence_or_in_prose(text):
    assert extract_json(text) == {"a": 1}


def test_an_answer_that_is_not_json_is_retryable():
    with pytest.raises(RetryableError):
        ClaudeLLM(client=FakeClient(text="no json at all")).complete_json("x", SCHEMA)


def test_a_cut_off_answer_is_retryable_and_a_refusal_is_permanent():
    with pytest.raises(RetryableError):
        ClaudeLLM(client=FakeClient(text='{"a"', stop_reason="max_tokens")).complete_json("x", SCHEMA)
    with pytest.raises(PermanentError):
        ClaudeLLM(client=FakeClient(text="", stop_reason="refusal")).complete_json("x", SCHEMA)


@pytest.mark.parametrize("status,kind", [
    (429, RetryableError), (500, RetryableError), (529, RetryableError),
    (401, AuthError), (403, AuthError), (400, PermanentError), (404, PermanentError),
])
def test_sdk_errors_become_the_pipelines_kinds(status, kind):
    with pytest.raises(kind) as info:
        ClaudeLLM(client=FakeClient(error=StatusError(status))).complete_json("x", SCHEMA)
    assert type(info.value) is kind


def test_a_network_error_is_retryable():
    with pytest.raises(RetryableError):
        ClaudeLLM(client=FakeClient(error=ConnectionError("down"))).complete_json("x", SCHEMA)


def test_without_the_sdk_the_failure_is_plain(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_anthropic(name, *a, **k):
        if name == "anthropic":
            raise ImportError(name)
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_anthropic)
    with pytest.raises(PermanentError, match="anthropic"):
        ClaudeLLM().complete_json("x", SCHEMA)
