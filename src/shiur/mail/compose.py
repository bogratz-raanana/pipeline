"""Build the emails. No Hebrew appears in this file: every word the owner reads is in templates/.

Three kinds of email, all in ONE Gmail thread (same subject, In-Reply-To and References set):
  approval       the numbered review of a lesson (sent again, revised, after a rejection)
  clarification  "I did not change anything, please answer again" after an unclear reply
  confirmation   "this is what I understood and did" after every applied reply

Message-IDs are deterministic, so a retry after a crash produces the same ID and can be
recognised as already sent. Gmail may assign its own ID when it actually sends; the Gmail adapter
must record the real one (see PLAN.md, Section 6, item 18).
"""

from __future__ import annotations

import hashlib
import mimetypes
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Mapping, Sequence

from jinja2 import Environment, PackageLoader, StrictUndefined, select_autoescape

from ..approval.apply import ApplyResult
from ..models import State

_HOLD_REASONS = ("publish_held_pending_regeneration", "publish_held_missing_items", "publish_declined")


def _timestamp(seconds: float) -> str:
    """Chapter-style time: 05:30, or 1:05:30 from one hour on."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


_env = Environment(
    loader=PackageLoader("shiur.mail", "templates"),
    autoescape=select_autoescape(enabled_extensions=("html.j2",), default=False),
    undefined=StrictUndefined,  # a missing value is a bug, never a silent blank in an email
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=False,
)
_env.filters["timestamp"] = _timestamp


@dataclass(frozen=True)
class Addresses:
    sender: str
    to: str
    message_id_domain: str = "shiur.invalid"


@dataclass(frozen=True)
class Short:
    start: float
    end: float
    why: str = ""


@dataclass(frozen=True)
class ApprovalContent:
    code: str
    version: int
    subject_title: str  # fixed at version 1, so every email stays in one thread
    video_name: str
    preview_url: str
    playlist_name: str
    titles: Sequence[str]
    description: str
    other_playlists: Sequence[str] = ()
    shorts: Sequence[Short] = ()
    trim_start: float | None = None
    trim_end: float | None = None
    warnings: Sequence[str] = ()  # codes from shiur.capture
    thumbnail_path: Path | None = None
    thumbnail_is_placeholder: bool = False
    revised: Sequence[str] = ()  # items regenerated since the last version
    feedback: Mapping[str, str] = field(default_factory=dict)
    approved_items: Sequence[str] = ()
    publish_held: bool = False


def _subject(code: str, title: str) -> str:
    return _env.get_template("subject.txt.j2").render(code=code, title=title).strip()


def _short_hash(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]


def _new_message(addresses: Addresses, subject: str, message_id: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Message-ID"] = message_id
    msg["Subject"] = subject
    msg["From"] = addresses.sender
    msg["To"] = addresses.to
    return msg


def _thread(msg: EmailMessage, in_reply_to: str | None, references: Sequence[str]) -> None:
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    refs = [r for r in references if r]
    if in_reply_to and in_reply_to not in refs:
        refs.append(in_reply_to)
    if refs:
        msg["References"] = " ".join(refs)


def _body(msg: EmailMessage, kind: str, **values: object) -> None:
    msg.set_content(_env.get_template(f"{kind}.txt.j2").render(**values))
    msg.add_alternative(_env.get_template(f"{kind}.html.j2").render(**values), subtype="html")


def compose_approval(
    content: ApprovalContent,
    addresses: Addresses,
    *,
    in_reply_to: str | None = None,
    references: Sequence[str] = (),
) -> EmailMessage:
    message_id = f"<{content.code}.v{content.version}@{addresses.message_id_domain}>"
    msg = _new_message(addresses, _subject(content.code, content.subject_title), message_id)
    _thread(msg, in_reply_to, references)
    has_thumbnail = content.thumbnail_path is not None
    _body(
        msg,
        "approval",
        code=content.code,
        version=content.version,
        video_name=content.video_name,
        preview_url=content.preview_url,
        playlist_name=content.playlist_name,
        other_playlists=list(content.other_playlists),
        titles=list(content.titles),
        description=content.description,
        shorts=list(content.shorts),
        trim_start=content.trim_start,
        trim_end=content.trim_end,
        warnings=list(content.warnings),
        has_thumbnail=has_thumbnail,
        thumbnail_is_placeholder=content.thumbnail_is_placeholder,
        revised=list(content.revised),
        feedback=dict(content.feedback),
        approved_items=list(content.approved_items),
        publish_held=content.publish_held,
    )
    if has_thumbnail:
        path = Path(content.thumbnail_path)
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        maintype, _, subtype = mime.partition("/")
        msg.get_payload()[1].add_related(path.read_bytes(), maintype=maintype, subtype=subtype, cid="<thumbnail>")
    return msg


def compose_clarification(
    code: str,
    subject_title: str,
    reasons: Sequence[str],
    addresses: Addresses,
    *,
    reply_message_id: str,
    thread_message_ids: Sequence[str] = (),
    playlists: Sequence[str] = (),
    titles: Sequence[str] = (),
) -> EmailMessage:
    message_id = f"<{code}.clarify.{_short_hash(reply_message_id)}@{addresses.message_id_domain}>"
    msg = _new_message(addresses, _subject(code, subject_title), message_id)
    _thread(msg, reply_message_id, thread_message_ids)
    _body(msg, "clarification", code=code, reasons=list(reasons), playlists=list(playlists), titles=list(titles))
    return msg


def compose_confirmation(
    code: str,
    subject_title: str,
    result: ApplyResult,
    addresses: Addresses,
    *,
    reply_message_id: str,
    thread_message_ids: Sequence[str] = (),
    playlists: Mapping[str, str] | None = None,
) -> EmailMessage:
    """Say what was understood and done after an applied reply."""
    message_id = f"<{code}.confirm.{_short_hash(reply_message_id)}@{addresses.message_id_domain}>"
    msg = _new_message(addresses, _subject(code, subject_title), message_id)
    _thread(msg, reply_message_id, thread_message_ids)
    _body(
        msg,
        "confirmation",
        code=code,
        actions=list(result.actions),
        hold_reasons=[r for r in result.reasons if r in _HOLD_REASONS],
        missing=list(result.missing),
        playlists=dict(playlists or {}),
        waits_for_new_version=result.new_state == State.REVISING,
        published=any(a.type == "publish" for a in result.actions),
        suggestion=result.suggestion,
    )
    return msg
