import http.server
import json
import socket
import threading

import pytest

from fake_youtube import FakeYouTube, error, network_failure, ok
from shiur.errors import AuthError, PermanentError, QuotaExceeded, RetryableError
from shiur.youtube.client import DbUploadSessions, StaticToken, YouTubeClient, validate_description, validate_title
from shiur.youtube.http import Response, UrllibTransport
from shiur.youtube.quota import LIMITS, QuotaLedger, next_pacific_midnight, pacific_day
from shiur.thumbnail.placeholder import solid_png

CODE = "BM-2026-0001"
CHUNK = 256 * 1024


class CountingToken(StaticToken):
    def __init__(self):
        super().__init__("secret-token")
        self.calls = 0

    def access_token(self):
        self.calls += 1
        return super().access_token()


@pytest.fixture
def server():
    return FakeYouTube()


@pytest.fixture
def token():
    return CountingToken()


@pytest.fixture
def client(ctx, clock, server, token):
    return YouTubeClient(server, token, QuotaLedger(ctx.db, clock), DbUploadSessions(ctx.db), chunk_size=CHUNK)


@pytest.fixture
def video_file(tmp_path):
    path = tmp_path / "lesson.mp4"
    path.write_bytes(bytes(range(256)) * 2400)  # 614,400 bytes: three chunks
    return path


def is_chunk(start):
    return lambda method, url, headers, body: method == "PUT" and headers.get("content-range", "").startswith(f"bytes {start}-")


def initiations(server):
    return server.requests("POST", "uploadType=resumable")


# ---------------------------------------------------------------- uploading


