"""The Google Speech-to-Text engine, against a simulated Google (no real call, no FFmpeg)."""

import json
import wave

import pytest

from fake_google_cloud import FakeGoogleCloud, failure
from shiur.config import GoogleSpeechConfig, TranscribeConfig, load_config
from shiur.errors import AuthError, NetworkDown, PermanentError, RetryableError, StillProcessing
from shiur.transcribe import google_stt
from shiur.transcribe.faster_whisper_local import load_valid
from shiur.transcribe.google_stt import GoogleSpeechTranscriber, parse_results, phrases_from, seconds


class Token:
    def __init__(self) -> None:
        self.invalidated = 0

    def access_token(self) -> str:
        return "token"

    def invalidate(self) -> None:
        self.invalidated += 1


def make_wav(path, seconds_long: float, rate: int = 1000):
    """A silent WAV of the right length; the low sample rate keeps the file small."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds_long * rate))
    return path


@pytest.fixture
def silences(monkeypatch):
    """No FFmpeg: the pauses are given by the test, and a 'cut' is a small file."""
    found: list = []
    monkeypatch.setattr(google_stt, "detect", lambda wav, duration, *a, **k: list(found))

    def cut(wav, start, end, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(f"flac {start:.1f}-{end:.1f}".encode())
        return out

    monkeypatch.setattr(google_stt, "cut_flac", cut)
    return found


@pytest.fixture
def fake():
    return FakeGoogleCloud()


def build(fake, ctx, **google):
    g = GoogleSpeechConfig(project_id="proj", bucket="bkt", **google)
    cfg = TranscribeConfig(initial_prompt="הרב מיטלמן, הרב שואקה; בית הלוי.", engine="google", google=g)
    token = Token()
    return GoogleSpeechTranscriber(cfg, fake, token, ctx.actions), token


def finish(t, wav, out, tries=10):
    """Run again while Google works, as the orchestrator would. Returns (transcript, runs)."""
    for run in range(1, tries + 1):
        try:
            return t.transcribe(wav, out), run
        except StillProcessing:
            continue
    raise AssertionError("never finished")


LESSON = [(895.0, 897.0), (1795.0, 1797.0)]  # a 40-minute recording: three pieces


# ---------------------------------------------------------------- pure helpers


def test_phrases_come_from_the_glossary_without_boost_and_without_duplicates():
    assert phrases_from("הרב מיטלמן, הרב שואקה; בית הלוי.\nהרב מיטלמן", ("מהר\"ל",)) == [
        "הרב מיטלמן", "הרב שואקה", "בית הלוי", 'מהר"ל']
    assert phrases_from("") == [] and len(phrases_from(", ".join(f"w{i}" for i in range(1500)))) == 1000
    assert phrases_from("x" * 101) == []  # a phrase may have 100 characters


def test_one_long_result_is_cut_into_sentence_sized_segments():
    def w(word, a, b):
        return {"startOffset": f"{a}s", "endOffset": f"{b}s", "word": word}

    words = [w("אחד", 0, 1), w("שתיים.", 1, 2), w("שלוש", 2, 3), w("ארבע", 5, 6), w("חמש", 6, 7)]
    results = [{"alternatives": [{"transcript": "אחד שתיים. שלוש ארבע חמש", "words": words}]}]
    segments = parse_results(results, shift=100.0)
    assert [s["text"] for s in segments] == ["אחד שתיים.", "שלוש", "ארבע חמש"]  # a full stop, then a 2 s pause
    assert [(s["start"], s["end"]) for s in segments] == [(100.0, 102.0), (102.0, 103.0), (105.0, 107.0)]
    long = [w(f"w{i}", i, i + 0.5) for i in range(100)]
    pieces = parse_results([{"alternatives": [{"transcript": "x", "words": long}]}])
    assert [len(s["words"]) for s in pieces] == [40, 40, 20]  # never longer than 40 words
    assert sum(len(s["words"]) for s in segments) == 5  # no word lost


def test_durations_and_results_become_our_segments_on_a_shifted_timeline():
    assert seconds("1.200s") == 1.2 and seconds(None) == 0.0 and seconds("0s") == 0.0
    results = [
        {"alternatives": [{"transcript": "שלום עולם", "words": [
            {"startOffset": "0.500s", "endOffset": "1s", "word": "שלום"}, {"endOffset": "1.800s", "word": "עולם"}]}]},
        {"alternatives": [{"transcript": "בלי מילים"}], "resultEndOffset": "3s"},  # text, no words
        {"alternatives": [{"transcript": ""}]},  # nothing
        {},
    ]
    segments = parse_results(results, shift=10.0)
    assert segments[0] == {"start": 10.5, "end": 11.8, "text": "שלום עולם", "words": [
        {"start": 10.5, "end": 11.0, "word": "שלום"}, {"start": 11.0, "end": 11.8, "word": "עולם"}]}  # the missing start is repaired
    assert segments[1] == {"start": 11.8, "end": 13.0, "text": "בלי מילים", "words": []}
    assert len(segments) == 2


# ---------------------------------------------------------------- short audio: inline, no bucket


def test_short_audio_goes_inline_in_pieces_cut_at_a_pause_and_leaves_nothing_in_the_cloud(tmp_path, ctx, fake, silences):
    silences.append((50.0, 52.0))
    t, _ = build(fake, ctx)
    wav, out = make_wav(tmp_path / "a.wav", 90.0), tmp_path / "t.json"
    transcript = t.transcribe(wav, out)

    calls = fake.requests("POST", ":recognize")
    assert len(calls) == 2  # 90 s: two pieces, cut in the pause at 51 s
    body = json.loads(calls[0][3])
    assert body["config"]["model"] == "chirp_3" and body["config"]["languageCodes"] == ["iw-IL"]
    assert body["config"]["features"] == {"enableWordTimeOffsets": True}
    assert [c[1].split("/v2/")[0] for c in calls] == ["https://eu-speech.googleapis.com"] * 2
    assert [round(s["words"][0]["start"], 1) for s in transcript.segments] == [0.5, 51.5]  # the second piece shifted
    assert not fake.requests("POST", "upload") and not fake.objects  # nothing went to the bucket
    saved = load_valid(out)  # the same schema the local engine writes
    assert saved is not None and saved.language == "he" and saved.duration == 90.0
    assert json.loads(out.read_text(encoding="utf-8"))["engine"] == "google"


def test_the_glossary_phrases_are_built_without_boost_but_google_refuses_them_with_word_timestamps(tmp_path, ctx, fake, silences):
    t, _ = build(fake, ctx, use_phrases=True)
    phrases = t._recognition_config()["adaptation"]["phraseSets"][0]["inlinePhraseSet"]["phrases"]
    assert [p["value"] for p in phrases] == ["הרב מיטלמן", "הרב שואקה", "בית הלוי"] and all("boost" not in p for p in phrases)
    with pytest.raises(PermanentError, match="404"):  # what the real chirp_3 does (checked live 2026-11-25)
        t.transcribe(make_wav(tmp_path / "a.wav", 30.0), tmp_path / "t.json")


def test_phrases_are_not_sent_by_default_because_google_refuses_them_with_word_timestamps(tmp_path, ctx, fake, silences):
    t, _ = build(fake, ctx)
    t.transcribe(make_wav(tmp_path / "a.wav", 30.0), tmp_path / "t.json")
    config = json.loads(fake.requests("POST", ":recognize")[0][3])["config"]
    assert "adaptation" not in config and config["features"] == {"enableWordTimeOffsets": True}


def test_a_finished_transcript_is_returned_without_a_request(tmp_path, ctx, fake, silences):
    t, _ = build(fake, ctx)
    wav, out = make_wav(tmp_path / "a.wav", 30.0), tmp_path / "t.json"
    t.transcribe(wav, out)
    before = len(fake.calls)
    t.transcribe(wav, out)
    assert len(fake.calls) == before


def test_an_edge_window_of_a_lesson_works_like_the_filter_sample(tmp_path, ctx, fake, silences):
    t, _ = build(fake, ctx)
    wav = make_wav(tmp_path / "audio.edge1.wav", 300.0)  # five minutes: inline
    out = tmp_path / "work" / "transcript.edge1.json"
    out.parent.mkdir()
    t.transcribe(wav, out)
    assert not fake.requests("POST", "batchRecognize") and out.is_file()


# ---------------------------------------------------------------- long audio: bucket, batch, waiting


def test_a_lesson_is_sent_in_pieces_waited_for_merged_and_cleaned_up(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    t, _ = build(fake, ctx)
    work = tmp_path / "work" / "BM-2026-0001"
    work.mkdir(parents=True)
    wav, out = make_wav(work / "audio.wav", 2400.0), work / "transcript.json"

    with pytest.raises(StillProcessing) as waiting:
        t.transcribe(wav, out)
    assert waiting.value.retry_in == 30.0 and not out.exists()
    assert len(fake.operations) == 3 and len(fake.objects) == 3  # all pieces sent at once

    transcript, _ = finish(t, wav, out)
    starts = [round(s["words"][0]["start"], 1) for s in transcript.segments]
    assert {0.5, 896.5, 1796.5} <= set(starts) and starts == sorted(starts)  # each piece shifted by its start
    assert len(transcript.segments) > 100  # sentences, not one segment per piece as chirp_3 returns them
    assert len(fake.operations) == 3  # polling never sent anything again
    assert fake.objects == {}  # the bucket is empty again
    assert not (work / "transcript.stt").exists()  # the working folder is gone
    assert load_valid(out).duration == 2400.0
    bodies = [json.loads(c[3]) for c in fake.requests("POST", "batchRecognize")]
    assert all(b["files"][0]["uri"].startswith("gs://bkt/BM-2026-0001-") and "processingStrategy" not in b for b in bodies)

    before = len(fake.calls)
    t.transcribe(wav, out)
    assert len(fake.calls) == before  # done once, never again


def test_dynamic_batching_is_requested_and_the_waits_are_long(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    t, _ = build(fake, ctx, dynamic_batch=True, poll_seconds=30.0)
    wav = make_wav(tmp_path / "audio.wav", 2400.0)
    with pytest.raises(StillProcessing) as waiting:
        t.transcribe(wav, tmp_path / "transcript.json")
    assert waiting.value.retry_in == 600.0
    assert all(json.loads(c[3])["processingStrategy"] == "DYNAMIC_BATCHING" for c in fake.requests("POST", "batchRecognize"))


def test_a_restart_while_google_works_sends_nothing_twice(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    first, _ = build(fake, ctx)
    with pytest.raises(StillProcessing):
        first.transcribe(wav, out)
    second, _ = build(fake, ctx)  # a new process: only the files and the database remain
    transcript, _ = finish(second, wav, out)
    assert len(fake.requests("POST", "batchRecognize")) == 3 and len(transcript.segments) > 100
    assert len(fake.requests("POST", "upload")) == 3


def test_a_lost_answer_is_found_again_and_not_paid_for_twice(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    t, _ = build(fake, ctx)
    # Google started the first piece, then the answer was lost (the process "died" before noting it).
    fake.inject(lambda m, u, h, b: m == "POST" and "batchRecognize" in u, NetworkDown("network problem"), after=True)
    with pytest.raises(NetworkDown):
        t.transcribe(wav, out)
    assert len(fake.operations) == 1

    t2, _ = build(fake, ctx)
    finish(t2, wav, out)
    assert len(fake.operations) == 3  # the first one was adopted, not sent again


def test_a_request_that_never_arrived_is_sent_again(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    t, _ = build(fake, ctx)
    fake.inject(lambda m, u, h, b: m == "POST" and "batchRecognize" in u, NetworkDown("network problem"))
    with pytest.raises(NetworkDown):
        t.transcribe(wav, out)
    assert len(fake.operations) == 0
    finish(build(fake, ctx)[0], wav, out)
    assert len(fake.operations) == 3


def test_a_google_side_failure_resends_only_that_piece(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    fake.fail_with["p1.a1.flac"] = {"code": 14, "message": "unavailable"}
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    t, _ = build(fake, ctx)
    with pytest.raises(StillProcessing):
        t.transcribe(wav, out)
    with pytest.raises(RetryableError, match="code 14"):
        t.transcribe(wav, out)
    transcript, _ = finish(t, wav, out)
    assert len(transcript.segments) > 100 and len(fake.operations) == 4  # three pieces plus one resent
    assert any(name.endswith("p1.a2.flac") for name in (json.loads(c[3])["files"][0]["uri"] for c in fake.requests("POST", "batchRecognize")))


def test_a_piece_google_refuses_halts_instead_of_trying_forever(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    fake.fail_with["p0.a1.flac"] = {"code": 3, "message": "bad audio"}
    t, _ = build(fake, ctx)
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    with pytest.raises(StillProcessing):
        t.transcribe(wav, out)
    with pytest.raises(PermanentError, match="code 3"):
        t.transcribe(wav, out)


# ---------------------------------------------------------------- word times that cannot be trusted (seen live)


def word(text, a, b):
    return {"word": text, "start": a, "end": b}


def test_repair_keeps_time_moving_forward_and_never_changes_the_words():
    live = [  # the patterns of the first real lesson
        word("a", 311.6, 312.5), word("b", 312.5, 313.2), word("כמו", 313.8, 262.8), word("רבי", 262.8, 263.1),
        word("עקיבא", 263.1, 263.6), word("כמו", 315.5, 315.6), word("לא", 677.0, 0.0), word("אחרים", 677.0, 677.5),
    ]
    fixed = google_stt.repair_word_times(live)
    assert [w["word"] for w in fixed] == [w["word"] for w in live]
    assert all(w["end"] >= w["start"] for w in fixed)
    assert all(b["start"] >= a["end"] - 1e-9 for a, b in zip(fixed, fixed[1:]))  # nothing goes back in time
    assert [(w["start"], w["end"]) for w in fixed[2:5]] == [(313.2, 313.2)] * 3  # no time of their own
    assert max(b["start"] - a["end"] for a, b in zip(fixed, fixed[1:])) < 400  # the 51 s phantom pause is gone
    assert fixed[5] == word("כמו", 315.5, 315.6)  # good words are untouched


def test_repair_keeps_words_inside_the_piece_and_is_a_no_op_on_clean_input():
    clean = [word("a", 0.0, 0.5), word("b", 0.5, 1.0), word("c", 1.4, 1.9)]
    assert google_stt.repair_word_times(clean, limit=10.0) == clean
    far = google_stt.repair_word_times([word("a", 5.0, 99.0)], limit=10.0)
    assert far == [word("a", 5.0, 10.0)]
    assert google_stt.repair_word_times([]) == []


def test_a_lesson_with_glitched_word_times_comes_out_ordered_and_complete(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    fake.glitch = True
    t, _ = build(fake, ctx)
    transcript, _ = finish(t, make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json")
    words = [w for s in transcript.segments for w in s["words"]]
    assert all(w["end"] >= w["start"] for w in words)
    assert all(b["start"] >= a["end"] - 1e-9 for a, b in zip(words, words[1:]))
    assert max(b["start"] - a["end"] for a, b in zip(words, words[1:])) < 5.0  # no phantom pause
    assert sum(1 for w in words if w["word"].startswith("מילה")) == len(words)  # no word dropped


# ---------------------------------------------------------------- a piece that comes back empty


def empty_first_piece(fake, answers):
    original = fake._default_results

    def results(uri):
        if uri.endswith("p0.a1.flac") and "first" in answers:
            return []
        if uri.endswith("p0.a2.flac") and "second" in answers:
            return []
        return original(uri)

    fake.results = results


def test_an_empty_piece_is_sent_once_more_and_then_the_lesson_goes_on(tmp_path, ctx, fake, silences):
    silences.extend(LESSON)
    empty_first_piece(fake, {"first"})
    t, _ = build(fake, ctx)
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    with pytest.raises(StillProcessing):
        t.transcribe(wav, out)
    with pytest.raises(RetryableError, match="only 0 words"):
        t.transcribe(wav, out)
    transcript, _ = finish(t, wav, out)
    assert len(fake.operations) == 4  # three pieces plus the one that was sent again
    assert any(w["start"] < 100 for s in transcript.segments for w in s["words"])  # the first minutes are there


def test_a_piece_that_is_empty_twice_is_kept_as_silence(tmp_path, ctx, fake, silences, caplog):
    silences.extend(LESSON)
    empty_first_piece(fake, {"first", "second"})
    t, _ = build(fake, ctx)
    wav, out = make_wav(tmp_path / "audio.wav", 2400.0), tmp_path / "transcript.json"
    with pytest.raises(StillProcessing):
        t.transcribe(wav, out)
    with pytest.raises(RetryableError):
        t.transcribe(wav, out)
    transcript, _ = finish(t, wav, out)  # no endless loop, no halt
    assert not any(w["start"] < 890 for s in transcript.segments for w in s["words"])
    assert len(fake.operations) == 4 and "kept as it is" in caplog.text


# ---------------------------------------------------------------- Google's errors, in our classes


def recognize(fake):
    return lambda m, u, h, b: ":recognize" in u


def short(tmp_path, ctx, fake):
    t, token = build(fake, ctx)
    return t, token, make_wav(tmp_path / "a.wav", 30.0), tmp_path / "t.json"


@pytest.mark.parametrize("status,text,message,expected,hint", [
    (403, "PERMISSION_DENIED", "Billing account for project 1 is not enabled", PermanentError, "Billing"),
    (403, "PERMISSION_DENIED", "Cloud Speech-to-Text API has not been used in project 1", PermanentError, "Enable"),
    (403, "PERMISSION_DENIED", "caller lacks permission", PermanentError, "may not use"),
    (400, "INVALID_ARGUMENT", "bad audio", PermanentError, "400"),
    (429, "RESOURCE_EXHAUSTED", "quota", RetryableError, "429"),
    (503, "UNAVAILABLE", "try later", RetryableError, "503"),
])
def test_google_errors_become_the_right_class(tmp_path, ctx, fake, silences, status, text, message, expected, hint):
    t, _, wav, out = short(tmp_path, ctx, fake)
    fake.inject(recognize(fake), failure(status, text, message))
    with pytest.raises(expected, match=hint):
        t.transcribe(wav, out)


def test_a_refused_token_is_refreshed_once_and_the_call_goes_through(tmp_path, ctx, fake, silences):
    t, token, wav, out = short(tmp_path, ctx, fake)
    fake.inject(recognize(fake), failure(401, "UNAUTHENTICATED"))
    assert t.transcribe(wav, out).segments and token.invalidated == 1


def test_a_token_that_stays_refused_is_an_auth_error(tmp_path, ctx, fake, silences):
    t, token, wav, out = short(tmp_path, ctx, fake)
    for _ in range(2):
        fake.inject(recognize(fake), failure(401, "UNAUTHENTICATED"))
    with pytest.raises(AuthError):
        t.transcribe(wav, out)


def test_no_connection_is_network_down(tmp_path, ctx, fake, silences):
    t, _, wav, out = short(tmp_path, ctx, fake)
    fake.inject(recognize(fake), NetworkDown("network problem"))
    with pytest.raises(NetworkDown):
        t.transcribe(wav, out)


def test_without_a_project_it_refuses_to_start(ctx, fake):
    with pytest.raises(PermanentError, match="project_id"):
        GoogleSpeechTranscriber(TranscribeConfig(engine="google"), fake, Token(), ctx.actions)


# ---------------------------------------------------------------- the settings


def test_the_engine_is_local_unless_the_config_says_google(tmp_path):
    assert load_config(None, tmp_path).transcribe.engine == "local"
    path = tmp_path / "c.toml"
    path.write_text('[transcribe]\nengine = "google"\n[transcribe.google]\nproject_id = "p"\nbucket = "b"\n'
                    'dynamic_batch = true\npiece_minutes = 12\nextra_phrases = ["אלף", "בית"]\n', encoding="utf-8")
    cfg = load_config(path, tmp_path).transcribe
    assert cfg.engine == "google" and cfg.google.project_id == "p" and cfg.google.dynamic_batch is True
    assert cfg.google.piece_minutes == 12.0 and cfg.google.extra_phrases == ("אלף", "בית")
    assert cfg.google.location == "eu" and cfg.google.model == "chirp_3" and cfg.google.language == "iw-IL"


@pytest.mark.parametrize("text", ['[transcribe]\nengine = "azure"\n', '[transcribe.google]\nlocation = "asia"\n'])
def test_a_wrong_engine_or_location_is_refused_at_load(tmp_path, text):
    path = tmp_path / "c.toml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="must be one of"):
        load_config(path, tmp_path)


# ---------------------------------------------------------------- the orchestrator waits without using attempts


def test_waiting_for_google_uses_no_attempts_and_says_so_once(ctx, clock):
    from shiur.fakes.seed import seed_fake_lessons
    from shiur.models import State
    from shiur.orchestrator import Orchestrator
    from shiur.steps.fake_steps import build_fake_steps

    seed_fake_lessons(ctx.db, 1)
    real, runs = build_fake_steps()[State.DISCOVERED], []

    def step(c, lesson):
        runs.append(1)
        if len(runs) <= 8:  # far more waits than max_attempts (3 here)
            raise StillProcessing("Google is still transcribing 2 of 3 pieces", retry_in=45.0)
        return real(c, lesson)

    steps = dict(build_fake_steps())
    steps[State.DISCOVERED] = step
    orch = Orchestrator(ctx, steps, ctx.cfg.retry)
    lesson_id = ctx.db.list_lessons()[0].id
    for _ in range(8):
        orch.run_once()
        lesson = ctx.db.get_lesson(lesson_id)
        assert round(lesson.next_retry_at - clock()) == 45
        clock.advance(45)
    assert (lesson.state, lesson.status, lesson.attempts) == (State.DISCOVERED, "active", 0)
    assert [e["kind"] for e in ctx.db.events(lesson_id, limit=100)].count("waiting") == 1
    orch.run_until_idle()
    assert ctx.db.get_lesson(lesson_id).state != State.DISCOVERED  # Google finished: the lesson goes on
