"""One authenticated call to a Google Cloud API, with Google's errors mapped to ours.

Used by the Speech-to-Text and Cloud Storage adapters. No Google library: only the shared
`Transport` (so it is tested against a simulated Google) and a `TokenProvider`
(`oauth.StoredToken`)."""

from __future__ import annotations

from typing import Mapping, Protocol

from ..errors import AuthError, PermanentError, RetryableError
from ..youtube.http import Response, Transport


class TokenProvider(Protocol):
    def access_token(self) -> str: ...
    def invalidate(self) -> None: ...


def _problem(resp: Response) -> tuple[str, str]:
    """(status text such as PERMISSION_DENIED, message) from Google's JSON error body."""
    try:
        err = resp.json().get("error", {})
        if isinstance(err, dict):
            return str(err.get("status", "")), str(err.get("message", ""))
    except (ValueError, AttributeError):
        pass
    return "", resp.body[:200].decode("utf-8", "replace")


def raise_for_status(resp: Response, what: str) -> None:
    """Return quietly for 2xx; otherwise raise the error class that tells the orchestrator what to do."""
    if 200 <= resp.status < 300:
        return
    status, message = _problem(resp)
    detail = f"{what}: Google answered {resp.status} {status} {message}".strip()
    if resp.status == 401:
        raise AuthError(detail)
    if resp.status == 403:
        text = f"{status} {message}".lower()
        if "billing" in text:
            raise PermanentError(f"{detail}. Billing is not enabled on the Google Cloud project (docs/GO_LIVE.md).")
        if "has not been used" in text or "disabled" in text or "service_disabled" in text:
            raise PermanentError(f"{detail}. Enable the Cloud Speech-to-Text and Cloud Storage APIs (docs/GO_LIVE.md).")
        if "quota" in text or "rate" in text:
            raise RetryableError(detail)
        raise PermanentError(f"{detail}. The signed-in account may not use this project or bucket.")
    if resp.status in (408, 409, 429) or resp.status >= 500:
        raise RetryableError(detail)
    raise PermanentError(detail)  # 400, 404 and the rest: asking again cannot help


class GCloud:
    def __init__(self, transport: Transport, token: TokenProvider) -> None:
        self.transport, self.token = transport, token

    def request(
        self, method: str, url: str, body: bytes | None = None, headers: Mapping[str, str] | None = None,
        timeout: float = 120.0,
    ) -> Response:
        """The raw answer (any status), after one retry with a fresh token if the first was refused."""
        for attempt in (1, 2):
            sent = {"Authorization": f"Bearer {self.token.access_token()}", **(headers or {})}
            resp = self.transport.request(method, url, sent, body, timeout=timeout)
            if resp.status == 401 and attempt == 1:
                self.token.invalidate()
                continue
            return resp
        return resp  # pragma: no cover - the loop always returns

    def call(self, method: str, url: str, what: str, body: bytes | None = None,
             headers: Mapping[str, str] | None = None, timeout: float = 120.0) -> Response:
        """Like `request`, but any non-2xx answer raises (see `raise_for_status`)."""
        resp = self.request(method, url, body, headers, timeout)
        raise_for_status(resp, what)
        return resp