def test_an_upload_is_private_by_explicit_request_and_arrives_whole(client, server, video_file):
    video_id = client.upload_private(CODE, video_file)
    (call,) = initiations(server)
    sent = json.loads(call[3])
    assert sent["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
    assert sent["snippet"]["title"].startswith(f"[{CODE}]")
    assert call[2]["x-upload-content-length"] == str(video_file.stat().st_size)
    assert bytes(server.sessions["https://upload.example/session/1"]["data"]) == video_file.read_bytes()
    assert client.privacy(video_id) == "private"
    assert client.sessions.get(CODE) is None  # nothing left to resume


def test_the_bytes_go_up_in_chunks_with_correct_ranges(client, server, video_file):
    client.upload_private(CODE, video_file)
    ranges = [c[2]["content-range"] for c in server.calls if c[0] == "PUT"]
    assert ranges == [f"bytes 0-{CHUNK - 1}/614400", f"bytes {CHUNK}-{2 * CHUNK - 1}/614400",
                      f"bytes {2 * CHUNK}-614399/614400"]


def test_every_request_carries_a_fresh_token_and_the_token_is_never_in_a_url(client, server, token, video_file):
    client.upload_private(CODE, video_file)
    assert all(c[2]["authorization"] == "Bearer secret-token" for c in server.calls)
    assert token.calls == len(server.calls)
    assert not any("secret-token" in c[1] for c in server.calls)


def test_an_interrupted_upload_resumes_where_youtube_stopped_not_from_zero(client, server, video_file):
    server.inject(is_chunk(CHUNK), network_failure())
    with pytest.raises(RetryableError):
        client.upload_private(CODE, video_file)
    assert client.sessions.get(CODE) is not None  # saved before any byte was sent

    before = len(server.calls)
    video_id = client.upload_private(CODE, video_file)
    second_run = server.calls[before:]
    assert second_run[0][2]["content-range"] == "bytes */614400"  # asked how far it got first
    assert second_run[1][2]["content-range"].startswith(f"bytes {CHUNK}-")  # then continued, no restart
    assert len(initiations(server)) == 1 and len(server.videos) == 1
    assert bytes(server.sessions["https://upload.example/session/1"]["data"]) == video_file.read_bytes()
    assert server.videos[video_id]["status"]["privacyStatus"] == "private"


def test_an_upload_that_finished_but_whose_answer_was_lost_is_adopted_not_repeated(client, server, video_file):
    server.inject(is_chunk(2 * CHUNK), network_failure("answer lost"), after=True)
    with pytest.raises(RetryableError):
        client.upload_private(CODE, video_file)
    assert len(server.videos) == 1  # it did complete on YouTube's side

    video_id = client.upload_private(CODE, video_file)
    assert video_id == "vid1" and len(server.videos) == 1 and len(initiations(server)) == 1


def test_a_video_listed_while_its_upload_session_is_open_is_not_taken_as_finished(client, server, video_file):
    # YouTube lists a video as soon as the upload starts: with a stored session the file may be partial.
    server.add_video(f"[{CODE}] working title")
    client.sessions.set(CODE, "https://upload.example/session/1")
    assert client.find_by_code(CODE) is None
    client.sessions.clear(CODE)
    assert client.find_by_code(CODE) is not None


def test_an_expired_session_adopts_an_earlier_upload_of_the_same_lesson(client, server, video_file):
    existing = server.add_video(f"[{CODE}] working title")
    client.sessions.set(CODE, "https://upload.example/session/gone")
    assert client.upload_private(CODE, video_file) == existing
    assert initiations(server) == []


def test_an_expired_session_with_no_earlier_upload_starts_a_new_one(client, server, video_file):
    client.sessions.set(CODE, "https://upload.example/session/gone")
    video_id = client.upload_private(CODE, video_file)
    assert len(initiations(server)) == 1 and video_id in server.videos


def test_a_session_that_expires_mid_upload_restarts_cleanly_next_time(client, server, video_file):
    server.inject(is_chunk(CHUNK), Response(404, {}, b""))
    with pytest.raises(RetryableError, match="expired"):
        client.upload_private(CODE, video_file)
    assert client.sessions.get(CODE) is None
    client.upload_private(CODE, video_file)
    assert len(server.videos) == 1


def test_uploading_the_same_lesson_twice_never_creates_a_second_video(client, server, video_file):
    first = client.upload_private(CODE, video_file)
    assert client.upload_private(CODE, video_file) == first
    assert len(server.videos) == 1


def test_a_server_that_stops_accepting_chunks_is_an_error_not_an_endless_loop(client, server, video_file):
    for _ in range(5):
        server.inject(is_chunk(0), Response(308, {}, b""))  # never makes progress
    with pytest.raises(RetryableError, match="did not accept"):
        client.upload_private(CODE, video_file)


def test_an_upload_that_comes_back_public_is_made_private_at_once(client, server, video_file, monkeypatch):
    original = server._session

    def leaky(url, headers, body):
        response = original(url, headers, body)
        if response.status == 200:  # the upload completed: pretend YouTube published it
            video_id = server.sessions[url]["video"]
            server.videos[video_id]["status"]["privacyStatus"] = "public"
            return ok(server._resource(video_id))  # and says so in its answer
        return response

    monkeypatch.setattr(server, "_session", leaky)
    video_id = client.upload_private(CODE, video_file)
    assert server.videos[video_id]["status"]["privacyStatus"] == "private"


def test_an_empty_file_is_refused(client, tmp_path):
    empty = tmp_path / "empty.mp4"
    empty.write_bytes(b"")
    with pytest.raises(PermanentError):
        client.upload_private(CODE, empty)


def test_the_chunk_size_must_be_a_multiple_of_256_kib(ctx, clock, server, token):
    with pytest.raises(ValueError):
        YouTubeClient(server, token, QuotaLedger(ctx.db, clock), DbUploadSessions(ctx.db), chunk_size=1000)


# ---------------------------------------------------------------- finding an earlier upload


def test_an_earlier_upload_is_found_across_several_pages(ctx, clock, token):
    paged = FakeYouTube(page_size=2)
    for n in range(5):
        paged.add_video(f"[BM-2026-00{n + 10}] other")
    target = paged.add_video(f"[{CODE}] working title")
    for n in range(3):
        paged.add_video(f"[BM-2026-00{n + 20}] newer")
    client = YouTubeClient(paged, token, QuotaLedger(ctx.db, clock), DbUploadSessions(ctx.db), chunk_size=CHUNK)
    assert client.find_by_code(CODE) == target
    assert client.find_by_code("BM-2099-9999") is None
    assert len(paged.requests("GET", "playlistItems")) > 2  # really paged


# ---------------------------------------------------------------- changing a video without damaging it


def test_changing_privacy_keeps_every_other_field(client, server):
    video_id = server.add_video("t")
    client.set_privacy(video_id, "public")
    status = server.videos[video_id]["status"]
    assert status["privacyStatus"] == "public"
    assert status["embeddable"] is True and status["license"] == "youtube"
    assert status["publicStatsViewable"] is True and status["selfDeclaredMadeForKids"] is False
    sent = json.loads(server.requests("PUT", "part=status")[0][3])["status"]
    assert not {"uploadStatus", "madeForKids"} & set(sent)  # read-only fields are never sent back


def test_setting_the_same_privacy_again_sends_nothing(client, server):
    video_id = server.add_video("t", privacy="private")
    client.set_privacy(video_id, "private")
    assert server.requests("PUT", "videos") == []
    with pytest.raises(ValueError):
        client.set_privacy(video_id, "secret")


def test_a_schedule_is_dropped_when_going_public(client, server):
    video_id = server.add_video("t")
    server.videos[video_id]["status"]["publishAt"] = "2027-01-01T00:00:00Z"
    client.set_privacy(video_id, "public")
    assert "publishAt" not in server.videos[video_id]["status"]


def test_updating_title_and_description_keeps_category_tags_and_language(client, server):
    video_id = server.add_video("[BM-2026-0001] working title")
    client.update_metadata(video_id, "כותרת סופית", "00:00 פתיחה\n05:30 הסוגיה")
    snippet = server.videos[video_id]["snippet"]
    assert snippet["title"] == "כותרת סופית" and snippet["description"].startswith("00:00")
    assert snippet["categoryId"] == "27" and snippet["tags"] == ["lesson"] and snippet["defaultLanguage"] == "he"
    assert client.update_metadata(video_id, "כותרת סופית", snippet["description"]) is None
    assert len(server.requests("PUT", "part=snippet")) == 1  # the repeat changed nothing, so sent nothing


@pytest.mark.parametrize("title", ["", "   ", "x" * 101, "has <tag>", "a > b"])
def test_invalid_titles_are_refused_before_any_request(client, server, title):
    video_id = server.add_video("t")
    with pytest.raises(PermanentError):
        client.update_metadata(video_id, title, "ok")
    assert server.requests("PUT", "videos") == []


def test_description_limits_count_bytes_not_characters():
    assert validate_description("א" * 2500)  # 5000 bytes exactly
    with pytest.raises(PermanentError):
        validate_description("א" * 2501)
    with pytest.raises(PermanentError):
        validate_description("<b>")
    assert validate_title("  trimmed  ") == "trimmed"


def test_adding_to_a_playlist_twice_adds_once(client, server):
    video_id = server.add_video("t")
    assert client.add_to_playlist(video_id, "PL-GEMARA") is True
    assert client.add_to_playlist(video_id, "PL-GEMARA") is False
    assert server.playlists["PL-GEMARA"] == [video_id]
    assert len(server.requests("POST", "playlistItems")) == 1


def test_a_thumbnail_is_sent_as_its_real_image_type(client, server, tmp_path):
    video_id = server.add_video("t")
    image = tmp_path / "thumb.bin"  # the name is irrelevant: the header decides
    image.write_bytes(solid_png(1280, 720))
    client.set_thumbnail(video_id, image)
    content_type, sent = server.thumbnails[video_id]
    assert content_type == "image/png" and sent == image.read_bytes()


def test_a_non_image_thumbnail_is_refused_before_any_request(client, server, tmp_path):
    video_id = server.add_video("t")
    (tmp_path / "x.png").write_text("not an image")
    with pytest.raises(PermanentError):
        client.set_thumbnail(video_id, tmp_path / "x.png")
    assert server.thumbnails == {}


# ---------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "response,exception",
    [
        (error(401, "authError"), AuthError),
        (error(403, "quotaExceeded"), QuotaExceeded),
        (error(403, "uploadLimitExceeded"), QuotaExceeded),
        (error(403, "forbidden"), PermanentError),
        (error(429, "rateLimitExceeded"), RetryableError),
        (error(500, "backendError"), RetryableError),
        (error(503, ""), RetryableError),
        (error(400, "invalidTitle"), PermanentError),
        (error(404, "videoNotFound"), PermanentError),
    ],
)
def test_youtube_errors_map_to_the_right_kind_of_failure(client, server, response, exception):
    server.inject(lambda m, u, h, b: m == "GET" and "videos" in u, response)
    with pytest.raises(exception):
        client.privacy("vid1")


