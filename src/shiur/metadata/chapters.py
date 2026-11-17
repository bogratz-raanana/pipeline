"""Chapters: the AI works on the original recording's timeline; YouTube shows the final video's.

    final = intro_duration + raw - trim_start

YouTube turns a description into chapters only if the first one is at 00:00, there are at least
three, and each lasts at least ten seconds. This module enforces that, so a bad AI answer is
retried instead of publishing a broken chapter list.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from ..errors import RetryableError

MIN_CHAPTERS = 3
MIN_CHAPTER_S = 10.0
MAX_TITLE = 100


@dataclass(frozen=True)
class Chapter:
    start: float  # seconds on the FINAL video
    title: str


def to_final(raw_s: float, intro_duration: float, trim_start: float) -> float:
    return intro_duration + raw_s - trim_start


def format_timestamp(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def build_chapters(
    raw: Any,
    intro_duration: float,
    trim_start: float,
    trim_end: float,
    final_duration: float,
    intro_label: str = "פתיחה",
) -> list[Chapter]:
    """Turn the AI's `[{"raw_start_s", "title"}]` into valid final-timeline chapters or raise RetryableError."""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise RetryableError("chapters: not a list")
    picked: list[tuple[float, str]] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("title"), str):
            raise RetryableError("chapters: malformed item")
        t = item.get("raw_start_s")
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t < 0:
            raise RetryableError("chapters: bad time")
        title = " ".join(item["title"].split())
        if not title or len(title) > MAX_TITLE or "<" in title or ">" in title:
            raise RetryableError("chapters: bad title")
        if t >= trim_end:
            continue  # after the cut: no longer in the video
        picked.append((to_final(max(float(t), trim_start), intro_duration, trim_start), title))
    picked.sort(key=lambda p: p[0])

    chapters: list[Chapter] = []
    for start, title in picked:
        if final_duration - start < MIN_CHAPTER_S:
            continue  # past the end, or too short before it (YouTube would drop ALL chapters)
        if chapters and start - chapters[-1].start < MIN_CHAPTER_S:
            continue  # too close to the previous one: the earlier one wins
        chapters.append(Chapter(start, title))
    if intro_duration > 0 and (not chapters or chapters[0].start >= MIN_CHAPTER_S):
        chapters.insert(0, Chapter(0.0, intro_label))
        chapters = [chapters[0]] + [c for c in chapters[1:] if c.start - chapters[0].start >= MIN_CHAPTER_S]
    elif chapters:
        chapters[0] = Chapter(0.0, chapters[0].title)
    if len(chapters) < MIN_CHAPTERS:
        raise RetryableError(f"chapters: only {len(chapters)} usable, need {MIN_CHAPTERS}")
    return chapters


def chapters_text(chapters: Sequence[Chapter]) -> str:
    return "\n".join(f"{format_timestamp(c.start)} {c.title}" for c in chapters)
