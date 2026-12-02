"""What the approval email hands to the review page (web/review/) inside the link.

The link is `<page url>#z.<payload>`: JSON, raw-deflated, base64url. Everything after `#` stays in
the browser, so the lesson's details never reach the server that hosts the page. The page turns the
owner's choices into a reply email; the code in `token` ties that reply to this very email.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import zlib
from typing import Any, Mapping, Sequence

from ..metadata.chapters import format_timestamp

PAYLOAD_VERSION = 1
TOKEN_LABEL = "קוד אישור"  # the page writes "קוד אישור: <token>" as the last line of the reply


def install_secret(db) -> str:
    """The secret of this installation, made once and kept in the database. It never leaves the PC:
    only codes derived from it do."""
    value = db.meta_get("reply_secret")
    if not value:
        value = secrets.token_hex(32)
        db.meta_set("reply_secret", value)
    return value


def reply_token(secret: str, code: str, version: int) -> str:
    """The code of one approval email: 32 hex characters, letters and digits only, so nothing in a reply
    can mistake it for words or numbers. Derived, not random, so that a send repeated after a crash
    carries the very same code as the first attempt."""
    digest = hmac.new(secret.encode("ascii"), f"{code}:v{version}".encode("utf-8"), hashlib.sha256)
    return digest.hexdigest()[:32]


def encode(payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)  # raw deflate: what the browser's DecompressionStream reads
    packed = packer.compress(raw) + packer.flush()
    return "z." + base64.urlsafe_b64encode(packed).decode("ascii").rstrip("=")


def decode(fragment: str) -> dict[str, Any]:
    """The reverse of `encode` (for tests and for a human looking at a link)."""
    fragment = fragment.removeprefix("#")
    if not fragment.startswith("z."):
        raise ValueError("not a review payload")
    body = fragment[2:]
    packed = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    return json.loads(zlib.decompress(packed, -15).decode("utf-8"))


def review_url(page_url: str, payload: Mapping[str, Any]) -> str:
    return f"{page_url.split('#', 1)[0]}#{encode(payload)}"


def trim_questions(trim: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Where the AI thought the lesson starts / ends but was not sure enough to cut: the owner is asked."""
    out = []
    for side, key in (("start", "proposed_start"), ("end", "proposed_end")):
        seconds = trim.get(key)
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
            out.append({"id": f"trim_{side}", "side": side, "time": format_timestamp(float(seconds))})
    return out


def build_payload(
    *,
    code: str,
    version: int,
    to: str,
    subject: str,
    token: str,
    preview_url: str,
    titles: Sequence[str],
    playlists: Mapping[str, str],
    playlist_id: str | None,
    description: str,
    shorts: Sequence[Mapping[str, Any]],
    trim_start: str | None,
    trim_end: str | None,
    notes: Sequence[str],
    questions: Sequence[Mapping[str, Any]] = (),
    thumbnail: str = "youtube",
    approved: Sequence[str] = (),
    revised: Sequence[str] = (),
    needs_name: bool = False,
) -> dict[str, Any]:
    """`thumbnail` is "youtube" (YouTube keeps its own, nothing to approve), "provider" or "placeholder"."""
    return {
        "v": PAYLOAD_VERSION, "code": code, "version": version, "to": to, "subject": subject, "token": token,
        "preview_url": preview_url, "titles": list(titles),
        "playlists": [[i, n] for i, n in playlists.items()], "playlist_id": playlist_id,
        "description": description, "shorts": [dict(s) for s in shorts],
        "trim_start": trim_start, "trim_end": trim_end,
        "notes": list(notes), "questions": [dict(q) for q in questions],
        "thumbnail": thumbnail, "approved": list(approved), "revised": list(revised),
        "needs_name": needs_name,
    }