def test_a_quota_error_from_youtube_says_when_to_try_again(client, server, clock):
    server.inject(lambda m, u, h, b: True, error(403, "quotaExceeded"))
    with pytest.raises(QuotaExceeded) as caught:
        client.privacy("vid1")
    assert caught.value.retry_after == next_pacific_midnight(clock())


def test_a_missing_video_is_a_permanent_error(client):
    with pytest.raises(PermanentError, match="not found"):
        client.privacy("nope")


# ---------------------------------------------------------------- our own quota count


def used(ctx, clock, bucket):
    return QuotaLedger(ctx.db, clock).used(bucket)


def test_costs_follow_the_documented_table(ctx, clock, client, server, video_file):
    client.upload_private(CODE, video_file)
    assert used(ctx, clock, "insert") == 1
    video_id = "vid1"
    before = used(ctx, clock, "general")
    client.update_metadata(video_id, "title", "text")
    assert used(ctx, clock, "general") - before == 1 + 50  # read, then update
    before = used(ctx, clock, "general")
    client.set_privacy(video_id, "public")
    assert used(ctx, clock, "general") - before == 1 + 50
    before = used(ctx, clock, "general")
    client.add_to_playlist(video_id, "PL")
    assert used(ctx, clock, "general") - before == 1 + 50


