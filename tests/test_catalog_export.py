"""Reading the channel's playlists and titles, against a simulated YouTube."""

import json
import urllib.parse

import pytest

from shiur.errors import PermanentError
from shiur.youtube.catalog_export import catalog_json, fetch_playlists, fetch_titles
from shiur.youtube.http import Response


def reply(body, status=200):
    return Response(status, {}, json.dumps(body).encode())


class Channel:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        parts = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(parts.query))
        if parts.path.endswith("/playlists"):
            if q.get("pageToken") == "p2":
                return reply({"items": [{"id": "PL3", "snippet": {"title": "הלכה"}}]})
            return reply({"items": [{"id": "PL1", "snippet": {"title": "גמרא"}}, {"id": "PL2", "snippet": {"title": "פרשת שבוע"}}],
                          "nextPageToken": "p2"})
        items = {"PL1": ["ברכות דף ב", "Private video"], "PL2": ["פרשת בשלח"], "PL3": ["Deleted video", "הלכות שבת א"]}
        return reply({"items": [{"snippet": {"title": t}} for t in items[q["playlistId"]]]})


def test_playlists_are_followed_across_pages():
    assert fetch_playlists(Channel()) == {"PL1": "גמרא", "PL2": "פרשת שבוע", "PL3": "הלכה"}


def test_titles_skip_private_and_deleted_videos():
    get = Channel()
    rows = fetch_titles(get, fetch_playlists(get))
    assert rows == [("ברכות דף ב", "PL1"), ("פרשת בשלח", "PL2"), ("הלכות שבת א", "PL3")]


def test_an_error_from_youtube_is_reported_not_swallowed():
    with pytest.raises(PermanentError, match="403"):
        fetch_playlists(lambda url: reply({"error": {}}, status=403))


def test_the_catalog_keeps_what_was_written_by_hand():
    old = {"rabbis": [{"id": "r1", "name": "הרב כהן"}], "series": [{"id": "s1", "name": "ברכות", "rabbi_id": "r1", "playlist_id": "PL1"}],
           "playlists": [{"id": "OLD", "name": "ישן"}]}
    new = json.loads(catalog_json({"PL1": "גמרא"}, old))
    assert new["rabbis"] == old["rabbis"] and new["series"] == old["series"]
    assert new["playlists"] == [{"id": "PL1", "name": "גמרא"}]  # playlists always come from the channel
