"""The real `Mailbox`: the bot Gmail account through the Gmail REST API.

Plain HTTP through the same `Transport` as the YouTube client (so it is tested against a simulated
Gmail, and no Google library is needed). First exercised for real in Phase 14.

Two things to confirm at go-live, because they cannot be known without the account:
  1. whether Gmail keeps the `Message-ID` header we send. If it replaces it, `send` reads the real one
     back and `sent_as` reports it, but `has()` then knows the message only within this process, so a
     crash between sending and recording could still send a second copy;
  2. that the first `Authentication-Results` header of a received mail is the one Google added.
"""

from __future__ import annotations

import base64
import html
import json
import re
import urllib.parse
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from typing import Any

from ..approval.policy import Envelope, address_of
from ..errors import AuthError, PermanentError, QuotaExceeded, RetryableError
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
        self._sent: dict[str, tuple[str, str | None]] = {}  # our Message-ID -> (the one Gmail used, thread id)
        self._threads: dict[str, str] = {}  # Message-ID -> Gmail thread id, to keep follow-ups in one thread

    # ------------------------------------------------------------------ plumbing

    def _call(self, method: str, path: str, params: dict[str, str] | None = None, body: Any = None) -> dict:
        url = API + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        data = None if body is None else json.dumps(body).encode("utf-8")
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self.tokens.access_token()}"}
            if data is not None:
                headers["Content-Type"] = "application/json"
            response = self.transport.request(method, url, headers, data, timeout=60.0)
            invalidate = getattr(self.tokens, "invalidate", None)
            if response.status != 401 or attempt or invalidate is None:
                break
            invalidate()  # the cached token was refused: get a new one, once
        self._raise_for(response)
        return response.json()

    @staticmethod
    def _raise_for(response: Response) -> None:
        if response.status < 300:
            return
        reason, message = "", ""
        try:
            error = response.json().get("error", {})
            message = str(error.get("message", ""))
            reason = str((error.get("errors") or [{}])[0].get("reason", ""))
        except (ValueError, AttributeError, TypeError):
            pass
        text = f"{response.status} {reason or message}".strip()
        if response.status == 401:
            raise AuthError("Gmail refused the access token")
        if reason == "dailyLimitExceeded":  # waits for the limit without using up attempts
            raise QuotaExceeded(f"Gmail answered {text}")
        if reason in ("rateLimitExceeded", "userRateLimitExceeded") or response.status in (408, 429) or response.status >= 500:
            raise RetryableError(f"Gmail answered {text}")
        raise PermanentError(f"Gmail refused the request ({text})")

    def _lookup(self, message_id: str) -> dict | None:
        """Gmail's reference ({"id", "threadId"}) for a Message-ID header, or None."""
        found = self._call("GET", "/messages", {"q": _query_id(message_id), "maxResults": "1"})
        refs = found.get("messages") or []
        return refs[0] if refs else None

    # ------------------------------------------------------------------ Mailbox

    def has(self, message_id: str) -> bool:
        if message_id in self._sent:  # sent from here, even if Gmail gave it another Message-ID
            return True
        return self._lookup(message_id) is not None

    def send(self, message: EmailMessage) -> bool:
        """Send once per Message-ID. False if that message already exists in the account.

        Gmail may replace our Message-ID with its own; the one it really used is read back, so
        `sent_as` can tell which id a reply will name. A message that answers one of ours (In-Reply-To)
        is put in the same Gmail thread."""
        message_id = message["Message-ID"]
        if not message_id:
            raise ValueError("message needs a Message-ID so duplicates can be detected")
        if self.has(message_id):
            return False
        body: dict[str, Any] = {"raw": _b64(message.as_bytes())}
        thread = self._thread_of(message["In-Reply-To"])
        if thread:
            body["threadId"] = thread
        sent = self._call("POST", "/messages/send", body=body)
        thread_id = sent.get("threadId")
        self._sent[message_id] = (message_id, thread_id)  # recorded first: `has` must know even if the read-back fails
        if thread_id:
            self._threads[message_id] = thread_id
        if sent.get("id"):
            meta = self._call("GET", f"/messages/{sent['id']}", {"format": "metadata", "metadataHeaders": "Message-ID"})
            real = _headers(meta.get("payload", {})).get("message-id") or message_id
            self._sent[message_id] = (real, thread_id)
            if thread_id:
                self._threads[real] = thread_id
        return True

    def sent_as(self, message_id: str) -> tuple[str, str | None]:
        """(the Message-ID the recipient sees, Gmail's thread id) for a message we sent."""
        if message_id in self._sent:
            return self._sent[message_id]
        ref = self._lookup(message_id)
        return message_id, (ref.get("threadId") if ref else None)

    def _thread_of(self, message_id: str | None) -> str | None:
        if not message_id:
            return None
        if message_id in self._threads:
            return self._threads[message_id]
        ref = self._lookup(message_id)
        return ref.get("threadId") if ref else None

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
            ref = self._lookup(message_id)
            if ref is None:
                return
            gmail_id = ref["id"]
        self._call("POST", f"/messages/{gmail_id}/modify", body={"removeLabelIds": ["UNREAD"]})

    # ------------------------------------------------------------------ one message

    def _read(self, gmail_id: str) -> Envelope | None:
        msg = self._call("GET", f"/messages/{gmail_id}", {"format": "full"})
        payload = msg.get("payload", {})
        headers = _headers(payload)
        message_id = headers.get("message-id")
        if not message_id:
            return None
        self._gmail_ids[message_id] = gmail_id
        if msg.get("threadId"):
            self._threads[message_id] = msg["threadId"]
        raw_sender = headers.get("from", "")
        sender = _decoded(raw_sender)
        if address_of(sender) != address_of(raw_sender):  # decoding must never change who it is from
            sender = raw_sender
        return Envelope(
            message_id=message_id,
            sender=sender,
            subject=_decoded(headers.get("subject", "")),
            body=_body_text(payload),
            in_reply_to=headers.get("in-reply-to"),
            thread_id=msg.get("threadId"),
            auth_results=headers.get("authentication-results"),
        )