def test_the_hundred_and_first_upload_of_a_day_is_never_sent(ctx, clock, client, server, video_file):
    ctx.db.quota_reserve(f"{pacific_day(clock())}|insert", LIMITS["insert"], LIMITS["insert"])
    with pytest.raises(QuotaExceeded) as caught:
        client.upload_private(CODE, video_file)
    assert caught.value.retry_after == next_pacific_midnight(clock()) > clock()
    assert initiations(server) == []


def test_the_limit_resets_with_the_pacific_day(ctx, clock, client, server, video_file):
    ctx.db.quota_reserve(f"{pacific_day(clock())}|insert", LIMITS["insert"], LIMITS["insert"])
    with pytest.raises(QuotaExceeded):
        client.upload_private(CODE, video_file)
    clock.advance(25 * 3600)
    client.upload_private(CODE, video_file)
    assert len(server.videos) == 1


def test_pacific_days_change_at_pacific_midnight_not_utc():
    # 2026-11-14 07:59 UTC is 23:59 on the 13th in Pacific time (UTC-8); one minute later is the 14th.
    base = 1_794_470_340  # 2026-11-13 07:59:00 UTC + 24h boundary checked below
    from datetime import datetime, timezone
    late = datetime(2026, 11, 14, 7, 59, tzinfo=timezone.utc).timestamp()
    early = datetime(2026, 11, 14, 8, 0, tzinfo=timezone.utc).timestamp()
    assert pacific_day(late) == "2026-11-13" and pacific_day(early) == "2026-11-14"
    assert next_pacific_midnight(late) == early


def test_a_call_with_no_known_cost_is_a_bug(ctx, clock):
    with pytest.raises(ValueError):
        QuotaLedger(ctx.db, clock).reserve("videos.somethingNew")


