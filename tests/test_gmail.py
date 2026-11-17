"""The Gmail adapter against a simulated Gmail (no account, no network)."""

import base64
import json
import urllib.parse
from email import message_from_bytes, policy
from email.message import EmailMessage

import pytest

from shiur.errors import AuthError, PermanentError, QuotaExceeded, RetryableError
from shiur.mail.gmail import GmailMailbox
from shiur.youtube.client import StaticToken
from shiur.youtube.http import Response

OWNER = "owner@example.org"


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


class FakeGmail:
    """Just enough of the Gmail API: list by query, get, send, modify."""

    def __init__(self):
        self.messages: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail_next: Response | None = None
        self.replace_ids = False  # act like Gmail giving a sent mail its own Message-ID
        self.sent_bodies: list[dict] = []
        self._n = 0

    def deliver(self, message_id, sender=OWNER, subject="Re: [BM-1] לאישור", body="Title 1", unread=True,
                auth="mx.google.com; dmarc=pass", extra_auth="evil.example; dmarc=pass", multipart=False):
        self._n += 1
        text = {"mimeType": "text/plain", "body": {"data": b64(body)}}
        html = {"mimeType": "text/html", "body": {"data": b64("<p>html</p>")}}
        payload = {"headers": [
            {"name": "Authentication-Results", "value": auth},
            {"name": "From", "value": sender}, {"name": "Subject", "value": subject},
            {"name": "Message-ID", "value": message_id}, {"name": "In-Reply-To", "value": "<first@x>"},
            {"name": "Authentication-Results", "value": extra_auth},  # one the sender made up, lower down
        ], **({"mimeType": "multipart/alternative", "parts": [html, text]} if multipart else text)}
        self.messages[f"g{self._n}"] = {"id": f"g{self._n}", "threadId": "T9", "labelIds": ["INBOX"] + (["UNREAD"] if unread else []), "payload": payload}

    def request(self, method, url, headers, body, timeout=60.0):
        self.calls.append((method, url))
        assert headers["Authorization"] == "Bearer TOKEN"
        if isinstance(self.fail_next, list):  # several failures in a row
            if self.fail_next:
                return self.fail_next.pop(0)
        elif self.fail_next:
            response, self.fail_next = self.fail_next, None
            return response
        parts = urllib.parse.urlsplit(url)
        path, q = parts.path.removeprefix("/gmail/v1/users/me"), dict(urllib.parse.parse_qsl(parts.query))
        if method == "GET" and path == "/messages":
            query = q["q"]
            if query.startswith("rfc822msgid:"):
                want = "<" + query.removeprefix("rfc822msgid:") + ">"
                hits = [m for m in self.messages.values() if any(h["name"] == "Message-ID" and h["value"] == want for h in m["payload"]["headers"])]
            else:
                hits = [m for m in reversed(list(self.messages.values())) if "UNREAD" in m["labelIds"] and f"from:{OWNER}" in query
                        and any(h["name"] == "From" and OWNER in h["value"] for h in m["payload"]["headers"])]
            refs = [{"id": m["id"], "threadId": m.get("threadId")} for m in hits]
            return Response(200, {}, json.dumps({"messages": refs[: int(q["maxResults"])]}).encode())
        if method == "GET" and path.startswith("/messages/"):
            return Response(200, {}, json.dumps(self.messages[path.split("/")[2]]).encode())
        if method == "POST" and path == "/messages/send":
            request = json.loads(body)
            self.sent_bodies.append(request)
            raw = base64.urlsafe_b64decode(request["raw"] + "==")
            sent = message_from_bytes(raw, policy=policy.default)
            self._n += 1
            gid = f"s{self._n}"
            message_id = f"<CAgmail{self._n}@mail.gmail.com>" if self.replace_ids else sent["Message-ID"]
            thread = request.get("threadId") or f"T-{gid}"
            self.messages[gid] = {"id": gid, "threadId": thread, "labelIds": ["SENT"], "payload": {"headers": [{"name": "Message-ID", "value": message_id}]}}
            return Response(200, {}, json.dumps({"id": gid, "threadId": thread, "labelIds": ["SENT"]}).encode())
        if method == "POST" and path.endswith("/modify"):
            labels = self.messages[path.split("/")[2]]["labelIds"]
            for gone in json.loads(body)["removeLabelIds"]:
                labels.remove(gone)
            return Response(200, {}, b"{}")
        raise AssertionError((method, url))


@pytest.fixture
def gmail():
    fake = FakeGmail()
    return fake, GmailMailbox(StaticToken("TOKEN"), OWNER, transport=fake)


