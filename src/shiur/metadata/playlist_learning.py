"""Work out the right playlist from the title the owner chose, and learn from every choice.

How it decides: every earlier choice (a title that went into a playlist), the playlists' own
names and the series names are "examples". The new title is compared with all of them by word
overlap (Hebrew prefixes and final letters normalised, rarer words count for more); the playlists
of the closest examples vote, closer ones counting more. A playlist is suggested only when the
evidence is strong and clearly ahead of the runner-up; otherwise nothing is suggested, and the
owner is asked, which is also how the next example gets learned.

It is deliberately plain and checkable: no AI, no network, and every suggestion comes with the
past titles that led to it. It never picks a playlist outside the closed list it is given.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Mapping, Sequence

_NIQQUD = re.compile("[֑-ׇ]")
_QUOTES = re.compile("[׳״\"'`‘’“”]")
_WORD = re.compile(r"[א-תa-zA-Z]+")
_FINALS = str.maketrans("ךםןףץ", "כמנפצ")
_PREFIXES = "והבלמשכ"
_STOP = {"של", "על", "את", "עם", "או", "גם", "מה", "זה", "זו", "זאת", "אל", "כי", "אם", "לא", "הרב", "שיעור", "בשיעור", "פרק"}

NAME_WEIGHT = 0.8  # a playlist's own name
SERIES_WEIGHT = 0.9  # a series that belongs to the playlist


def _words(text: str) -> list[str]:
    text = _QUOTES.sub("", _NIQQUD.sub("", text)).translate(_FINALS).lower()
    return [w for w in _WORD.findall(text) if w not in _STOP and len(w) >= 2]


def _strip_prefix(word: str) -> str:
    """Up to two prefix letters (so 'הברכות', 'וברכות' and 'ברכות' become the same word). The result
    is only used for matching, so an odd-looking root does no harm as long as it is consistent."""
    for _ in range(2):
        if word[0] in _PREFIXES and len(word) >= 4:
            word = word[1:]
    return word


def tokens(text: str) -> list[str]:
    """Normalised words: no vowel marks or quotes, final letters unified, one leading prefix letter
    (ה, ו, ב, ל, מ, ש, כ) removed from longer words, common filler words dropped."""
    return [_strip_prefix(w) for w in _words(text)]


def _features(text: str) -> Counter:
    """Whole words (weight 1) plus three-letter pieces of longer words (weight 0.5), which let
    related forms such as 'ברכות' and 'ברכה' share something (the pieces are cut from the word
    with its prefix letter still on, so the shared root 'ברכ' is kept)."""
    feats: Counter = Counter()
    for w in _words(text):
        feats[_strip_prefix(w)] += 1.0
        if len(w) >= 4:
            for i in range(len(w) - 2):
                feats["#" + w[i:i + 3]] += 0.5
    return feats


@dataclass(frozen=True)
class Prediction:
    playlist_id: str | None
    confidence: float  # 0..1; meaningful only with a playlist
    reason: str  # "ok" | "no_evidence" | "ambiguous" | "no_playlists"
    similar: tuple[tuple[str, str, float], ...] = ()  # (earlier title, its playlist id, similarity), closest first


def predict_playlist(
    title: str,
    history: Sequence[tuple[str, str]],
    playlists: Mapping[str, str],
    hints: Mapping[str, Sequence[str]] | None = None,
    *,
    k: int = 5,
    min_score: float = 0.3,
    min_margin: float = 0.3,
) -> Prediction:
    """`history`: (title, playlist id) pairs; `playlists`: id -> name (the closed list);
    `hints`: playlist id -> names of series that belong to it."""
    if not playlists:
        return Prediction(None, 0.0, "no_playlists")
    examples: list[tuple[str, str, float, str]] = []  # (text, playlist id, weight, shown as)
    for past_title, pid in history:
        if pid in playlists:  # a playlist that no longer exists is not a candidate
            examples.append((past_title, pid, 1.0, past_title))
    for pid, name in playlists.items():
        examples.append((name, pid, NAME_WEIGHT, name))
        for series in (hints or {}).get(pid, ()):
            examples.append((series, pid, SERIES_WEIGHT, series))

    feats = [_features(text) for text, *_ in examples]
    query = _features(title)
    if not query:
        return Prediction(None, 0.0, "no_evidence")
    n = len(feats)
    df: Counter = Counter(f for fs in feats for f in fs)
    idf = lambda f: math.log((n + 1) / (df.get(f, 0) + 1)) + 1.0  # noqa: E731 - tiny and local

    def vector(fs: Counter) -> dict[str, float]:
        return {f: c * idf(f) for f, c in fs.items()}

    def cosine(a: dict[str, float], b: dict[str, float]) -> float:
        dot = sum(v * b.get(f, 0.0) for f, v in a.items())
        norm = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
        return dot / norm if norm else 0.0

    q = vector(query)
    scored = sorted(
        ((cosine(q, vector(fs)), ex) for fs, ex in zip(feats, examples)), key=lambda p: p[0], reverse=True
    )
    scored = [(s, ex) for s, ex in scored if s > 0][:k]
    score: dict[str, float] = {}
    for s, (_text, pid, weight, _shown) in scored:
        score[pid] = score.get(pid, 0.0) + weight * s
    similar = tuple((shown, pid, round(s, 2)) for s, (_t, pid, _w, shown) in scored if _w == 1.0)[:3]
    if not score:
        return Prediction(None, 0.0, "no_evidence")
    ranked = sorted(score.items(), key=lambda kv: kv[1], reverse=True)
    best_id, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if best < min_score:
        return Prediction(None, 0.0, "no_evidence", similar)
    margin = (best - second) / best
    if margin < min_margin:
        return Prediction(None, 0.0, "ambiguous", similar)
    return Prediction(best_id, round(min(1.0, best) * margin, 2), "ok", similar)


@dataclass(frozen=True)
class Evaluation:
    total: int
    right: int  # suggested, and it was the playlist the owner chose
    wrong: int  # suggested, and it was not
    none: int  # no suggestion (the owner would have been asked)

    @property
    def precision(self) -> float:
        """Of the suggestions made, how many were right."""
        return self.right / (self.right + self.wrong) if self.right + self.wrong else 0.0


def evaluate(
    history: Sequence[tuple[str, str]],
    playlists: Mapping[str, str],
    hints: Mapping[str, Sequence[str]] | None = None,
) -> Evaluation:
    """Leave one out: for each earlier choice, guess it from all the others. Shows how much to trust
    the suggestions (and how often it stays silent) for THIS owner's titles."""
    right = wrong = none = 0
    for i, (title, playlist_id) in enumerate(history):
        guess = predict_playlist(title, [h for j, h in enumerate(history) if j != i], playlists, hints)
        if guess.playlist_id is None:
            none += 1
        elif guess.playlist_id == playlist_id:
            right += 1
        else:
            wrong += 1
    return Evaluation(len(history), right, wrong, none)
