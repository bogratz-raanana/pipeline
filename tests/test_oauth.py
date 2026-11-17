"""Google sign-in against a simulated Google: no network, no browser, no account."""

import json
import threading
import urllib.parse
import urllib.request

import pytest

from shiur.errors import AuthError, PermanentError, RetryableError
from shiur.oauth import (
    GMAIL_SCOPES, OAuthClient, StoredToken, authorize, build_auth_url, load_client, pkce_pair,
    store_client_from_json,
)
from shiur.secrets import MemoryStore
from shiur.youtube.http import Response

CLIENT = OAuthClient("cid", "csecret")


class Google:
    """A transport that plays the token endpoint."""

    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, headers, body, timeout=60.0):
        self.calls.append((method, url, dict(urllib.parse.parse_qsl(body.decode()))))
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return Response(nxt[0], {}, json.dumps(nxt[1]).encode())


def browser(code="the-code", state=None, error=None):
    """What the owner's browser does: Google sends it back to the local address with a code."""
    def open_browser(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        params = {"state": state or q["state"]}
        params.update({"error": error} if error else {"code": code})
        target = q["redirect_uri"] + "/?" + urllib.parse.urlencode(params)
        threading.Thread(target=lambda: urllib.request.urlopen(target, timeout=5).read(), daemon=True).start()
    return open_browser


def test_the_client_file_from_google_is_stored_and_read_back():
    store = MemoryStore()
    text = json.dumps({"installed": {"client_id": "abc", "client_secret": "def", "redirect_uris": ["http://localhost"]}})
    assert store_client_from_json(store, text) == OAuthClient("abc", "def")
    assert load_client(store) == OAuthClient("abc", "def")
    with pytest.raises(PermanentError):
        store_client_from_json(store, "{not json")
    with pytest.raises(PermanentError):
        load_client(MemoryStore())


def test_the_sign_in_url_asks_for_offline_access_with_pkce():
    verifier, challenge = pkce_pair()
    url = build_auth_url(CLIENT, "http://127.0.0.1:5000", GMAIL_SCOPES, challenge, "st")
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    assert q["access_type"] == "offline" and q["code_challenge_method"] == "S256" and q["state"] == "st"
    assert q["code_challenge"] == challenge and q["scope"].split() == list(GMAIL_SCOPES)


def test_sign_in_stores_the_refresh_token_and_sends_the_pkce_verifier():
    store = MemoryStore()
    google = Google((200, {"refresh_token": "R1", "access_token": "A", "scope": " ".join(GMAIL_SCOPES)}))
    authorize(CLIENT, GMAIL_SCOPES, store, "gmail", transport=google, open_browser=browser(), timeout_s=10)
    assert store.get("gmail") == "R1"
    (_, url, sent), = google.calls
    assert sent["code"] == "the-code" and sent["grant_type"] == "authorization_code" and sent["code_verifier"]
    assert sent["redirect_uri"].startswith("http://127.0.0.1:")


def test_a_wrong_state_a_refusal_and_missing_scopes_store_nothing():
    for opener, google, text in [
        (browser(state="forged"), Google(), "state"),
        (browser(error="access_denied"), Google(), "refused"),
        (browser(), Google((200, {"refresh_token": "R", "scope": GMAIL_SCOPES[0]})), "everything"),
        (browser(), Google((400, {"error": "invalid_grant"})), "refresh token"),
    ]:
        store = MemoryStore()
        with pytest.raises(PermanentError, match=text):
            authorize(CLIENT, GMAIL_SCOPES, store, "gmail", transport=google, open_browser=opener, timeout_s=10)
        assert store.get("gmail") is None


def test_no_answer_from_the_browser_times_out():
    with pytest.raises(PermanentError, match="no answer"):
        authorize(CLIENT, GMAIL_SCOPES, MemoryStore(), "gmail", transport=Google(),
                  open_browser=lambda url: None, timeout_s=2)


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def test_access_tokens_are_refreshed_only_when_they_run_out():
    store, clock = MemoryStore(), Clock()
    store.set("youtube", "R1")
    google = Google((200, {"access_token": "A1", "expires_in": 3600}), (200, {"access_token": "A2", "expires_in": 3600}))
    token = StoredToken(CLIENT, store, "youtube", transport=google, clock=clock)
    assert token.access_token() == "A1" and token.access_token() == "A1" and len(google.calls) == 1
    assert google.calls[0][2]["refresh_token"] == "R1" and google.calls[0][2]["grant_type"] == "refresh_token"
    clock.t += 3600 - 30  # inside the safety margin: refresh before it dies
    assert token.access_token() == "A2" and len(google.calls) == 2


def test_refresh_failures_are_sorted_into_the_pipelines_kinds():
    store = MemoryStore()
    token = StoredToken(CLIENT, store, "youtube", transport=Google(), clock=Clock())
    with pytest.raises(AuthError, match="not signed in"):
        token.access_token()
    store.set("youtube", "R1")
    for answer, kind in [((400, {"error": "invalid_grant"}), AuthError), ((503, {}), RetryableError),
                         (RetryableError("network"), RetryableError)]:
        token = StoredToken(CLIENT, store, "youtube", transport=Google(answer), clock=Clock())
        with pytest.raises(kind):
            token.access_token()


def test_an_expired_sign_in_halts_and_says_how_to_fix_it():
    from shiur.errors import SignInExpired
    store = MemoryStore()
    store.set("gmail", "R1")
    token = StoredToken(CLIENT, store, "gmail", transport=Google((400, {"error": "invalid_grant"})), clock=Clock())
    with pytest.raises(SignInExpired, match="shiur auth gmail") as caught:
        token.access_token()
    assert isinstance(caught.value, PermanentError)  # the orchestrator halts instead of retrying


def test_an_html_error_page_from_the_token_endpoint_is_retried():
    store = MemoryStore()
    store.set("youtube", "R1")

    class Html(Google):
        def request(self, method, url, headers, body, timeout=60.0):
            return Response(502, {}, b"<html>Bad Gateway</html>")

    token = StoredToken(CLIENT, store, "youtube", transport=Html(), clock=Clock())
    with pytest.raises(RetryableError) as caught:
        token.access_token()
    assert not isinstance(caught.value, PermanentError)


def test_invalidate_forces_a_fresh_access_token():
    store = MemoryStore()
    store.set("youtube", "R1")
    google = Google((200, {"access_token": "A1", "expires_in": 3600}), (200, {"access_token": "A2", "expires_in": 3600}))
    token = StoredToken(CLIENT, store, "youtube", transport=google, clock=Clock())
    assert token.access_token() == "A1"
    token.invalidate()
    assert token.access_token() == "A2" and len(google.calls) == 2
