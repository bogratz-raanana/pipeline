"""The Gmail adapter against a simulated Gmail (no account, no network)."""

import base64
import json
import urllib.parse
from email import message_from_bytes, policy
from email.message import EmailMessage

import pytest

from shiur.errors import AuthError, PermanentError, RetryableError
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
        if self.fail_next:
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
            return Response(200, {}, json.dumps({"messages": [{"id": m["id"]} for m in hits][: int(q["maxResults"])]}).encode())
        if method == "GET" and path.startswith("/messages/"):
            return Response(200, {}, json.dumps(self.messages[path.split("/")[2]]).encode())
        if method == "POST" and path == "/messages/send":
            raw = base64.urlsafe_b64decode(json.loads(body)["raw"] + "==")
            sent = message_from_bytes(raw, policy=policy.default)
            self._n += 1
            self.messages[f"s{self._n}"] = {"id": f"s{self._n}", "labelIds": ["SENT"], "payload": {"headers": [{"name": "Message-ID", "value": sent["Message-ID"]}]}}
            return Response(200, {}, b"{}")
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
