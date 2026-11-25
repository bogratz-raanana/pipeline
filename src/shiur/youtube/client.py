"""The real YouTube adapter. It implements `ports.VideoHost` over the REST API.

Rules it keeps, each tested against a simulated server:
  * every upload says `privacyStatus: private` in the creating request, and the result is checked;
  * an upload is resumable: the session URL is stored BEFORE any bytes are sent, and a restart asks
    YouTube how far it got instead of starting over;
  * before starting a new upload the channel is searched for an earlier one of the same lesson, so
    a crash can never produce a second copy;
  * updates are read-modify-write: YouTube deletes any writable field an update leaves out, so
    changing the privacy never loses, say, the license or the made-for-kids setting;
  * every call is counted against our own copy of YouTube's daily limits before it is sent.

Written from the documentation (checked 2026-11-11). It has NOT yet talked to the real service.
"""

from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Mapping, Protocol

from ..db import Database
from ..errors import AuthError, PermanentError, QuotaExceeded, RetryableError, VideoNotFound
from ..thumbnail.contract import MAX_BYTES, image_info
from .http import Response, Transport
from .quota import QuotaLedger, next_pacific_midnight

API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
CHUNK_UNIT = 256 * 1024  # resumable chunks must be multiples of this (except the last)
MAX_TITLE = 100
MAX_DESCRIPTION_BYTES = 5000
PRIVACY_VALUES = ("private", "public", "unlisted")

_QUOTA_REASONS = {"quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded", "uploadLimitExceeded", "userRateLimitExceeded"}
# Limits that only reset with the day: whatever 4xx status they come with, wait for the reset.
_DAILY_REASONS = {"quotaExceeded", "dailyLimitExceeded", "uploadLimitExceeded"}
# Fields YouTube returns but refuses to accept back in an update.
_READ_ONLY_STATUS = {"uploadStatus", "failureReason", "rejectionReason", "madeForKids"}
_READ_ONLY_SNIPPET = {"publishedAt", "channelId", "channelTitle", "thumbnails", "liveBroadcastContent", "localized"}


class TokenProvider(Protocol):
    def access_token(self) -> str: ...


class StaticToken:
    def __init__(self, token: str) -> None:
        self._token = token

    def access_token(self) -> str:
        return self._token


class UploadSessions(Protocol):
    def get(self, lesson_code: str) -> str | None: ...

    def set(self, lesson_code: str, url: str) -> None: ...

    def clear(self, lesson_code: str) -> None: ...


