import json
import subprocess
from types import SimpleNamespace as NS

import pytest

from shiur.config import TranscribeConfig
from shiur.errors import PermanentError, RetryableError
from shiur.transcribe import audio
from shiur.transcribe.audio import build_command, extract
from shiur.transcribe.faster_whisper_local import FasterWhisperTranscriber, load_valid, step_accepted  # noqa: F401

from pathlib import Path


def test_command_is_a_16k_mono_wav_with_fast_seek_and_a_duration():
    cmd = build_command("ffmpeg", Path("a.mov"), Path("o.wav"), 60.0, 180.0)
    assert cmd[cmd.index("-ss") + 1] == "60.000" and cmd.index("-ss") < cmd.index("-i")
    assert cmd[cmd.index("-t") + 1] == "120.000"
    assert cmd[cmd.index("-ar") + 1] == "16000" and cmd[cmd.index("-ac") + 1] == "1"
    assert "-ss" not in build_command("ffmpeg", Path("a.mov"), Path("o.wav"), None, None)


@pytest.fixture
def fake_ffmpeg(monkeypatch):
    """Stands in for the ffmpeg program: records the call and writes (or fails to write) the output."""
    state = NS(calls=[], returncode=0, stderr="", write=True)
    monkeypatch.setattr(audio.shutil, "which", lambda name: "ffmpeg")

    def run(cmd, **kw):
        state.calls.append(cmd)
        if state.write:
            write_wav(Path(cmd[-1]))
        return subprocess.CompletedProcess(cmd, state.returncode, "", state.stderr)

    monkeypatch.setattr(audio.subprocess, "run", run)
    return state


def test_extract_writes_atomically_and_skips_when_done(tmp_path, fake_ffmpeg):
    video = tmp_path / "v.mov"
    video.write_bytes(b"x")
    out = tmp_path / "w" / "a.wav"
    assert extract(video, out) == out and out.stat().st_size > 44
    assert not list(out.parent.glob("*.tmp.wav"))
    extract(video, out)
    assert len(fake_ffmpeg.calls) == 1  # the second call did no work


def test_a_failed_extract_leaves_no_partial_file(tmp_path, fake_ffmpeg):
    video = tmp_path / "v.mov"
    video.write_bytes(b"x")
    fake_ffmpeg.returncode, fake_ffmpeg.stderr = 1, "boom"
    with pytest.raises(RetryableError):
        extract(video, tmp_path / "a.wav")
    assert list(tmp_path.glob("*.wav")) == []


def test_no_audio_track_is_permanent(tmp_path, fake_ffmpeg):
    video = tmp_path / "v.mov"
    video.write_bytes(b"x")
    fake_ffmpeg.returncode, fake_ffmpeg.write = 1, False
    fake_ffmpeg.stderr = "Stream map '0:a:0' matches no streams."
    with pytest.raises(PermanentError):
        extract(video, tmp_path / "a.wav")


def test_missing_video_ffmpeg_and_bad_window(tmp_path, monkeypatch):
    with pytest.raises(PermanentError):
        extract(tmp_path / "none.mov", tmp_path / "a.wav")
    video = tmp_path / "v.mov"
    video.write_bytes(b"x")
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    with pytest.raises(PermanentError):
        extract(video, tmp_path / "a.wav")
    with pytest.raises(ValueError):
        extract(video, tmp_path / "b.wav", 50.0, 10.0)


def write_wav(path, seconds=1):
    import wave

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(bytes(2 * 16000 * seconds))
    return path


# ---------------------------------------------------------------- the transcriber, with a stub model

def seg(start, end, text, words):
    return NS(start=start, end=end, text=f" {text} ", words=[NS(start=a, end=b, word=f" {w}") for a, b, w in words])


class StubModel:
    def __init__(self, fail_after=None):
        self.calls, self.kwargs, self.fail_after = 0, None, fail_after

    def transcribe(self, path, **kwargs):
        self.calls += 1
        self.kwargs = kwargs

        def gen():
            yield seg(0.0, 2.0, "שלום", [(0.0, 1.0, "שלום")])
            if self.fail_after is not None:
                raise MemoryError("killed mid-run")
            yield seg(2.0, 4.0, "עולם", [(2.0, 3.0, "עולם")])

        return gen(), NS(duration=4.5)


def make(model, **cfg):
    built = []

    def factory(c):
        built.append(c)
        return model

    return FasterWhisperTranscriber(TranscribeConfig(**cfg), factory), built


