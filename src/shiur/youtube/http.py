"""The smallest possible HTTP layer, so the client can be tested against a simulated server and
no heavy Google library is needed."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from ..errors import NetworkDown


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]  # lower-case names
    body: bytes = b""

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8")) if self.body else {}


class Transport(Protocol):
    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float = 60.0
    ) -> Response:
        """Return the response whatever its status. Raise NetworkDown only for network failure."""
        ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: Google answers 308 to mean "resume incomplete", not "moved"."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
        return None


class UrllibTransport:
    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(_NoRedirect())

    def request(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float = 60.0
    ) -> Response:
        req = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
        except urllib.error.HTTPError as err:  # an HTTP answer, including 308 and 4xx/5xx
            return Response(err.code, {k.lower(): v for k, v in err.headers.items()}, err.read())
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            # no answer at all (DNS, refused, timeout): the outage is waited out, see NetworkDown
            raise NetworkDown(f"network problem: {exc}") from exc
