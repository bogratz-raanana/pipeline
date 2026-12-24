"""Put together what the Shorts system needs to know about one finished lesson."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from ..config import Config
from ..db import Database
from ..errors import PermanentError
from ..models import Lesson
from .contract import Moment, ShortsRequest


def build_request(cfg: Config, db: Database, lesson: Lesson, catalog=None) -> ShortsRequest:
    """The request for `lesson`. The lesson must have been rendered (a finished video exists)."""
    from ..steps.real_steps import _main  # the same "main recording" rule as the pipeline

    work = cfg.work_dir / lesson.code
    final = work / "final.mp4"
    if not final.is_file():
        raise PermanentError(f"{lesson.code}: there is no finished video yet ({final})")
    meta_path = work / "metadata.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
    trim = lesson.data.get("trim") or {}
    intro = float(lesson.data.get("intro_duration", 0.0))
    cut_start = float(trim.get("start", 0.0))
    cut_end = float(trim.get("end", trim.get("duration", 0.0)))

    moments = []
    for s in meta.get("shorts", []):
        start, end = float(s["start"]), float(s["end"])
        moments.append(Moment(start, end, start - intro + cut_start, end - intro + cut_start,
                              str(s.get("title", "")), str(s.get("why_he", ""))))

    try:
        raw = str(_main(SimpleNamespace(db=db, cfg=cfg), lesson)[0])
    except PermanentError:
        raw = None
    transcript = work / "transcript.json"
    runs = int((lesson.data.get("shorts") or {}).get("runs", 0)) + 1
    outro = Path(cfg.shorts.outro_path).resolve() if cfg.shorts.outro_path else None
    names = getattr(catalog, "rabbis", {}) if catalog else {}
    series = getattr(catalog, "series", {}) if catalog else {}
    return ShortsRequest(
        request_id=f"{lesson.code}-shorts-{runs}",
        lesson_code=lesson.code,
        title=lesson.chosen_title or (meta.get("titles") or [None])[0],
        video_path=str(final),
        raw_video_path=raw,
        transcript_path=str(transcript) if transcript.is_file() else None,
        intro_seconds=intro,
        cut_start=cut_start,
        cut_end=cut_end,
        output_dir=str(work / "shorts"),
        moments=tuple(moments),
        rabbi=names.get(meta.get("rabbi_id") or ""),
        series=series[meta["series_id"]].name if meta.get("series_id") in series else None,
        outro_path=str(outro) if outro is not None and outro.is_file() else None,
    )
