"""The edit decision list: what goes into the final video, as plain data.

    {"version": 1,
     "segments": [{"source": "A", "in": 120.0, "out": 3500.0}],
     "intro": "path", "outro": "path",
     "logos": [{"path": "...", "x": 0.02, "y": 0.02, "width": 0.12, "opacity": 0.9}]}

`x`, `y` and `width` are fractions of the frame. Times are seconds on the SOURCE recording.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..errors import PermanentError
from ..fsutil import atomic_write_text
from .trim_planner import TrimPlan

VERSION = 1


@dataclass(frozen=True)
class Segment:
    source: str
    start: float
    end: float


@dataclass(frozen=True)
class Logo:
    path: str
    x: float
    y: float
    width: float
    opacity: float = 1.0


@dataclass(frozen=True)
class Edl:
    segments: tuple[Segment, ...]
    intro: str | None = None
    outro: str | None = None
    logos: tuple[Logo, ...] = field(default_factory=tuple)

    @property
    def body_duration(self) -> float:
        return sum(s.end - s.start for s in self.segments)


def validate(edl: Edl) -> Edl:
    if not edl.segments:
        raise PermanentError("edl: no segments")
    for s in edl.segments:
        if not s.source or not (0 <= s.start < s.end):
            raise PermanentError(f"edl: bad segment {s}")
    for logo in edl.logos:
        if not (0 <= logo.x < 1 and 0 <= logo.y < 1 and 0 < logo.width <= 1 and 0 <= logo.opacity <= 1):
            raise PermanentError(f"edl: logo {logo.path} has positions outside 0..1")
    return edl


def edl_from_trim(
    plan: TrimPlan, source: str = "A", intro: str | None = None, outro: str | None = None, logos: tuple[Logo, ...] = ()
) -> Edl:
    return validate(Edl((Segment(source, plan.start, plan.end),), intro, outro, tuple(logos)))


def to_json(edl: Edl) -> str:
    return json.dumps(
        {
            "version": VERSION,
            "segments": [{"source": s.source, "in": s.start, "out": s.end} for s in edl.segments],
            "intro": edl.intro,
            "outro": edl.outro,
            "logos": [
                {"path": g.path, "x": g.x, "y": g.y, "width": g.width, "opacity": g.opacity} for g in edl.logos
            ],
        },
        indent=2,
    )


def from_json(text: str) -> Edl:
    try:
        raw: Any = json.loads(text)
        if raw["version"] != VERSION:
            raise PermanentError(f"edl: unsupported version {raw['version']}")
        return validate(
            Edl(
                tuple(Segment(s["source"], float(s["in"]), float(s["out"])) for s in raw["segments"]),
                raw.get("intro"),
                raw.get("outro"),
                tuple(
                    Logo(g["path"], float(g["x"]), float(g["y"]), float(g["width"]), float(g.get("opacity", 1.0)))
                    for g in raw.get("logos", [])
                ),
            )
        )
    except (ValueError, KeyError, TypeError) as e:
        raise PermanentError(f"edl: unreadable ({e})") from e


def write_edl(path: Path, edl: Edl) -> None:
    atomic_write_text(path, to_json(validate(edl)))


def read_edl(path: Path) -> Edl:
    return from_json(Path(path).read_text(encoding="utf-8"))