def test_output_matches_the_schema_and_uses_hebrew_settings(tmp_path):
    model = StubModel()
    tr, _ = make(model, initial_prompt="הרב קוק")
    out = tmp_path / "t.json"
    result = tr.transcribe(write_wav(tmp_path / "in.wav"), out)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["language"] == "he" and data["duration"] == 4.5
    assert data["segments"][0] == {"start": 0.0, "end": 2.0, "text": "שלום",
                                   "words": [{"start": 0.0, "end": 1.0, "word": "שלום"}]}
    assert len(result.segments) == 2
    assert model.kwargs["language"] == "he" and model.kwargs["vad_filter"] and model.kwargs["word_timestamps"]
    assert model.kwargs["initial_prompt"] == "הרב קוק"


def test_rerunning_with_an_existing_output_does_no_work(tmp_path):
    model = StubModel()
    tr, built = make(model)
    out = tmp_path / "t.json"
    tr.transcribe(write_wav(tmp_path / "in.wav"), out)
    again = tr.transcribe(write_wav(tmp_path / "in.wav"), out)
    fresh, built2 = make(StubModel())
    fresh.transcribe(write_wav(tmp_path / "in.wav"), out)
    assert model.calls == 1 and len(again.segments) == 2 and built2 == []  # not even loaded


def test_a_kill_mid_run_leaves_no_partial_file(tmp_path):
    tr, _ = make(StubModel(fail_after=1))
    out = tmp_path / "t.json"
    with pytest.raises(MemoryError):
        tr.transcribe(write_wav(tmp_path / "in.wav"), out)
    assert not out.exists() and list(tmp_path.glob("*.tmp")) == []


def test_a_damaged_existing_output_is_recomputed(tmp_path):
    out = tmp_path / "t.json"
    out.write_text('{"language": "he", "segments": [', encoding="utf-8")
    assert load_valid(out) is None
    out.write_text('{"language": "he", "duration": 1, "segments": [{"start": 0}]}', encoding="utf-8")
    assert load_valid(out) is None
    tr, _ = make(StubModel())
    assert len(tr.transcribe(write_wav(tmp_path / "in.wav"), out).segments) == 2


def test_missing_library_is_a_clear_permanent_error(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    with pytest.raises(PermanentError):
        FasterWhisperTranscriber(TranscribeConfig()).transcribe(write_wav(tmp_path / "in.wav"), tmp_path / "t.json")


def test_cli_transcribe_prints_the_path(tmp_path, fake_ffmpeg, monkeypatch, capsys):
    from shiur import cli
    import shiur.transcribe.faster_whisper_local as fw

    monkeypatch.setattr(fw, "_default_model_factory", lambda cfg: StubModel())
    video = tmp_path / "s.mov"
    video.write_bytes(b"x")
    assert cli.main(["--data-dir", str(tmp_path / "d"), "transcribe", str(video), "--from", "60", "--to", "180", "--engine", "local"]) == 0
    out = Path(capsys.readouterr().out.strip())
    assert out.name == "s.60-180.json" and json.loads(out.read_text(encoding="utf-8"))["language"] == "he"


def test_step_transcribes_the_main_recording_and_cleans_up(ctx, monkeypatch):
    from shiur.capture import CaptureProfile
    from shiur.models import State
    from shiur.transcribe.faster_whisper_local import step_accepted
    from test_capture import probe

    import dataclasses
    ctx.cfg = dataclasses.replace(ctx.cfg, transcribe=TranscribeConfig(mode="always"))  # the default is No
    lesson, _ = ctx.db.register_recording("D", "DCIM/a.MOV", 10, 1)
    ctx.db.set_recording_profile(ctx.db.recordings_for(lesson.id)[0]["id"], CaptureProfile.from_ffprobe(probe(), 10))
    work = ctx.cfg.work_dir / lesson.code
    (work / "raw").mkdir(parents=True)
    (work / "raw" / "a.MOV").write_bytes(b"x")
    calls = []
    monkeypatch.setattr(audio, "extract", lambda v, w, s=None, e=None: (calls.append(v), write_wav(w), w)[2])
    ctx.transcriber, _ = make(StubModel())
    result = step_accepted(ctx, lesson)
    assert result.new_state == State.TRANSCRIBED and result.artifacts[0].path.name == "transcript.json"
    assert not (work / "audio.wav").exists()
    step_accepted(ctx, lesson)  # transcript exists: no second extraction
    assert len(calls) == 1


def test_no_audio_track_is_permanent_with_ffmpeg_9_wording(tmp_path, fake_ffmpeg):
    # the real message from FFmpeg 9.0.2 for a file without audio
    video = tmp_path / "v.mov"
    video.write_bytes(b"x")
    fake_ffmpeg.returncode, fake_ffmpeg.write = 1, False
    fake_ffmpeg.stderr = "trailing '?' to the map.\nFailed to set value '0:a:0' for option 'map': Invalid argument"
    with pytest.raises(PermanentError):
        extract(video, tmp_path / "a.wav")
