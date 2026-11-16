"""A simulated YouTube for testing the client without an account.

It behaves like the documented service in the ways that matter to the client:
  * resumable upload sessions that answer 308 ("resume incomplete") with a Range header, report
    their progress on a status check, return the original result once complete, and can expire;
  * updates that DELETE any writable field they leave out, and refuse read-only fields;
  * the uploads playlist, paged, newest first; playlist membership filtering;
  * quota and error answers in Google's JSON error shape.
Failures are injected per request, optionally AFTER the server handled it (a lost answer).
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse

from shiur.errors import RetryableError
from shiur.youtube.http import Response

READ_ONLY_STATUS = {"uploadStatus", "failureReason", "rejectionReason", "madeForKids"}
READ_ONLY_SNIPPET = {"publishedAt", "channelId", "channelTitle", "thumbnails", "liveBroadcastContent", "localized"}


def error(status: int, reason: str, message: str = "") -> Response:
    body = {"error": {"code": status, "message": message or reason, "errors": [{"reason": reason}]}}
    return Response(status, {}, json.dumps(body).encode())


def ok(data: Any, status: int = 200, headers: Mapping[str, str] | None = None) -> Response:
    return Response(status, dict(headers or {}), json.dumps(data).encode())


class FakeYouTube:
    def __init__(self, page_size: int = 50) -> None:
        self.videos: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.playlists: dict[str, list[str]] = {}
        self.thumbnails: dict[str, tuple[str, bytes]] = {}
        self.calls: list[tuple[str, str, dict, bytes | None]] = []
        self.injections: list[list] = []
        self.page_size = page_size
        self.uploads_playlist = "UU-uploads"

    # ------------------------------------------------------------ test controls

    def inject(self, matches: Callable[[str, str, dict, bytes | None], bool], result: Any, *, after: bool = False) -> None:
        """Answer the next matching request with `result` (a Response, or an exception to raise).
        With after=True the server first handles the request normally, then the answer is lost."""
        self.injections.append([matches, result, after])

    def add_video(self, title: str, privacy: str = "private") -> str:
        video_id = f"vid{len(self.videos) + 1}"
        self.videos[video_id] = {
            "snippet": {"title": title, "description": "", "categoryId": "27", "tags": ["lesson"], "defaultLanguage": "he",
                        "channelId": "UC1", "channelTitle": "Channel", "publishedAt": "2026-11-14T10:00:00Z",
                        "thumbnails": {}, "liveBroadcastContent": "none", "localized": {}},
            "status": {"privacyStatus": privacy, "uploadStatus": "processed", "embeddable": True, "license": "youtube",
                       "publicStatsViewable": True, "selfDeclaredMadeForKids": False, "madeForKids": False},
        }
        return video_id

    def requests(self, method: str, fragment: str) -> list[tuple[str, str, dict, bytes | None]]:
        return [c for c in self.calls if c[0] == method and fragment in c[1]]

    # ------------------------------------------------------------ Transport

    def request(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float = 60.0) -> Response:
        lowered = {k.lower(): v for k, v in headers.items()}
        self.calls.append((method, url, lowered, body))
        for injection in list(self.injections):
            matches, result, after = injection
            if matches(method, url, lowered, body):
                self.injections.remove(injection)
                if after:
                    self._handle(method, url, lowered, body)
                if isinstance(result, Exception):
                    raise result
                return result
        return self._handle(method, url, lowered, body)

    # ------------------------------------------------------------ the service

    def _handle(self, method: str, url: str, headers: dict, body: bytes | None) -> Response:
        parsed = urlparse(url)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        path = parsed.path
        if not headers.get("authorization", "").startswith("Bearer "):
            return error(401, "authError")
        if path == "/upload/youtube/v3/videos" and method == "POST":
            return self._initiate(headers, body)
        if path.startswith("/session/") and method == "PUT":
            return self._session(f"https://upload.example{path}", headers, body)
        if path == "/youtube/v3/channels" and method == "GET":
            return ok({"items": [{"contentDetails": {"relatedPlaylists": {"uploads": self.uploads_playlist}}}]})
        if path == "/youtube/v3/playlistItems":
            return self._playlist_items(method, query, body)
        if path == "/youtube/v3/videos":
            return self._videos(method, query, body)
        if path == "/upload/youtube/v3/thumbnails/set" and method == "POST":
            self.thumbnails[query["videoId"]] = (headers.get("content-type", ""), body or b"")
            return ok({"items": []})
        return error(404, "notFound", f"no route for {method} {path}")

    def _initiate(self, headers: dict, body: bytes | None) -> Response:
        meta = json.loads(body or b"{}")
        url = f"https://upload.example/session/{len(self.sessions) + 1}"
        self.sessions[url] = {"size": int(headers["x-upload-content-length"]), "data": bytearray(), "meta": meta,
                              "video": None, "expired": False}
        return Response(200, {"location": url}, b"")

    def _resource(self, video_id: str) -> dict:
        return {"id": video_id, **copy.deepcopy(self.videos[video_id])}

    def _session(self, url: str, headers: dict, body: bytes | None) -> Response:
        session = self.sessions.get(url)
        if session is None or session["expired"]:
            return error(404, "notFound")
        content_range = headers["content-range"]
        if content_range.startswith("bytes */"):
            if session["video"]:
                return ok(self._resource(session["video"]))
            return self._progress(session)
        start, end, total = map(int, re.match(r"bytes (\d+)-(\d+)/(\d+)", content_range).groups())
        if start != len(session["data"]):
            return self._progress(session)
        session["data"] += body or b""
        if len(session["data"]) == total:
            video_id = self.add_video(session["meta"]["snippet"]["title"], session["meta"]["status"]["privacyStatus"])
            self.videos[video_id]["snippet"].update(description=session["meta"]["snippet"].get("description", ""))
            session["video"] = video_id
            return ok(self._resource(video_id))
        return self._progress(session)

    @staticmethod
    def _progress(session: dict) -> Response:
        headers = {"range": f"bytes=0-{len(session['data']) - 1}"} if session["data"] else {}
        return Response(308, headers, b"")

    def _videos(self, method: str, query: dict, body: bytes | None) -> Response:
        if method == "GET":
            video = self.videos.get(query["id"])
            if video is None:
                return ok({"items": []})
            part = query["part"]
            return ok({"items": [{"id": query["id"], part: copy.deepcopy(video[part])}]})
        data = json.loads(body or b"{}")
        video = self.videos.get(data.get("id"))
        part = query["part"]
        if video is None:
            return error(404, "videoNotFound")
        sent = data.get(part, {})
        forbidden = READ_ONLY_STATUS if part == "status" else READ_ONLY_SNIPPET
        if forbidden & set(sent):
            return error(400, "invalidValue", f"read-only fields sent: {sorted(forbidden & set(sent))}")
        if part == "snippet" and not {"title", "categoryId"} <= set(sent):
            return error(400, "missingRequiredParameter", "title and categoryId are required")
        read_only_kept = {k: v for k, v in video[part].items() if k in forbidden}
        video[part] = {**read_only_kept, **sent}  # fields left out of an update are DELETED
        return ok(self._resource(data["id"]))

    def _playlist_items(self, method: str, query: dict, body: bytes | None) -> Response:
        if method == "POST":
            snippet = json.loads(body)["snippet"]
            self.playlists.setdefault(snippet["playlistId"], []).append(snippet["resourceId"]["videoId"])
            return ok({"id": "item"})
        playlist = query["playlistId"]
        if playlist == self.uploads_playlist:
            ids = list(reversed(list(self.videos)))  # newest first
            start = int(query.get("pageToken", 0))
            page = ids[start : start + self.page_size]
            items = [{"snippet": {"title": self.videos[i]["snippet"]["title"], "resourceId": {"videoId": i}}} for i in page]
            nxt = start + self.page_size
            return ok({"items": items, **({"nextPageToken": str(nxt)} if nxt < len(ids) else {})})
        members = self.playlists.get(playlist, [])
        wanted = query.get("videoId")
        return ok({"items": [{"id": "x"} for m in members if wanted in (None, m)]})


def network_failure(text: str = "connection reset") -> RetryableError:
    return RetryableError(f"network problem: {text}")