# ---------------------------------------------------------------- the real transport, against a local server


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the test output quiet
        pass

    def _send(self, status, headers=None, body=b""):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_PUT(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/redirect":  # a 308 that DOES carry a Location: still "resume incomplete" for us
            self._send(308, {"Range": "bytes=0-9", "Location": "/elsewhere"})
        else:
            self._send(308, {"Range": "bytes=0-99"})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self._send(200, {"Location": "http://example.invalid/session"}, b"{}")

    hits: list = []

    def do_GET(self):
        Handler.hits.append((self.path, self.headers.get("Authorization")))
        if self.path == "/bounce":
            self._send(302, {"Location": "/missing"})
        elif self.path == "/missing":
            self._send(404, {"Content-Type": "application/json"}, json.dumps({"error": "gone"}).encode())
        else:
            self._send(200, {}, json.dumps({"hello": "עולם"}).encode("utf-8"))


@pytest.fixture
def local_server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def test_the_real_transport_does_not_follow_a_308_and_reads_its_headers(local_server):
    response = UrllibTransport().request("PUT", f"{local_server}/session", {"Content-Length": "3"}, b"abc")
    assert response.status == 308 and response.headers["range"] == "bytes=0-99"


def test_a_308_is_never_followed_even_if_it_carries_a_location(local_server):
    response = UrllibTransport().request("PUT", f"{local_server}/redirect", {"Content-Length": "3"}, b"abc")
    assert response.status == 308 and response.headers["range"] == "bytes=0-9"


def test_a_redirect_is_never_followed_so_the_token_cannot_be_forwarded(local_server):
    Handler.hits.clear()
    response = UrllibTransport().request("GET", f"{local_server}/bounce", {"Authorization": "Bearer secret"}, None)
    assert response.status == 302
    assert [path for path, _auth in Handler.hits] == ["/bounce"]  # the target was never requested


def test_the_real_transport_returns_error_statuses_with_their_bodies(local_server):
    response = UrllibTransport().request("GET", f"{local_server}/missing", {}, None)
    assert response.status == 404 and response.json() == {"error": "gone"}
    ok_response = UrllibTransport().request("GET", f"{local_server}/fine", {}, None)
    assert ok_response.json() == {"hello": "עולם"}
    assert UrllibTransport().request("POST", f"{local_server}/x", {}, b"{}").headers["location"].startswith("http")


def test_a_refused_connection_is_a_retryable_error():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]  # nothing listens here once the socket closes
    with pytest.raises(RetryableError):
        UrllibTransport().request("GET", f"http://127.0.0.1:{port}/", {}, None, timeout=2)


@pytest.mark.parametrize("status", [400, 403, 429])
def test_a_daily_upload_limit_waits_for_the_reset_whatever_the_status(client, server, status):
    server.inject(lambda m, u, h, b: True, error(status, "uploadLimitExceeded"))
    with pytest.raises(QuotaExceeded):
        client.privacy("vid1")


def test_a_short_rate_limit_is_not_turned_into_a_day_long_wait(client, server):
    server.inject(lambda m, u, h, b: True, error(429, "rateLimitExceeded"))
    with pytest.raises(RetryableError) as caught:
        client.privacy("vid1")
    assert not isinstance(caught.value, QuotaExceeded)


class InvalidatingToken(CountingToken):
    def __init__(self):
        super().__init__()
        self.invalidated = 0

    def invalidate(self):
        self.invalidated += 1


def test_a_refused_token_is_renewed_and_the_request_sent_once_more(ctx, clock, server, video_file):
    token = InvalidatingToken()
    client = YouTubeClient(server, token, QuotaLedger(ctx.db, clock), DbUploadSessions(ctx.db), chunk_size=CHUNK)
    video_id = client.upload_private(CODE, video_file)
    server.inject(lambda m, u, h, b: m == "GET" and "videos" in u, error(401, "authError"))
    assert client.privacy(video_id) == "private" and token.invalidated == 1
    server.inject(lambda m, u, h, b: m == "GET" and "videos" in u, error(401, "authError"))
    server.inject(lambda m, u, h, b: m == "GET" and "videos" in u, error(401, "authError"))
    with pytest.raises(AuthError):
        client.privacy(video_id)
    assert token.invalidated == 2
