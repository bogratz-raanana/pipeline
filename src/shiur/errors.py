"""Exceptions with a meaning to the orchestrator."""


class ShiurError(Exception):
    """Base class for all pipeline errors."""


class RetryableError(ShiurError):
    """A temporary problem (network, locked phone, API hiccup). The step is retried with backoff."""


class DeviceGone(RetryableError):
    """The phone was unplugged (or is locked) so the step cannot go on. Waiting for the owner is not
    a failure: it is retried without using up the lesson's attempts, so a phone left at home
    overnight never halts anything.

    `done` and `total` (bytes) say how far a cut-off copy got, when known."""

    def __init__(self, message: str, done: int | None = None, total: int | None = None) -> None:
        super().__init__(message)
        self.done, self.total = done, total

    @property
    def percent(self) -> int | None:
        if self.done is None or not self.total:
            return None
        return max(0, min(99, int(100 * self.done / self.total)))  # never "100%" for an unfinished copy


class NetworkDown(RetryableError):
    """No connection at all (no DNS, refused, timed out): the PC is offline, not the service broken.
    Like DeviceGone it is waited out without using up the lesson's attempts, so a night without
    network never halts anything. An HTTP answer (5xx, 429) is NOT this: the server is reachable."""


class StillProcessing(RetryableError):
    """Work started elsewhere (a cloud transcription) is not finished yet. Like DeviceGone it is
    waited out without using up the lesson's attempts; the step is run again after `retry_in`
    seconds and picks the work up where it was."""

    def __init__(self, message: str, retry_in: float = 30.0) -> None:
        super().__init__(message)
        self.retry_in = retry_in


class PermanentError(ShiurError):
    """Retrying cannot help. The lesson is halted and shown as needing attention."""


class VideoNotFound(PermanentError):
    """The video is not on the channel (deleted by hand, or never finished uploading)."""


class UnresolvedAction(PermanentError):
    """An external effect was interrupted and cannot be checked automatically.

    Failing closed (halting the lesson) is deliberate: repeating a non-idempotent effect, such
    as sending an email, is worse than waiting for a person to look.
    """


class InstanceLocked(ShiurError):
    """Another shiur process is already working on this data folder."""


class QuotaExceeded(RetryableError):
    """A daily YouTube limit was reached (or would be). Retry after `retry_after` (epoch seconds,
    the next midnight Pacific time) when the limit resets."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AuthError(RetryableError):
    """The access token was refused. Get a fresh one and try again."""


class SignInExpired(PermanentError, AuthError):
    """Google no longer accepts the stored sign-in (`invalid_grant`): retrying cannot help, the
    owner must sign in again. Still an AuthError for callers that check for one, but the
    orchestrator sees a PermanentError first and halts with the message."""


class StateConflict(ShiurError):
    """The lesson was not in the state the caller expected, so nothing was changed."""


class InvalidTransition(ShiurError):
    """The requested state change is not allowed by the state machine."""
