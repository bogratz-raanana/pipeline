"""The closed list of rabbis, series and playlists the AI may choose from.

`catalog.json` is built once from the channel (Phase 14) and reviewed by the owner. Code, not the
AI, decides what is valid: an id that is not in the catalog never reaches YouTube.

    {"rabbis":    [{"id": "r1", "name": "..."}],
     "playlists": [{"id": "PL...", "name": "..."}],
     "series":    [{"id": "s1", "name": "...", "rabbi_id": "r1", "playlist_id": "PL..."}],
     "guest_playlist_id": "PL..."}     (optional: the playlist of visiting rabbis, who are not in "rabbis")
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..errors import PermanentError


@dataclass(frozen=True)
class Series:
    id: str
    name: str
    rabbi_id: str | None = None
    playlist_id: str | None = None


@dataclass(frozen=True)
class Catalog:
    rabbis: dict[str, str]
    playlists: dict[str, str]
    series: dict[str, Series]
    guest_playlist_id: str | None = None  # where the lessons of visiting rabbis (not in `rabbis`) go

    def describe(self) -> str:
        """The catalog as text for the prompt."""
        def block(title: str, rows: list[str]) -> str:
            return f"{title}:\n" + ("\n".join(rows) if rows else "(none)")

        guest = (
            [f"Playlist of guest rabbis (a rabbi who is not in the list above): {self.guest_playlist_id}"]
            if self.guest_playlist_id else []
        )
        return "\n\n".join(
            [
                block("Rabbis (id: name)", [f"{i}: {n}" for i, n in self.rabbis.items()]),
                block("Playlists (id: name)", [f"{i}: {n}" for i, n in self.playlists.items()]),
                block(
                    "Series (id: name; rabbi; playlist)",
                    [f"{s.id}: {s.name}; {s.rabbi_id or '-'}; {s.playlist_id or '-'}" for s in self.series.values()],
                ),
                *guest,
            ]
        )


def _rows(raw: dict, key: str) -> list[dict]:
    rows = raw.get(key, [])
    if not isinstance(rows, list) or not all(isinstance(r, dict) and r.get("id") and r.get("name") for r in rows):
        raise PermanentError(f"catalog: '{key}' must be a list of objects with an id and a name")
    return rows


def parse_catalog(raw: object) -> Catalog:
    if not isinstance(raw, dict):
        raise PermanentError("catalog: the file must hold a JSON object")
    rabbis = {r["id"]: r["name"] for r in _rows(raw, "rabbis")}
    playlists = {r["id"]: r["name"] for r in _rows(raw, "playlists")}
    if len(rabbis) != len(_rows(raw, "rabbis")) or len(playlists) != len(_rows(raw, "playlists")):
        raise PermanentError("catalog: duplicate id")
    series: dict[str, Series] = {}
    for r in _rows(raw, "series"):
        s = Series(r["id"], r["name"], r.get("rabbi_id"), r.get("playlist_id"))
        if s.id in series:
            raise PermanentError(f"catalog: duplicate series id {s.id}")
        if s.rabbi_id is not None and s.rabbi_id not in rabbis:
            raise PermanentError(f"catalog: series {s.id} names an unknown rabbi {s.rabbi_id}")
        if s.playlist_id is not None and s.playlist_id not in playlists:
            raise PermanentError(f"catalog: series {s.id} names an unknown playlist {s.playlist_id}")
        series[s.id] = s
    guest = raw.get("guest_playlist_id")
    if guest is not None and guest not in playlists:
        raise PermanentError(f"catalog: guest_playlist_id {guest!r} is not one of the playlists")
    return Catalog(rabbis, playlists, series, guest)


def load_catalog(path: Path) -> Catalog:
    try:
        return parse_catalog(json.loads(Path(path).read_text(encoding="utf-8")))
    except FileNotFoundError as e:
        raise PermanentError(f"catalog file not found: {path}") from e
    except json.JSONDecodeError as e:
        raise PermanentError(f"catalog file is not valid JSON: {e}") from e
