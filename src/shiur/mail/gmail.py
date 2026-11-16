"""The real `Mailbox`: the bot Gmail account through the Gmail REST API.

Plain HTTP through the same `Transport` as the YouTube client (so it is tested against a simulated
Gmail, and no Google library is needed). First exercised for real in Phase 14.

Two things to confirm at go-live, because they cannot be known without the account:
  1. that Gmail keeps the `Message-ID` header we send (`has()` and the once-only send rely on it);
  2. that the first `Authentication-Results` header of a received mail is the one Google added.
"""

from __future__ import annotations

import base64
import json
import urllib.parse
from email.message import EmailMessage
from typing import Any

from ..approval.policy import Envelope
from ..errors import AuthError, PermanentError, RetryableError
from ..youtube.client import TokenProvider
from ..youtube.http import Response, Transport, UrllibTransport

API = "https://gmail.googleapis.com/gmail/v1/users/me"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _query_id(message_id: str) -> str:
    return "rfc822msgid:" + message_id.strip().strip("<>")


class GmailMailbox:
    def __init__(
        self, tokens: TokenProvider, owner_address: str, *, transport: Transport | None = None,
        max_unread: int = 25,
    ) -> None:
        self.tokens, self.owner = tokens, owner_address.strip().lower()
        self.transport = transport or UrllibTransport()
        self.max_unread = max_unread
        self._gmail_ids: dict[str, str] = {}  # Message-ID -> Gmail's own id, from the last fetch

    # ------------------------------------------------------------------ plumbing

    def _call(self, method: str, path: str, params: dict[str, str] | None = None, body: Any = None) -> dict:
        url = API + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        headers = {"Authorization": f"Bearer {self.tokens.access_token()}"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        response = self.transport.request(method, url, headers, data, timeout=60.0)
        self._raise_for(response)
        return response.json()

    @staticmethod
    def _raise_for(response: Response) -> None:
        if response.status < 300:
            return
        reason = ""
        try:
            reason = str(response.json().get("error", {}).get("message", ""))
        except (ValueError, AttributeError):
            pass
        if response.status == 401:
            raise AuthError("Gmail refused the access token")
        if response.status in (408, 429) or response.status >= 500:
            raise RetryableError(f"Gmail answered {response.status} {reason}".strip())
        raise PermanentError(f"Gmail refused the request ({response.status} {reason})".strip())

    # ------------------------------------------------------------------ Mailbox

    def has(self, message_id: str) -> bool:
        found = self._call("GET", "/messages", {"q": _query_id(message_id), "maxResults": "1"})
        return bool(found.get("messages"))

    def send(self, message: EmailMessage) -> bool:
        """Send once per Message-ID. False if that message already exists in the account."""
        message_id = message["Message-ID"]
        if not message_id:
            raise ValueError("message needs a Message-ID so duplicates can be detected")
        if self.has(message_id):
            return False
        self._call("POST", "/messages/send", body={"raw": _b64(message.as_bytes())})
        return True

    def fetch_new(self) -> list[Envelope]:
        """Unread mail from the owner, oldest first. Anyone else's mail is never read here."""
        found = self._call("GET", "/messages", {
            "q": f"is:unread in:inbox from:{self.owner}", "maxResults": str(self.max_unread),
        })
        envelopes = []
        for ref in found.get("messages", []):
            envelope = self._read(ref["id"])
            if envelope is not None:
                envelopes.append(envelope)
        return list(reversed(envelopes))  # Gmail lists the newest first

    def mark_read(self, message_id: str) -> None:
        gmail_id = self._gmail_ids.get(message_id)
        if gmail_id is None:
            found = self._call("GET", "/messages", {"q": _query_id(message_id), "maxResults": "1"})
            refs = found.get("messages") or []
            if not refs:
                return
            gmail_id = refs[0]["id"]
        self._call("POST", f"/messages/{gmail_id}/modify", body={"removeLabelIds": ["UNREAD"]})

    # ------------------------------------------------------------------ one message

    def _read(self, gmail_id: str) -> Envelope | None:
        msg = self._call("GET", f"/messages/{gmail_id}", {"format": "full"})
        payload = msg.get("payload", {})
        headers: dict[str, str] = {}
        for h in payload.get("headers", []):  # the FIRST of a name is the topmost: the one our server added
            headers.setdefault(str(h["name"]).lower(), str(h["value"]))
        message_id = headers.get("message-id")
        if not message_id:
            return None
        self._gmail_ids[message_id] = gmail_id
        return Envelope(
            message_id=message_id,
            sender=headers.get("from", ""),
            subject=headers.get("subject", ""),
            body=_plain_text(payload),
            in_reply_to=headers.get("in-reply-to"),
            thread_id=msg.get("threadId"),
            auth_results=headers.get("authentication-results"),
        )


def _plain_text(part: dict) -> str:
    """The text/plain body of a (possibly multipart) message."""
    if str(part.get("mimeType", "")).startswith("text/plain") and part.get("body", {}).get("data"):
        return _unb64(part["body"]["data"]).decode("utf-8", errors="replace")
    for child in part.get("parts", []) or []:
        text = _plain_text(child)
        if text:
            return text
    return ""