class DbUploadSessions:
    """Remembers the resumable-upload URL in the state database, so it survives a restart."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, lesson_code: str) -> str | None:
        return self.db.meta_get(f"upload_session:{lesson_code}")

    def set(self, lesson_code: str, url: str) -> None:
        self.db.meta_set(f"upload_session:{lesson_code}", url)

    def clear(self, lesson_code: str) -> None:
        self.db.meta_delete(f"upload_session:{lesson_code}")


def validate_title(title: str) -> str:
    title = title.strip()
    if not 1 <= len(title) <= MAX_TITLE or "<" in title or ">" in title:
        raise PermanentError(f"invalid title (1 to {MAX_TITLE} characters, no < or >)")
    return title


def validate_description(text: str) -> str:
    if len(text.encode("utf-8")) > MAX_DESCRIPTION_BYTES or "<" in text or ">" in text:
        raise PermanentError(f"invalid description (up to {MAX_DESCRIPTION_BYTES} bytes, no < or >)")
    return text


class YouTubeClient:
    def __init__(
        self,
        transport: Transport,
        tokens: TokenProvider,
        ledger: QuotaLedger,
        sessions: UploadSessions,
        *,
        chunk_size: int = 8 * 1024 * 1024,
        category_id: str = "27",  # Education
        timeout: float = 60.0,
    ) -> None:
        if chunk_size <= 0 or chunk_size % CHUNK_UNIT:
            raise ValueError("chunk_size must be a multiple of 256 KiB")
        self.transport, self.tokens, self.ledger, self.sessions = transport, tokens, ledger, sessions
        self.chunk_size, self.category_id, self.timeout = chunk_size, category_id, timeout
        self._uploads_playlist: str | None = None

    # ------------------------------------------------------------------ plumbing

    def _raise_for(self, response: Response) -> None:
        reason, message = "", ""
        try:
            error = response.json().get("error", {})
            message = str(error.get("message", ""))
            reason = str((error.get("errors") or [{}])[0].get("reason", ""))
        except (ValueError, AttributeError, TypeError):
            pass
        status = response.status
        if status == 401:
            raise AuthError("the access token was refused")
        if (status == 403 and reason in _QUOTA_REASONS) or (400 <= status < 500 and reason in _DAILY_REASONS):
            raise QuotaExceeded(f"YouTube says: {reason}", retry_after=next_pacific_midnight(self.ledger.clock()))
        if status in (408, 429) or status >= 500:
            raise RetryableError(f"YouTube answered {status} {reason or message}".strip())
        raise PermanentError(f"YouTube refused the request ({status} {reason or message})".strip())

    def _request(
        self,
        method_name: str | None,
        http_method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        json_body: object | None = None,
        expect: tuple[int, ...] = (200,),
    ) -> Response:
        if method_name:
            self.ledger.reserve(method_name)  # counted BEFORE sending, so a failure is counted too
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        for attempt in range(2):
            sent = {"Authorization": f"Bearer {self.tokens.access_token()}", **(headers or {})}
            if json_body is not None:
                sent.setdefault("Content-Type", "application/json; charset=UTF-8")
            response = self.transport.request(http_method, url, sent, body, self.timeout)
            invalidate = getattr(self.tokens, "invalidate", None)
            if response.status != 401 or attempt or invalidate is None:
                break
            invalidate()  # the cached token was refused (revoked or expired early): get a new one once
        if response.status not in expect:
            self._raise_for(response)
        return response

    def _get(self, method_name: str, resource: str, **params: str) -> dict:
        url = f"{API}/{resource}?{urllib.parse.urlencode(params)}"
        return self._request(method_name, "GET", url).json()

    def _video(self, video_id: str, part: str) -> dict:
        items = self._get("videos.list", "videos", part=part, id=video_id).get("items", [])
        if not items:
            raise VideoNotFound(f"video {video_id} not found")
        return items[0]

    # ------------------------------------------------------------------ finding and reading

    def _uploads_playlist_id(self) -> str:
        if self._uploads_playlist is None:
            items = self._get("channels.list", "channels", part="contentDetails", mine="true").get("items", [])
            if not items:
                raise PermanentError("no channel found for this account")
            self._uploads_playlist = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        return self._uploads_playlist

    def find_by_code(self, lesson_code: str) -> str | None:
        """An earlier upload of this lesson. Its private working title starts with [CODE].

        YouTube lists a video as soon as an upload starts, so a stored upload session means the file may
        be only partly there: then nothing counts as finished, and `upload_private` resumes the session."""
        if self.sessions.get(lesson_code):
            return None
        playlist, token = self._uploads_playlist_id(), None
        for _page in range(10):  # up to 500 recent uploads
            params = {"part": "snippet", "playlistId": playlist, "maxResults": "50"}
            if token:
                params["pageToken"] = token
            data = self._get("playlistItems.list", "playlistItems", **params)
            for item in data.get("items", []):
                if str(item["snippet"].get("title", "")).startswith(f"[{lesson_code}]"):
                    return item["snippet"]["resourceId"]["videoId"]
            token = data.get("nextPageToken")
            if not token:
                break
        return None

    def privacy(self, video_id: str) -> str:
        return self._video(video_id, "status")["status"]["privacyStatus"]

    # ------------------------------------------------------------------ upload

    def upload_private(self, lesson_code: str, path: Path) -> str:
        path = Path(path)
        size = path.stat().st_size
        if size == 0:
            raise PermanentError("the file to upload is empty")

        session = self.sessions.get(lesson_code)
        offset = 0
        if session:
            kind, value = self._upload_status(session, size)
            if kind == "done":
                self.sessions.clear(lesson_code)
                return self._finish(value)
            if kind == "resume":
                offset = value
            else:  # the session expired
                self.sessions.clear(lesson_code)
                session = None
        if session is None:
            existing = self.find_by_code(lesson_code)  # a finished upload we lost track of
            if existing:
                return existing
            session = self._initiate(lesson_code, size)
            self.sessions.set(lesson_code, session)
        return self._send(lesson_code, session, path, size, offset)

    def _initiate(self, lesson_code: str, size: int) -> str:
        metadata = {
            "snippet": {"title": f"[{lesson_code}] working title", "description": "", "categoryId": self.category_id},
            # Explicit, always: when the field is missing YouTube now defaults to PUBLIC.
            "status": {"privacyStatus": "private", "selfDeclaredMadeForKids": False},
        }
        response = self._request(
            "videos.insert",
            "POST",
            f"{UPLOAD}/videos?uploadType=resumable&part=snippet,status",
            headers={"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/*"},
            json_body=metadata,
        )
        location = response.headers.get("location")
        if not location:
            raise PermanentError("YouTube did not return an upload session URL")
        return location

    def _upload_status(self, session: str, size: int) -> tuple[str, object]:
        """("done", video resource) | ("resume", next offset) | ("expired", None)."""
        response = self._request(
            None, "PUT", session,
            headers={"Content-Length": "0", "Content-Range": f"bytes */{size}"},
            expect=(200, 201, 308, 404, 410),
        )
        if response.status in (200, 201):
            return "done", response.json()
        if response.status in (404, 410):
            return "expired", None
        return "resume", self._next_offset(response)

    @staticmethod
    def _next_offset(response: Response) -> int:
        received = response.headers.get("range")  # "bytes=0-1048575"; absent means nothing yet
        return int(received.rsplit("-", 1)[1]) + 1 if received else 0

    def _send(self, lesson_code: str, session: str, path: Path, size: int, offset: int) -> str:
        with open(path, "rb") as source:
            while offset < size:
                source.seek(offset)
                chunk = source.read(min(self.chunk_size, size - offset))
                response = self._request(
                    None, "PUT", session,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{offset + len(chunk) - 1}/{size}",
                        "Content-Type": "video/*",
                    },
                    body=chunk,
                    expect=(200, 201, 308, 404, 410),
                )
                if response.status in (404, 410):
                    self.sessions.clear(lesson_code)
                    raise RetryableError("the upload session expired; it will restart")
                if response.status in (200, 201):
                    self.sessions.clear(lesson_code)
                    return self._finish(response.json())
                reached = self._next_offset(response)
                if reached <= offset:
                    raise RetryableError("YouTube did not accept the chunk; will resume from its position")
                offset = reached
        raise RetryableError("all bytes were sent but YouTube did not confirm; will check status")

    def _finish(self, video: Mapping) -> str:
        video_id = str(video["id"])
        if (video.get("status") or {}).get("privacyStatus", "private") != "private":
            self.set_privacy(video_id, "private")  # never leave a fresh upload exposed
        return video_id

    # ------------------------------------------------------------------ changing a video

    def set_privacy(self, video_id: str, privacy: str) -> None:
        if privacy not in PRIVACY_VALUES:
            raise ValueError(f"privacy must be one of {PRIVACY_VALUES}")
        status = dict(self._video(video_id, "status")["status"])
        if status.get("privacyStatus") == privacy:
            return
        merged = {k: v for k, v in status.items() if k not in _READ_ONLY_STATUS}
        merged["privacyStatus"] = privacy
        if privacy != "private":
            merged.pop("publishAt", None)  # a schedule only makes sense while private
        self._request("videos.update", "PUT", f"{API}/videos?part=status", json_body={"id": video_id, "status": merged})

    def update_metadata(self, video_id: str, title: str, description: str) -> None:
        title, description = validate_title(title), validate_description(description)
        snippet = dict(self._video(video_id, "snippet")["snippet"])
        merged = {k: v for k, v in snippet.items() if k not in _READ_ONLY_SNIPPET}
        if merged.get("title") == title and merged.get("description") == description:
            return
        merged.update(title=title, description=description)
        merged.setdefault("categoryId", self.category_id)
        self._request("videos.update", "PUT", f"{API}/videos?part=snippet", json_body={"id": video_id, "snippet": merged})

    def add_to_playlist(self, video_id: str, playlist_id: str) -> bool:
        """True if added, False if it was already there (so a repeat never duplicates)."""
        present = self._get("playlistItems.list", "playlistItems", part="id", playlistId=playlist_id, videoId=video_id)
        if present.get("items"):
            return False
        body = {"snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}}
        self._request("playlistItems.insert", "POST", f"{API}/playlistItems?part=snippet", json_body=body)
        return True

    def set_thumbnail(self, video_id: str, image: Path) -> None:
        image = Path(image)
        size = image.stat().st_size
        if size > MAX_BYTES:
            raise PermanentError(f"thumbnail too large ({size} bytes)")
        try:
            kind, _w, _h = image_info(image)
        except ValueError as exc:
            raise PermanentError(str(exc)) from exc
        self._request(
            "thumbnails.set", "POST",
            f"{UPLOAD}/thumbnails/set?{urllib.parse.urlencode({'videoId': video_id, 'uploadType': 'media'})}",
            headers={"Content-Type": f"image/{kind}"},
            body=image.read_bytes(),
        )
