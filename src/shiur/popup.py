"""Ask the owner, in a window, whether to transcribe the videos of this phone connection.

The question is asked in a separate process (see `popup_window`). Whatever goes wrong (no screen,
the window crashes, the answer is unreadable, it takes too long) the answer is "No": that is
the default, and a missing answer must never start a long job or block the pipeline.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from typing import Callable

log = logging.getLogger("shiur")


def ask_connection(
    ratio: float,
    timeout_s: float = 120.0,
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> bool:
    """True only if the owner pressed Yes. Never raises."""
    try:
        proc = runner(
            [sys.executable, "-m", "shiur.popup_window"],
            input=json.dumps({"timeout_s": timeout_s, "ratio": ratio}),
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout_s + 20, check=False,
        )
        if proc.returncode != 0:
            log.warning("transcription window failed (%s): %s", proc.returncode, (proc.stderr or "").strip()[-200:])
            return False
        answer = json.loads(proc.stdout)
        return isinstance(answer, dict) and answer.get("transcribe") is True
    except Exception as exc:  # noqa: BLE001 - the answer is "No" whatever happens
        log.warning("transcription window unavailable (%s: %s); counting it as No", type(exc).__name__, exc)
        return False