def _headers(part: dict) -> dict[str, str]:
    """Header names in lower case. The FIRST of a name is the topmost: the one our server added."""
    headers: dict[str, str] = {}
    for h in part.get("headers", []) or []:
        headers.setdefault(str(h["name"]).lower(), str(h["value"]))
    return headers


def _decoded(value: str) -> str:
    """RFC 2047 encoded words (=?utf-8?b?...?=) as text; plain text comes back unchanged."""
    try:
        return str(make_header(decode_header(value)))
    except (ValueError, LookupError, UnicodeError):
        return value


def _part_text(part: dict, mime: str) -> str:
    """The first `mime` part of a (possibly multipart) message, decoded with the part's charset."""
    if str(part.get("mimeType", "")).startswith(mime) and part.get("body", {}).get("data"):
        content_type = Message()
        content_type["Content-Type"] = _headers(part).get("content-type", mime)
        raw = _unb64(part["body"]["data"])
        try:
            return raw.decode(content_type.get_content_charset() or "utf-8", errors="replace")
        except LookupError:  # a charset Python does not know
            return raw.decode("utf-8", errors="replace")
    for child in part.get("parts", []) or []:
        text = _part_text(child, mime)
        if text:
            return text
    return ""


def _body_text(payload: dict) -> str:
    """The text/plain body; if the mail has only HTML, that HTML reduced to plain text."""
    text = _part_text(payload, "text/plain")
    if text:
        return text
    page = _part_text(payload, "text/html")
    page = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", "", page)
    page = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h\d)\s*>", "\n", page)
    return html.unescape(re.sub(r"<[^>]*>", "", page)).strip()
