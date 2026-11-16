"""Audio clean-up and two-pass loudness normalisation, as FFmpeg filter text.

Pass 1 measures the body's loudness (`loudnorm ... print_format=json`); pass 2 applies the
measured values so the result lands on the target in one linear step.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from ..errors import RetryableError

TARGET_LUFS = -14.0
TARGET_TP = -1.5
TARGET_LRA = 11.0


@dataclass(frozen=True)
class Measured:
    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float

    @property
    def silent(self) -> bool:
        """Silence measures as -inf (or near it); loudnorm refuses such values and there is nothing to level."""
        return not math.isfinite(self.input_i) or self.input_i < -70.0


def cleanup(noise_reduction_db: float) -> str:
    """High-pass below speech, then FFT denoise (strength in dB of noise reduction)."""
    return f"highpass=f=80,afftdn=nr={noise_reduction_db:g}"


def loudnorm_measure() -> str:
    return f"loudnorm=I={TARGET_LUFS:g}:TP={TARGET_TP:g}:LRA={TARGET_LRA:g}:print_format=json"


def loudnorm_apply(m: Measured) -> str:
    return (
        f"loudnorm=I={TARGET_LUFS:g}:TP={TARGET_TP:g}:LRA={TARGET_LRA:g}"
        f":measured_I={m.input_i}:measured_TP={m.input_tp}:measured_LRA={m.input_lra}"
        f":measured_thresh={m.input_thresh}:offset={m.target_offset}:linear=true:print_format=summary"
    )


def loudnorm_single_pass() -> str:
    """For intro and outro: short, steady clips, matched to the same target in one pass."""
    return f"loudnorm=I={TARGET_LUFS:g}:TP={TARGET_TP:g}:LRA={TARGET_LRA:g}"


def parse_measured(stderr: str) -> Measured:
    """Read the JSON block that loudnorm prints at the end of the first pass."""
    blocks = re.findall(r"\{[^{}]*\}", stderr, flags=re.S)
    for block in reversed(blocks):
        try:
            d = json.loads(block)
            return Measured(
                float(d["input_i"]), float(d["input_tp"]), float(d["input_lra"]),
                float(d["input_thresh"]), float(d["target_offset"]),
            )
        except (ValueError, KeyError):
            continue
    raise RetryableError("could not read the loudness measurement from FFmpeg's output")
