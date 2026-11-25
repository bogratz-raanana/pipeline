"""Google sign-in for the desktop app: the browser flow once, then silent refreshes.

`authorize` opens the browser, waits for Google to send the user back to a small server on this
PC (127.0.0.1, any free port) and trades the one-time code for a refresh token, which goes into the
secret store. `StoredToken` then hands out short-lived access tokens, refreshing them by itself.
Only the standard library is used, through the same `Transport` as the YouTube client, so all of it
is tested against a simulated Google.

Nothing here prints or logs a token.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import secrets as pysecrets
import threading
import urllib.parse
import webbrowser
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from .errors import AuthError, PermanentError, RetryableError, SignInExpired
from .secrets import SecretStore
from .youtube.http import Transport, UrllibTransport

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CLIENT_KEY = "google-client"  # {"client_id": ..., "client_secret": ...} (a Desktop OAuth client)

YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)
GCLOUD_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)  # Speech-to-Text and Cloud Storage
GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",  # to mark a handled reply as read
)


@dataclass(frozen=True)
class OAuthClient:
    client_id: str
    client_secret: str


def store_client_from_json(store: SecretStore, text: str) -> OAuthClient:
    """The `client_secret_....json` file Google lets you download for a Desktop client."""
    try:
        data = json.loads(text)
        body = data.get("installed") or data.get("web") or data
        client = OAuthClient(str(body["client_id"]), str(body["client_secret"]))
    except (ValueError, KeyError, AttributeError) as exc:
        raise PermanentError("that file is not a Google OAuth client file (client_secret_....json)") from exc
    store.set(CLIENT_KEY, json.dumps({"client_id": client.client_id, "client_secret": client.client_secret}))
    return client


def load_client(store: SecretStore) -> OAuthClient:
    raw = store.get(CLIENT_KEY)
    if not raw:
        raise PermanentError("no Google OAuth client stored yet: run `shiur secrets google-client FILE`")
    data = json.loads(raw)
    return OAuthClient(data["client_id"], data["client_secret"])


def _form(fields: Mapping[str, str]) -> bytes:
    return urllib.parse.urlencode(fields).encode("ascii")


def _post_token(transport: Transport, fields: Mapping[str, str]):
    return transport.request(
        "POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, _form(fields), timeout=30.0
    )


# ---------------------------------------------------------------- the one-time browser sign-in


def pkce_pair() -> tuple[str, str]:
    verifier = pysecrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_auth_url(client: OAuthClient, redirect_uri: str, scopes: Sequence[str], challenge: str, state: str) -> str:
    query = urllib.parse.urlencode({
        "client_id": client.client_id, "redirect_uri": redirect_uri, "response_type": "code",
        "scope": " ".join(scopes), "code_challenge": challenge, "code_challenge_method": "S256",
        "access_type": "offline", "prompt": "consent", "state": state,
    })
    return f"{AUTH_URL}?{query}"


class _Catcher(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        self.server.result = {k: v[0] for k, v in query.items()}  # type: ignore[attr-defined]
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write("<html><body dir='rtl'><h3>ההתחברות הסתיימה. אפשר לסגור את החלון הזה.</h3></body></html>".encode("utf-8"))

    def log_message(self, *args: object) -> None:  # silence: the URL carries the one-time code
        return


def authorize(
    client: OAuthClient,
    scopes: Sequence[str],
    store: SecretStore,
    key: str,
    *,
    transport: Transport | None = None,
    open_browser: Callable[[str], object] = webbrowser.open,
    timeout_s: float = 300.0,
) -> None:
    """Sign in once and keep the refresh token under `key`. Raises PermanentError if it does not work."""
    transport = transport or UrllibTransport()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Catcher)
    server.result = None  # type: ignore[attr-defined]
    server.timeout = 1.0
    redirect = f"http://127.0.0.1:{server.server_address[1]}"
    verifier, challenge = pkce_pair()
    state = pysecrets.token_urlsafe(16)
    open_browser(build_auth_url(client, redirect, scopes, challenge, state))

    waited = 0.0
    try:
        while server.result is None and waited < timeout_s:  # type: ignore[attr-defined]
            server.handle_request()
            waited += 1.0 if server.result is None else 0.0  # type: ignore[attr-defined]
    finally:
        server.server_close()
    result = server.result  # type: ignore[attr-defined]
    if result is None:
        raise PermanentError("no answer from the browser sign-in; try again")
    if result.get("state") != state:
        raise PermanentError("the sign-in answer did not match this request (state); nothing was stored")
    if "error" in result or "code" not in result:
        raise PermanentError(f"Google refused the sign-in: {result.get('error', 'no code')}")

    response = _post_token(transport, {
        "code": result["code"], "client_id": client.client_id, "client_secret": client.client_secret,
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier,
    })
    try:
        body = response.json()
    except ValueError:  # not JSON (an HTML error page): reported by the status check below
        body = {}
    if response.status != 200 or "refresh_token" not in body:
        raise PermanentError(f"Google did not give a refresh token ({response.status} {body.get('error', '')})")
    granted = set(str(body.get("scope", "")).split())
    missing = [s for s in scopes if s not in granted]
    if missing:
        raise PermanentError("the sign-in did not grant everything that is needed: " + ", ".join(missing))
    store.set(key, body["refresh_token"])


# ---------------------------------------------------------------- every day: silent refresh


class StoredToken:
    """A `TokenProvider` backed by the stored refresh token. Access tokens last about an hour."""

    def __init__(
        self, client: OAuthClient, store: SecretStore, key: str, *,
        transport: Transport | None = None, clock: Callable[[], float],
    ) -> None:
        self.client, self.store, self.key = client, store, key
        self.transport = transport or UrllibTransport()
        self.clock = clock
        self._token: str | None = None
        self._expires = 0.0
        self._lock = threading.Lock()

    def access_token(self) -> str:
        with self._lock:
            if self._token and self.clock() < self._expires - 60:
                return self._token
            refresh = self.store.get(self.key)
            if not refresh:
                raise AuthError(f"not signed in yet: run `shiur auth {self.key}`")
            response = _post_token(self.transport, {
                "client_id": self.client.client_id, "client_secret": self.client.client_secret,
                "refresh_token": refresh, "grant_type": "refresh_token",
            })
            try:
                body = response.json()
            except ValueError as exc:  # e.g. an HTML error page from an outage
                raise RetryableError(f"could not refresh the access token ({response.status})") from exc
            if response.status == 400 and body.get("error") == "invalid_grant":
                raise SignInExpired(f"Google no longer accepts the stored sign-in: run `shiur auth {self.key}` again")
            if response.status != 200 or "access_token" not in body:
                raise RetryableError(f"could not refresh the access token ({response.status})")
            self._token = body["access_token"]
            self._expires = self.clock() + float(body.get("expires_in", 3600))
            return self._token

    def invalidate(self) -> None:
        """Forget the cached access token (Google refused it), so the next call refreshes."""
        with self._lock:
            self._token, self._expires = None, 0.0
