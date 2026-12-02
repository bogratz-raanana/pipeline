"""Run the separate Shorts system as a command and read its answer (same way as the thumbnail system)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Sequence

from ..fsutil import atomic_write_text
from .contract import ShortsError, ShortsRequest, ShortsResult, validate_response


def prepare(request: ShortsRequest) -> tuple[Path, Path] | ShortsError:
    """Write request.json (and clear an old response.json). Returns (request path, response path)."""
    folder = Path(request.output_dir)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        request_path, response_path = folder / "request.json", folder / "response.json"
        response_path.unlink(missing_ok=True)  # never read an answer left by an earlier run
        atomic_write_text(request_path, request.to_json())
    except OSError as exc:
        return ShortsError(request.request_id, f"cannot prepare the request: {exc}")
    return request_path, response_path


class ExternalShortsProvider:
    """`command` is run with the path of request.json as its only extra argument. It must write
    response.json next to it. A timeout, a missing command, a non-zero exit, bad JSON and bad clips
    all come back as a ShortsError value; nothing here raises."""

    def __init__(self, command: Sequence[str], timeout_s: float = 1800.0) -> None:
        self.command = list(command)
        self.timeout_s = timeout_s

    def generate(self, request: ShortsRequest) -> ShortsResult | ShortsError:
        prepared = prepare(request)
        if isinstance(prepared, ShortsError):
            return prepared
        request_path, response_path = prepared
        try:
            proc = subprocess.run(
                [*self.command, str(request_path)],
                capture_output=True, text=True, errors="replace", timeout=self.timeout_s,
            )
        except subprocess.TimeoutExpired:
            return ShortsError(request.request_id, f"timed out after {self.timeout_s:.0f} s")
        except OSError as exc:
            return ShortsError(request.request_id, f"cannot run the Shorts command: {exc}")
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or [""]
            return ShortsError(request.request_id, f"the command failed (exit {proc.returncode}) {tail[0]}".strip())
        try:
            raw = json.loads(response_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return ShortsError(request.request_id, f"no readable response.json: {exc}")
        return validate_response(raw, request)
