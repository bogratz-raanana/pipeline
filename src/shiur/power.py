"""Keep Windows from sleeping while there is work. A no-op on other systems."""

from __future__ import annotations

import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


class KeepAwake:
    """Call `set(True)` while work is queued and `set(False)` when idle. Must be called from one
    thread: the flag belongs to the calling thread, and Windows clears it if that thread ends."""

    def __init__(self) -> None:
        self._on = False

    def set(self, busy: bool) -> None:
        if busy == self._on:
            return
        self._on = busy
        if sys.platform != "win32":
            return
        import ctypes

        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if busy else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)

    @property
    def active(self) -> bool:
        return self._on