def mail(message_id="<BM-1.v1@shiur.invalid>"):
    m = EmailMessage()
    m["Message-ID"], m["Subject"], m["From"], m["To"] = message_id, "[BM-1] לאישור", "bot@x", OWNER
    m.set_content("שלום")
    return m


def test_a_message_is_sent_once_per_message_id(gmail):
    fake, box = gmail
    assert box.send(mail()) is True
    assert box.has("<BM-1.v1@shiur.invalid>")
    assert box.send(mail()) is False  # the same Message-ID: nothing more is sent
    assert sum(1 for method, url in fake.calls if url.endswith("/messages/send")) == 1


def test_only_unread_mail_from_the_owner_comes_back_oldest_first(gmail):
    fake, box = gmail
    fake.deliver("<a@mail>", body="first")
    fake.deliver("<b@mail>", body="second")
    fake.deliver("<c@mail>", body="read already", unread=False)
    fake.deliver("<d@mail>", sender="evil@example.net", body="stranger")
    assert [e.message_id for e in box.fetch_new()] == ["<a@mail>", "<b@mail>"]


def test_the_envelope_carries_what_the_reply_policy_needs(gmail):
    fake, box = gmail
    fake.deliver("<a@mail>", body="Title 1. Publish.", multipart=True)
    (env,) = box.fetch_new()
    assert env.sender == OWNER and env.subject == "Re: [BM-1] לאישור" and env.body == "Title 1. Publish."
    assert env.in_reply_to == "<first@x>" and env.thread_id == "T9"
    assert env.auth_results == "mx.google.com; dmarc=pass"  # the topmost one: ours, not the sender's


def test_marking_read_removes_the_unread_label_so_it_is_not_offered_again(gmail):
    fake, box = gmail
    fake.deliver("<a@mail>")
    (env,) = box.fetch_new()
    box.mark_read(env.message_id)
    assert box.fetch_new() == []
    box.mark_read("<never-fetched@mail>")  # unknown: nothing happens


@pytest.mark.parametrize("status,kind", [(401, AuthError), (429, RetryableError), (503, RetryableError), (400, PermanentError), (403, PermanentError)])
def test_http_errors_become_the_pipelines_kinds(gmail, status, kind):
    fake, box = gmail
    fake.fail_next = Response(status, {}, json.dumps({"error": {"message": "x"}}).encode())
    with pytest.raises(kind):
        box.has("<a@mail>")


def test_the_adapter_plugs_into_the_reply_poller(ctx):
    """Gmail -> reply poller -> the confirmation goes back out through Gmail."""
    from test_reply_flow import GOOD_AUTH, ready
    from test_reply_poller import approve_all, poller

    from shiur.models import State

    lesson, _ = ready(ctx)  # approval email sent through the fake; from here on the mailbox is "Gmail"
    fake = FakeGmail()
    ctx.mailbox = GmailMailbox(StaticToken("TOKEN"), OWNER, transport=fake)
    latest = ctx.db.get_lesson(lesson.id).data["sent_message_ids"][-1]
    fake.deliver("<reply1@mail>", subject=f"Re: [{lesson.code}] לאישור", auth=GOOD_AUTH,
                 body="Title 1. Playlist OK. Thumbnail OK. Publish.")
    fake.messages["g1"]["payload"]["headers"] = [  # the answer must name our latest email
        h if h["name"] != "In-Reply-To" else {"name": "In-Reply-To", "value": latest}
        for h in fake.messages["g1"]["payload"]["headers"]]
    p, _ = poller(ctx, approve_all())
    assert p.poll() == 1
    assert ctx.db.get_lesson(lesson.id).state == State.PUBLISH_APPROVED
    sent = [m for m in fake.messages.values() if "SENT" in m["labelIds"]]
    assert len(sent) == 1 and ".confirm." in sent[0]["payload"]["headers"][0]["value"]
    assert fake.messages["g1"]["labelIds"] == ["INBOX"]  # marked read


# ---------------------------------------------------------------- review fixes


def test_when_gmail_replaces_our_message_id_the_real_one_is_known(gmail):
    fake, box = gmail
    fake.replace_ids = True
    assert box.send(mail()) is True
    real, thread = box.sent_as("<BM-1.v1@shiur.invalid>")
    assert real == "<CAgmail1@mail.gmail.com>" and thread == "T-s1"
    assert box.has("<BM-1.v1@shiur.invalid>") and box.send(mail()) is False  # still sent only once
    assert ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages/s1?format=metadata&metadataHeaders=Message-ID") in fake.calls


