"""`shiur doctor`: tells what is still missing, shows no secret."""

import dataclasses

from shiur.config import Config, EditConfig, MailConfig, SourceConfig
from shiur.doctor import BAD, OK, WARN, check
from shiur.secrets import MemoryStore


def statuses(results):
    return {text.split(":")[0]: status for status, text in results}


def test_a_fresh_setup_lists_everything_to_do(tmp_path):
    results = check(Config(data_dir=tmp_path / "d"), MemoryStore(), which=lambda n: None)
    s = statuses(results)
    assert s["anthropic"] == s["youtube"] == s["gmail"] == s["google-client"] == BAD
    assert s["ffmpeg"] == BAD and s["[mail] sender"] == BAD and s["[source] catalog_path"] == BAD


def test_a_finished_setup_has_nothing_to_fix_and_no_secret_in_the_report(tmp_path):
    store = MemoryStore()
    for name in ("anthropic", "google-client", "youtube", "gmail"):
        store.set(name, "TOP-SECRET-VALUE")
    phone, catalog = tmp_path / "phone", tmp_path / "catalog.json"
    phone.mkdir()
    catalog.write_text("{}", encoding="utf-8")
    cfg = Config(
        data_dir=tmp_path / "d",
        mail=MailConfig(sender="bot@gmail.com", to="owner@gmail.com", trusted_authserv="mx.google.com"),
        source=SourceConfig(device_folder=str(phone), catalog_path=str(catalog)),
    )
    results = check(cfg, store, which=lambda n: "/bin/" + n)
    assert not [r for r in results if r[0] == BAD]
    assert "TOP-SECRET-VALUE" not in " ".join(text for _, text in results)


def test_authentication_switched_off_is_called_out(tmp_path):
    cfg = Config(data_dir=tmp_path / "d", mail=MailConfig(require_dmarc=False))
    assert statuses(check(cfg, MemoryStore(), which=lambda n: None))["[mail] require_dmarc"] == BAD


def test_the_live_check_catches_the_wrong_gmail_account_and_a_missing_channel(tmp_path):
    import json

    from shiur.doctor import check_online
    from shiur.youtube.http import Response

    store = MemoryStore()
    store.set("google-client", json.dumps({"client_id": "c", "client_secret": "s"}))
    store.set("youtube", "R-y")
    store.set("gmail", "R-g")

    class Google:
        def __init__(self, gmail_address, channels):
            self.gmail_address, self.channels = gmail_address, channels

        def request(self, method, url, headers, body, timeout=60.0):
            if "oauth2" in url:
                return Response(200, {}, json.dumps({"access_token": "A", "expires_in": 3600}).encode())
            if "youtube" in url:
                return Response(200, {}, json.dumps({"items": self.channels}).encode())
            return Response(200, {}, json.dumps({"emailAddress": self.gmail_address}).encode())

    class Claude:
        def complete_json(self, prompt, schema, *, model=None):
            return {"ok": True}

    cfg = Config(data_dir=tmp_path / "d", mail=MailConfig(sender="bot@gmail.com", to="me@gmail.com"))
    good = check_online(cfg, store, transport=Google("Bot@gmail.com", [{"snippet": {"title": "My channel"}}]),
                        llm=Claude(), clock=lambda: 0.0)
    assert [s for s, _ in good] == [OK, OK, OK]
    wrong = check_online(cfg, store, transport=Google("me@gmail.com", []), llm=Claude(), clock=lambda: 0.0)
    assert [s for s, _ in wrong] == [OK, BAD, BAD]
    assert "as the bot" in wrong[2][1] and "no channel" in wrong[1][1]
