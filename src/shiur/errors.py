"""Exceptions with a meaning to the orchestrator."""


class ShiurError(Exception):
    """Base class for all pipeline errors."""


class RetryableError(ShiurError):
    """A temporary problem (network, locked phone, API hiccup). The step is retried with backoff."""


class PermanentError(ShiurError):
    """Retrying cannot help. The lesson is halted and shown as needing attention."""


class UnresolvedAction(PermanentError):
    """An external effect was interrupted and cannot be checked automatically.

    Failing closed (halting the lesson) is deliberate: repeating a non-idempotent effect, such
    as sending an email, is worse than waiting for a person to look.
    """


class InstanceLocked(ShiurError):
    """Another shiur process is already working on this data folder."""


class StateConflict(ShiurError):
    """The lesson was not in the state the caller expected, so nothing was changed."""


class InvalidTransition(ShiurError):
    """The requested state change is not allowed by the state machine."""
