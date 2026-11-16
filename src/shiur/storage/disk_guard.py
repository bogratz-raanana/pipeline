"""Keeps the PC from filling up. It only watches and pauses; it never deletes anything.

Two thresholds, both multiples of the largest file the pipeline expects to write:
free space below `pause_factor` x largest pauses the disk-heavy steps (ingest and rendering);
free space below `warn_factor` x largest only warns. Pausing is just "do not start those steps
now": a step that is already running finishes normally, so nothing is left half-written, and
work resumes by itself when space returns.
"""

from __future__ import annotations

import logging
import shutil
from enum import StrEnum
from pathlib import Path
from typing import Callable

from ..config import DiskConfig
from ..models import State

log = logging.getLogger("shiur")

# Steps that write a large file: copying a recording off the phone and rendering the edit.
HEAVY_STATES: frozenset[State] = frozenset({State.DISCOVERED, State.TRIM_PLANNED})


class DiskLevel(StrEnum):
    OK = "ok"
    WARN = "warn"
    PAUSE = "pause"


def classify_free_space(free_bytes: int, cfg: DiskConfig) -> DiskLevel:
    largest = cfg.largest_file_gb * 1e9
    if free_bytes < cfg.pause_factor * largest:
        return DiskLevel.PAUSE
    if free_bytes < cfg.warn_factor * largest:
        return DiskLevel.WARN
    return DiskLevel.OK


def disk_free_bytes(path: Path) -> int:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return shutil.disk_usage(probe).free


class DiskGuard:
    """Reads free space on the data folder's drive and reports the current level."""

    def __init__(
        self,
        path: Path,
        cfg: DiskConfig,
        free_bytes: Callable[[Path], int] = disk_free_bytes,
        on_change: Callable[[DiskLevel, int], None] | None = None,
    ) -> None:
        self.path = path
        self.cfg = cfg
        self._free_bytes = free_bytes
        self._on_change = on_change
        self._last: DiskLevel | None = None

    def check(self) -> DiskLevel:
        """Current level. An unreadable disk counts as OK: the guard must not stop the pipeline."""
        try:
            free = self._free_bytes(self.path)
        except OSError:
            log.exception("could not read free disk space")
            return self._last or DiskLevel.OK
        level = classify_free_space(free, self.cfg)
        if level != self._last:
            log.warning("disk level %s -> %s (%.1f GB free)", self._last, level, free / 1e9)
            if self._on_change is not None and (self._last is not None or level != DiskLevel.OK):
                self._on_change(level, free)
            self._last = level
        return level

    def blocked_states(self) -> frozenset[State]:
        return HEAVY_STATES if self.check() == DiskLevel.PAUSE else frozenset()

    def status_line(self) -> str:
        """One line for the digest and `shiur status`."""
        try:
            free = self._free_bytes(self.path)
        except OSError:
            return "Free disk space: unknown"
        level = classify_free_space(free, self.cfg)
        text = f"Free disk space: {free / 1e9:.1f} GB"
        if level == DiskLevel.WARN:
            return f"{text} (low, new work will pause soon)"
        if level == DiskLevel.PAUSE:
            return f"{text} (too low, ingest and rendering are paused)"
        return text
