"""The cloud engine in the rest of the program: the choice of engine, the sign-in, `shiur doctor`."""

import json
import dataclasses

import pytest

from fake_google_cloud import FakeGoogleCloud, failure
from shiur.config import Config, GoogleSpeechConfig, TranscribeConfig
from shiur.context import build_transcriber
from shiur.doctor import BAD, OK, WARN, check, check_google
from shiur.errors import PermanentError
from shiur.oauth import GCLOUD_SCOPES
from shiur.secrets import MemoryStore
from shiur.transcribe import choice
from shiur.transcribe.faster_whisper_local import FasterWhisperTranscriber
from shiur.transcribe.google_stt import GoogleSpeechTranscriber
from shiur.youtube.http import Response


class WithSignIn:
    """The simulated Google, plus the sign-in server that hands out an access token."""

    def __init__(self, google: FakeGoogleCloud) -> None:
        self.google = google

    def request(self, method, url, headers, body, timeout=60.0):
        if url == "https://oauth2.googleapis.com/token":
            return Response(200, {}, json.dumps({"access_token": "t", "expires_in": 3600}).encode())
        return self.google.request(method, url, headers, body, timeout)


def signed_in() -> MemoryStore:
    store = MemoryStore()
    store.set("google-client", json.dumps({"client_id": "id", "client_secret": "secret"}))
    store.set("gcloud", "refresh-token")
    return store


def cloud_cfg(tmp_path, **google) -> Config:
    g = GoogleSpeechConfig(project_id="proj", bucket="bkt", **google)
    return Config(data_dir=tmp_path / "d", transcribe=TranscribeConfig(engine="google", google=g))


def test_the_default_engine_is_the_local_one(tmp_path):
    assert isinstance(build_transcriber(TranscribeConfig()), FasterWhisperTranscriber)


def test_google_is_built_only_when_asked_and_signed_in(tmp_path, ctx):
    cfg = cloud_cfg(tmp_path)
    transcriber = build_transcriber(cfg.transcribe, ctx.actions, signed_in(), WithSignIn(FakeGoogleCloud()))
    assert isinstance(transcriber, GoogleSpeechTranscriber)
    with pytest.raises(PermanentError, match="shiur auth gcloud"):
        build_transcriber(cfg.transcribe, ctx.actions, MemoryStore(), WithSignIn(FakeGoogleCloud()))


def test_the_sign_in_asks_only_for_the_cloud_platform_scope():
    assert GCLOUD_SCOPES == ("https://www.googleapis.com/auth/cloud-platform",)


def test_the_estimate_shown_to_the_owner_is_the_cloud_wait_not_this_pcs_speed(tmp_path, ctx):
    ctx.db.meta_set(choice.RATIO_KEY, "2.0")  # a slow PC, learned from a real run
    assert choice.ratio(ctx.db, TranscribeConfig()) == 2.0
    assert choice.ratio(ctx.db, cloud_cfg(tmp_path).transcribe) == 0.15


# ---------------------------------------------------------------- shiur doctor


def statuses(results):
    return {text.split(":")[0]: status for status, text in results}


def test_doctor_says_nothing_about_google_for_the_local_engine(tmp_path):
    results = check(Config(data_dir=tmp_path / "d"), MemoryStore(), which=lambda n: None)
    assert statuses(results)["[transcribe] engine"] == OK and not any("gcloud" in t for _, t in results)
    assert check_google(Config(data_dir=tmp_path / "d"), MemoryStore()) == []


def test_doctor_offline_wants_the_project_the_bucket_and_the_sign_in(tmp_path):
    cfg = Config(data_dir=tmp_path / "d", transcribe=TranscribeConfig(engine="google"))
    found = statuses(check(cfg, MemoryStore(), which=lambda n: None))
    assert found["[transcribe.google] project_id"] == BAD and found["[transcribe.google] bucket"] == BAD
    assert found["gcloud"] == BAD
    good = statuses(check(cloud_cfg(tmp_path), signed_in(), which=lambda n: None))
    assert good["[transcribe.google] project_id"] == OK and good["gcloud"] == OK


def test_doctor_online_checks_the_bucket_and_one_second_of_speech(tmp_path):
    fake = FakeGoogleCloud()
    results = check_google(cloud_cfg(tmp_path), signed_in(), transport=WithSignIn(fake), clock=lambda: 0.0)
    assert [s for s, _ in results] == [OK, OK]
    assert len(fake.requests("POST", ":recognize")) == 1  # the only thing that costs anything


def test_doctor_warns_when_the_bucket_never_cleans_itself_and_fails_when_it_is_elsewhere(tmp_path):
    fake = FakeGoogleCloud()
    fake.bucket_info = {"location": "EU"}
    assert check_google(cloud_cfg(tmp_path), signed_in(), transport=WithSignIn(fake), clock=lambda: 0.0)[0][0] == WARN
    fake.bucket_info = {"location": "US", "lifecycle": {"rule": [{}]}}
    first = check_google(cloud_cfg(tmp_path), signed_in(), transport=WithSignIn(fake), clock=lambda: 0.0)[0]
    assert first[0] == BAD and "US".lower() in first[1]


def test_doctor_online_names_the_fix_when_billing_or_the_api_is_off(tmp_path):
    fake = FakeGoogleCloud()
    fake.inject(lambda m, u, h, b: ":recognize" in u, failure(403, "PERMISSION_DENIED", "Billing account for project 1 is not enabled"))
    results = check_google(cloud_cfg(tmp_path), signed_in(), transport=WithSignIn(fake), clock=lambda: 0.0)
    assert results[-1][0] == BAD and "Billing" in results[-1][1]


def test_doctor_online_reports_a_missing_sign_in_instead_of_crashing(tmp_path):
    results = check_google(cloud_cfg(tmp_path), MemoryStore(), transport=WithSignIn(FakeGoogleCloud()), clock=lambda: 0.0)
    assert results[0][0] == BAD and "auth gcloud" in results[0][1]


def test_the_config_dataclass_stays_immutable(tmp_path):
    with pytest.raises(dataclasses.FrozenInstanceError):
        cloud_cfg(tmp_path).transcribe.google.bucket = "other"  # type: ignore[misc]
