"""Windows toasts and the daily or weekly digest email."""

from __future__ import annotations

import datetime as dt
import logging
import sys
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from .context import Context
from .mail.compose import Addresses, _env
from .models import State

log = logging.getLogger("shiur")


def toast(title: str, body: str) -> bool:
    """Show a Windows toast. Never raises; returns False if none could be shown."""
    if sys.platform != "win32":
        log.info("toast (not shown, not Windows): %s - %s", title, body)
        return False
    try:
        from winotify import Notification

        Notification(app_id="Shiur Pipeline", title=title, msg=body).show()
        return True
    except Exception:  # noqa: BLE001 - a missing toast must never stop the pipeline
        log.exception("could not show toast: %s", title)
        return False


def disk_line_he(free_bytes: int | None) -> str:
    if free_bytes is None:
        return "מקום פנוי בדיסק: לא ידוע."
    return f"מקום פנוי בדיסק: {free_bytes / 1e9:.1f} ג״ב."


def build_digest(ctx: Context, kind: str, addresses: Addresses, free_bytes: int | None) -> EmailMessage:
    """A Hebrew summary. `kind` is "daily" or "weekly"."""
    if kind not in ("daily", "weekly"):
        raise ValueError(f"unknown digest kind: {kind}")
    db = ctx.db
    lessons = db.list_lessons()
    awaiting = [x.code for x in lessons if x.state == State.AWAITING_REPLY and x.status == "active"]
    failed = [x.code for x in lessons if x.status == "needs_attention"]
    rejected = [x.code for x in lessons if x.state == State.REJECTED]
    safe = [
        x.code
        for x in lessons
        if db.latest_artifact(x.id, "raw") is not None  # copied and hash-verified (copy_verified)
    ]
    body = _env.get_template("digest.txt.j2").render(
        kind=kind,
        awaiting=awaiting,
        failed=failed,
        rejected=rejected,
        safe_to_clear=safe,
        disk_line=disk_line_he(free_bytes),
    )
    today = dt.datetime.fromtimestamp(ctx.clock(), tz=dt.timezone.utc).date().isoformat()
    msg = EmailMessage()
    msg["Message-ID"] = f"<digest-{kind}-{today}@{addresses.message_id_domain}>"
    msg["Subject"] = "סיכום שבועי - שיעורים" if kind == "weekly" else "סיכום יומי - שיעורים"
    msg["From"] = addresses.sender
    msg["To"] = addresses.to
    msg.set_content(body)
    return msg


def send_digest(ctx: Context, kind: str, addresses: Addresses, free_bytes: int | None = None) -> bool:
    """Send once per kind per day (the Message-ID is deterministic). False if already sent."""
    return ctx.mailbox.send(build_digest(ctx, kind, addresses, free_bytes))


class DigestSchedule:
    """Sends the summary email once a day after `cfg.hour` (the weekly one on its weekday instead).
    Called every service cycle; it remembers the last day it sent each kind, so a restart does not
    repeat it, and a repeat would anyway carry the same Message-ID."""

    def __init__(self, ctx: Context, cfg, addresses: Addresses, timezone: str, quiet=None, free_bytes=None) -> None:
        self.ctx, self.cfg, self.addresses = ctx, cfg, addresses
        self.tz = ZoneInfo(timezone)
        self.quiet, self.free_bytes = quiet, free_bytes

    def __call__(self) -> None:
        if not self.cfg.enabled or (self.quiet is not None and self.quiet()):
            return
        now = dt.datetime.fromtimestamp(self.ctx.clock(), tz=self.tz)
        if now.hour < self.cfg.hour:
            return
        kind = "weekly" if now.weekday() == self.cfg.weekly_weekday else "daily"
        key, today = f"digest:{kind}:last", now.date().isoformat()
        if self.ctx.db.meta_get(key) == today:
            return
        free = self.free_bytes() if self.free_bytes else None
        send_digest(self.ctx, kind, self.addresses, free)
        self.ctx.db.meta_set(key, today)
