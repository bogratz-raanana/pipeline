"""Read the channel's playlists and past video titles (read-only) to start `catalog.json` and to teach the
playlist guesser (`shiur learn`). Costs about one quota unit per 50 items."""

from __future__ import annotations

import json
import urllib.parse
from typing import Callable

from ..errors import PermanentError
from .http import Response

API = "https://www.googleapis.com/youtube/v3"
MAX_PAGES = 40  # 2,000 items per list: far more than a channel's playlists


def _pages(get: Callable[[str], Response], path: str, params: dict[str, str]) -> list[dict]:
    items: list[dict] = []
    token = ""
    for _ in range(MAX_PAGES):
        query = {**params, "maxResults": "50", **({"pageToken": token} if token else {})}
        response = get(f"{API}/{path}?{urllib.parse.urlencode(query)}")
        if response.status != 200:
            raise PermanentError(f"YouTube answered {response.status} for {path}: {response.body[:200]!r}")
        body = response.json()
        items.extend(body.get("items", []))
        token = body.get("nextPageToken", "")
        if not token:
            break
    return items


def fetch_playlists(get: Callable[[str], Response]) -> dict[str, str]:
    """playlist id -> title, for the signed-in channel."""
    return {i["id"]: i["snippet"]["title"] for i in _pages(get, "playlists", {"part": "snippet", "mine": "true"})}


def fetch_titles(get: Callable[[str], Response], playlists: dict[str, str]) -> list[tuple[str, str]]:
    """(video title, playlist id) for every video in the given playlists. Private and deleted ones are skipped."""
    rows: list[tuple[str, str]] = []
    for playlist_id in playlists:
        for item in _pages(get, "playlistItems", {"part": "snippet", "playlistId": playlist_id}):
            title = str(item["snippet"].get("title", "")).strip()
            if title and title not in ("Private video", "Deleted video"):
                rows.append((title, playlist_id))
    return rows


def catalog_json(playlists: dict[str, str], existing: dict | None = None) -> str:
    """A catalog with the channel's playlists. Rabbis and series already written by hand are kept."""
    base = existing or {"rabbis": [], "series": []}
    return json.dumps(
        {"rabbis": base.get("rabbis", []), "playlists": [{"id": i, "name": n} for i, n in playlists.items()],
         "series": base.get("series", [])},
        ensure_ascii=False, indent=2,
    )
