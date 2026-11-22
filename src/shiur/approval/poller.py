"""Reads the owner's replies from the mailbox and sends back what was understood.

The service calls this once per cycle; it does its work at most every `every_s` seconds.

For each new email: `process_reply` records the outcome in one transaction (the same email is never
applied twice), then a confirmation or a question goes out in the same thread, then the email is
marked read. If the AI is down (RetryableError) the email stays unread and is tried again later,
and the owner is not asked anything because of our own outage. A crash between recording and
sending leaves the email unread; the next round sees it as already processed, rebuilds the answer
from the outcome stored with the reply, and sends it (once per Message-ID).
"""

from __future__ import annotations

import logging
from typing import Callable

from .. import faults
from ..context import Context
from ..errors import NetworkDown, RetryableError
from ..mail.compose import Addresses, compose_clarification, compose_confirmation
from .apply import ApplyResult, result_from_json
from .handler import find_lesson_code, process_reply
from .interpreter import ReplyInterpreter
from .policy import Envelope, PolicyConfig

log = logging.getLogger("shiur.replies")
MAX_FAILURES = 3


class ReplyPoller:
    def __init__(
        self,
        ctx: Context,
        interpreter: ReplyInterpreter,
        policy: PolicyConfig,
        addresses: Addresses,
        every_s: float = 30.0,
        on_result: Callable[[Envelope, ApplyResult], None] | None = None,
        quiet: Callable[[], bool] | None = None,
    ) -> None:
        self.ctx, self.interpreter, self.policy, self.addresses = ctx, interpreter, policy, addresses
        self.every_s = every_s
        self.on_result = on_result
        self.quiet = quiet  # Shabbat and Yom Tov: no emails go out, so replies wait unread in the mailbox
        self._last: float | None = None
        self._failed: dict[str, int] = {}  # message id -> failures; after MAX_FAILURES it is left alone
        self._offline = False  # the network is down and that was already logged

    def __call__(self) -> None:
        if self.quiet is not None and self.quiet():
            return
        now = self.ctx.clock()
        if self._last is not None and now - self._last < self.every_s:
            return
        self._last = now
        self.poll()

    def _offline_now(self, exc: NetworkDown) -> int:
        """The PC is offline: one warning per outage (the next round simply tries again)."""
        if not self._offline:
            log.warning("replies are not read until the network is back: %s", exc)
        self._offline = True
        return 0

    def poll(self) -> int:
        """Handle every new email once. Returns how many were handled."""
        handled = 0
        try:
            new = self.ctx.mailbox.fetch_new()
        except NetworkDown as exc:
            return self._offline_now(exc)
        self._offline = False
        for env in new:
            if self._failed.get(env.message_id, 0) >= MAX_FAILURES:
                continue  # it keeps failing: no more AI calls for it
            try:
                faults.set_current("REPLY")
                faults.crash_point("before_apply")
                result = process_reply(self.ctx, env, self.interpreter, self.policy)
                faults.crash_point("after_apply")  # recorded, nothing sent yet
                self._answer(env, result)
                faults.crash_point("after_send")  # sent, not yet marked read
            except NetworkDown as exc:  # went offline meanwhile: leave it unread, try later
                self._offline_now(exc)
                break
            except RetryableError as exc:  # AI or mail service unavailable: leave it unread, try later
                log.warning("reply %s not handled yet: %s", env.message_id, exc)
                break
            except Exception:  # noqa: BLE001 - one bad email must not stop the others or the service
                self._failed[env.message_id] = self._failed.get(env.message_id, 0) + 1
                log.exception("reply %s could not be handled (failure %d of %d)",
                              env.message_id, self._failed[env.message_id], MAX_FAILURES)
                continue
            self.ctx.mailbox.mark_read(env.message_id)
            handled += 1
            if self.on_result:
                self.on_result(env, result)
        return handled

    def _answer(self, env: Envelope, result: ApplyResult) -> None:
        if result.status == "duplicate":  # recorded before a crash: the answer may not have gone out
            stored = self.ctx.db.reply_result(env.message_id)
            if stored is None:
                return
            result = result_from_json(stored)
        if result.status not in ("applied", "clarify"):
            return  # ignored (not ours, not the owner): no email
        code = find_lesson_code(env.subject)
        lesson = self.ctx.db.get_lesson(code)
        offered = dict(lesson.data.get("offered", {}))
        thread = list(lesson.data.get("sent_message_ids", []))
        title = lesson.data.get("subject_title") or (offered.get("titles") or [""])[0]
        if result.status == "clarify":
            msg = compose_clarification(
                lesson.code, title, result.reasons, self.addresses, reply_message_id=env.message_id,
                thread_message_ids=thread, playlists=list(dict(offered.get("playlists", {})).values()),
                titles=list(offered.get("titles", ())),
            )
        else:
            msg = compose_confirmation(
                lesson.code, title, result, self.addresses, reply_message_id=env.message_id,
                thread_message_ids=thread, playlists=dict(offered.get("playlists", {})),
            )
        if not self.ctx.mailbox.has(msg["Message-ID"]):  # after a crash it may already have gone out
            self.ctx.mailbox.send(msg)
