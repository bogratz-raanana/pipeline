"""Fake Gmail: sent messages are written as .eml files in an outbox folder.

Every send ATTEMPT is also appended to `attempts.log`, even one the fake refuses as a duplicate.
Real Gmail would deliver a second copy, so tests must look at the attempts, not only at the
deduplicated files, or the fake would hide the very bug the tests exist to catch.
"""

from __future__ import annotations

import os
import re
from email import message_from_string, policy
from email.message import EmailMessage
from pathlib import Path

from ..approval.policy import Envelope
from ..fsutil import atomic_write_bytes

ATTEMPTS_LOG = "attempts.log"


class FakeMailbox:
    def __init__(self, outbox: Path) -> None:
        self.outbox = Path(outbox)
        self.outbox.mkdir(parents=True, exist_ok=True)

    def _path(self, message_id: str) -> Path:
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", message_id.strip("<>"))
        return self.outbox / f"{safe}.eml"

    def has(self, message_id: str) -> bool:
        return self._path(message_id).exists()

    def sent_as(self, message_id: str) -> tuple[str, str | None]:
        return message_id, None  # the fake keeps our Message-ID and has no threads

    def attempts(self) -> list[str]:
        log = self.outbox / ATTEMPTS_LOG
        return log.read_text(encoding="utf-8").split() if log.exists() else []

    # ------------------------------------------------------------------ incoming mail

    @property
    def inbox(self) -> Path:
        """Drop a reply here as a .txt file: header lines (From, Subject, Message-ID, In-Reply-To,
        Authentication-Results), a blank line, then the body. UTF-8, so Hebrew works."""
        path = self.outbox.parent / "inbox"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def _read(path: Path) -> Envelope:
        # Headers are parsed by the email library; the body is taken as plain UTF-8 text. (The
        # library would turn a Hebrew body without a charset header into \uXXXX escapes.)
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        head, _, body = text.partition("\n\n")
        parsed = message_from_string(head, policy=policy.default)

        def header(name: str) -> str | None:
            return str(parsed[name]) if parsed[name] else None

        return Envelope(
            message_id=header("Message-ID") or f"<file:{path.name}>",
            sender=header("From") or "",
            subject=header("Subject") or "",
            body=body,
            in_reply_to=header("In-Reply-To"),
            thread_id=header("X-Thread-Id"),
            auth_results=header("Authentication-Results"),
        )

    def fetch_new(self) -> list[Envelope]:
        """Replies not yet marked as read, oldest file name first."""
        return [self._read(path) for path in sorted(self.inbox.glob("*.txt"))]

    def mark_read(self, message_id: str) -> None:
        """Move the file of this message out of the inbox so it is not offered again."""
        done = self.inbox / "read"
        done.mkdir(exist_ok=True)
        for path in self.inbox.glob("*.txt"):
            if self._read(path).message_id == message_id:
                path.replace(done / path.name)

    def send(self, message: EmailMessage) -> bool:
        message_id = message["Message-ID"]
        if not message_id:
            raise ValueError("message needs a Message-ID so duplicates can be detected")
        with open(self.outbox / ATTEMPTS_LOG, "a", encoding="utf-8") as log:
            log.write(message_id + "\n")
            log.flush()
            os.fsync(log.fileno())
        path = self._path(message_id)
        if path.exists():
            return False
        atomic_write_bytes(path, message.as_bytes())
        return True