def test_a_kept_message_id_is_reported_as_is(gmail):
    fake, box = gmail
    box.send(mail())
    assert box.sent_as("<BM-1.v1@shiur.invalid>") == ("<BM-1.v1@shiur.invalid>", "T-s1")
    fresh = GmailMailbox(StaticToken("TOKEN"), OWNER, transport=fake)  # after a restart: found by search
    assert fresh.sent_as("<BM-1.v1@shiur.invalid>") == ("<BM-1.v1@shiur.invalid>", "T-s1")


def test_a_follow_up_goes_into_the_thread_of_the_mail_it_answers(gmail):
    fake, box = gmail
    fake.replace_ids = True
    box.send(mail())
    real, thread = box.sent_as("<BM-1.v1@shiur.invalid>")
    follow = mail("<BM-1.v2@shiur.invalid>")
    follow["In-Reply-To"] = real
    box.send(follow)
    assert "threadId" not in fake.sent_bodies[0] and fake.sent_bodies[1]["threadId"] == thread
    fake.deliver("<owner-reply@mail>")  # thread T9
    answer = mail("<BM-1.confirm.1@shiur.invalid>")
    answer["In-Reply-To"] = box.fetch_new()[0].message_id
    box.send(answer)
    assert fake.sent_bodies[2]["threadId"] == "T9"


class RefreshingToken(StaticToken):
    def __init__(self):
        super().__init__("TOKEN")
        self.invalidated = 0

    def invalidate(self):
        self.invalidated += 1


def test_a_refused_token_is_dropped_and_the_call_tried_once_more(gmail):
    fake, _ = gmail
    token = RefreshingToken()
    box = GmailMailbox(token, OWNER, transport=fake)
    refused = Response(401, {}, b"{}")
    fake.fail_next = [refused]
    assert box.has("<a@mail>") is False and token.invalidated == 1
    fake.fail_next = [refused, refused]
    with pytest.raises(AuthError):
        box.has("<a@mail>")
    assert token.invalidated == 2  # only one retry per call


@pytest.mark.parametrize("status,reason,kind", [
    (403, "rateLimitExceeded", RetryableError), (403, "userRateLimitExceeded", RetryableError),
    (403, "dailyLimitExceeded", QuotaExceeded), (403, "insufficientPermissions", PermanentError),
])
def test_gmail_limit_reasons_are_retried_not_halted(gmail, status, reason, kind):
    fake, box = gmail
    fake.fail_next = Response(status, {}, json.dumps({"error": {"message": "m", "errors": [{"reason": reason}]}}).encode())
    with pytest.raises(kind) as caught:
        box.has("<a@mail>")
    assert type(caught.value) is kind


def _single_part_message(fake, gid, part):
    """A message whose payload is `part` (its own headers, such as Content-Type, come after ours)."""
    fake.messages[gid] = {"id": gid, "threadId": "T1", "labelIds": ["INBOX", "UNREAD"], "payload": {**part, "headers": [
        {"name": "From", "value": OWNER}, {"name": "Subject", "value": "Re: x"},
        {"name": "Message-ID", "value": f"<{gid}@mail>"}, *part.get("headers", [])]}}


def test_a_reply_body_is_decoded_with_its_own_charset(gmail):
    fake, box = gmail
    data = base64.urlsafe_b64encode("שלום, כותרת 1".encode("iso-8859-8")).decode()
    _single_part_message(fake, "g1", {"mimeType": "text/plain", "body": {"data": data},
                                      "headers": [{"name": "Content-Type", "value": 'text/plain; charset="ISO-8859-8"'}]})
    (env,) = box.fetch_new()
    assert env.body == "שלום, כותרת 1"


def test_an_html_only_reply_is_turned_into_text(gmail):
    fake, box = gmail
    page = "<html><style>p{}</style><body><div dir='rtl'>כותרת 1<br>תפרסם &amp; תודה</div></body></html>"
    _single_part_message(fake, "g1", {"mimeType": "multipart/alternative", "parts": [
        {"mimeType": "text/html", "body": {"data": b64(page)}}]})
    (env,) = box.fetch_new()
    assert env.body == "כותרת 1\nתפרסם & תודה"


def test_encoded_subject_and_sender_are_decoded(gmail):
    fake, box = gmail
    subject = "=?utf-8?b?" + base64.b64encode("Re: [BM-2026-0001] לאישור".encode()).decode() + "?="
    sender = "=?utf-8?b?" + base64.b64encode("הרב כהן".encode()).decode() + f"?= <{OWNER}>"
    fake.deliver("<a@mail>", sender=sender, subject=subject)
    (env,) = box.fetch_new()
    assert env.subject == "Re: [BM-2026-0001] לאישור" and env.sender == f"הרב כהן <{OWNER}>"
