"""The Phase 0 scripts cannot be run here (no iPhone, no FFmpeg, no speech model), so everything
that does not need them is tested: argument building, arithmetic, error wording, and the
copy-and-resume logic against an in-memory fake phone."""

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent.parent / "tools"


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up here while it is being executed
    spec.loader.exec_module(module)
    return module


spike = load("spike_afc")
encode = load("bench_encode")
transcribe = load("bench_transcribe")


# ---------------------------------------------------------------- spike_afc


def test_resume_offset_rules():
    assert spike.plan_resume(None, 100) == 0
    assert spike.plan_resume(0, 100) == 0
    assert spike.plan_resume(40, 100) == 40
    assert spike.plan_resume(100, 100) == 100
    assert spike.plan_resume(101, 100) == 0  # longer than the original: cannot be trusted


def test_human_sizes_and_masked_device_id():
    assert spike.human(512) == "512 B" and spike.human(3.6e9).endswith("GB")
    assert spike.mask_udid("00008150-001234567890ABCD") == "...ABCD" and spike.mask_udid(None) == "?"


def test_phone_errors_get_plain_instructions():
    PasswordRequiredError = type("PasswordRequiredError", (Exception,), {})
    Child = type("SomethingElse", (PasswordRequiredError,), {})  # found through the base class
    assert "locked" in spike.friendly_error(Child())
    assert "Trust" in spike.friendly_error(type("NotTrustedError", (Exception,), {})())
    assert spike.friendly_error(ValueError("x")) is None


def test_report_masks_the_windows_user_name(monkeypatch, capsys):
    monkeypatch.setenv("USERNAME", "someuser")
    say = spike.Report()
    say(r"C:\Users\someuser\Desktop")
    assert say.lines == [r"C:\Users\<user>\Desktop"]


class FakePhone:
    """Stands in for pymobiledevice3's AfcService: same async calls, data in memory."""

    def __init__(self, data: bytes) -> None:
        self.data, self.reads, self.opened, self.closed = data, [], 0, 0

    async def fopen(self, path, mode="r"):
        self.opened += 1
        return 7

    async def pread(self, handle, size, offset):
        self.reads.append(offset)
        return self.data[offset : offset + size]

    async def fclose(self, handle):
        self.closed += 1


def make_video(size):
    return spike.Video("/DCIM/100APPLE/IMG_0001.MOV", size, spike.datetime(2026, 11, 12))


def copy(phone, video, dest, limit=None):
    return asyncio.run(spike.copy_with_resume(phone, spike.Report(), video, dest, limit))


@pytest.fixture
def clip():
    return bytes(range(256)) * 40_000  # 10.24 MB, spans three 4 MB chunks


def test_a_full_copy_matches_the_phone(tmp_path, clip):
    phone = FakePhone(clip)
    assert copy(phone, make_video(len(clip)), tmp_path) is True
    assert (tmp_path / "IMG_0001.MOV").read_bytes() == clip
    assert not (tmp_path / "IMG_0001.MOV.part").exists()
    assert phone.opened == phone.closed == 1


def test_an_interrupted_copy_resumes_instead_of_starting_over(tmp_path, clip):
    video = make_video(len(clip))
    first = FakePhone(clip)
    assert copy(first, video, tmp_path, limit=5 * 1024 * 1024) is False  # stopped on purpose
    partial = (tmp_path / "IMG_0001.MOV.part").stat().st_size
    assert 0 < partial < len(clip)

    second = FakePhone(clip)
    assert copy(second, video, tmp_path) is True
    assert second.reads[0] == partial  # continued exactly where it stopped
    assert (tmp_path / "IMG_0001.MOV").read_bytes() == clip
    assert first.opened == first.closed and second.opened == second.closed  # handles always closed


def test_a_partial_file_longer_than_the_original_is_discarded(tmp_path, clip):
    (tmp_path / "IMG_0001.MOV.part").write_bytes(b"x" * (len(clip) + 10))
    assert copy(FakePhone(clip), make_video(len(clip)), tmp_path) is True
    assert (tmp_path / "IMG_0001.MOV").read_bytes() == clip


def test_a_phone_that_stops_sending_is_an_error_and_keeps_the_partial_file(tmp_path, clip):
    class Cuts(FakePhone):
        async def pread(self, handle, size, offset):
            return b"" if offset >= 4 * 1024 * 1024 else await super().pread(handle, size, offset)

    phone = Cuts(clip)
    with pytest.raises(RuntimeError, match="no data"):
        copy(phone, make_video(len(clip)), tmp_path)
    assert phone.closed == 1
    assert (tmp_path / "IMG_0001.MOV.part").stat().st_size == 4 * 1024 * 1024


def test_newest_video_is_first():
    older, newer = make_video(1), spike.Video("/DCIM/x/B.MOV", 2, spike.datetime(2026, 11, 13))
    assert spike.newest_first([older, newer])[0] is newer


# ---------------------------------------------------------------- bench_encode


def test_encode_commands_cut_the_excerpt_before_decoding():
    v = encode.VARIANTS["libx264"]
    cmd = encode.build_command("ffmpeg", "in.mov", v, 60, 120, "out.mp4")
    assert cmd.index("-ss") < cmd.index("-i") and cmd[cmd.index("-t") + 1] == "120"
    assert "-an" in cmd and cmd[-1] == "out.mp4"
    assert cmd[cmd.index("-vf") + 1] == encode.FINAL_FILTER


def test_hardware_decode_options_come_before_the_input():
    cmd = encode.build_command("ffmpeg", "in.mov", encode.VARIANTS["qsv-hardware-decode"], 0, 10, "o.mp4")
    assert cmd.index("-hwaccel") < cmd.index("-i")
    assert "h264_qsv" in cmd


def test_the_audio_variant_has_no_video():
    cmd = encode.build_command("ffmpeg", "in.mov", encode.VARIANTS["audio-chain"], 0, 10, "o.m4a")
    assert "-vn" in cmd and "-an" not in cmd and "-vf" not in cmd
    assert any("loudnorm" in part for part in cmd)


def test_every_variant_builds_a_command():
    for variant in encode.VARIANTS.values():
        assert encode.build_command("ffmpeg", "i", variant, 0, 1, "o")[0] == "ffmpeg"


def test_speed_arithmetic():
    assert encode.speed_of(120, 60) == 2.0 and encode.speed_of(120, 0) == 0.0
    assert encode.minutes_for_one_hour(2.0) == 30.0 and encode.minutes_for_one_hour(0) is None


def test_encoders_are_read_from_ffmpeg_output():
    listing = (
        "Encoders:\n V..... = Video\n ------\n"
        " V....D libx264              libx264 H.264 / AVC\n"
        " V....D h264_qsv             H.264 / AVC (Intel Quick Sync Video acceleration)\n"
        " A....D aac                  AAC\n"
    )
    assert {"libx264", "h264_qsv", "aac"} <= encode.available_encoders(listing)


def test_results_are_formatted_for_a_person():
    ok = encode.format_result(encode.Result("libx264", True, 60, 2.0, 50_000_000))
    assert "2.00x realtime" in ok and "30 min" in ok and "50 MB" in ok
    assert "FAILED" in encode.format_result(encode.Result("qsv", False, message="no device"))


# ---------------------------------------------------------------- bench_transcribe


def test_audio_is_extracted_as_16khz_mono():
    cmd = transcribe.extract_audio_command("ffmpeg", "in.mov", 300, 300, "o.wav")
    assert cmd.index("-ss") < cmd.index("-i") and "16000" in cmd and "-vn" in cmd
    assert cmd[cmd.index("-ac") + 1] == "1"


def test_transcription_speed_and_verdicts_follow_the_plan():
    assert transcribe.realtime_factor(300, 150) == 2.0 and transcribe.realtime_factor(300, 0) == 0.0
    assert transcribe.hours_to_transcribe(2.0) == 0.5
    assert transcribe.verdict(1.5).startswith("FAST")  # one hour of audio in 40 minutes
    assert transcribe.verdict(0.8).startswith("ACCEPTABLE")  # 75 minutes
    assert transcribe.verdict(0.5).startswith("TOO SLOW")  # two hours
    assert transcribe.verdict(0) == "no result"


def test_summary_lines_state_the_projection():
    lines = transcribe.format_summary("some/model", 12, 300, 600, 900)
    text = "\n".join(lines)
    assert "0.50x realtime" in text and "one hour of audio would take about 120 minutes" in text
    assert "TOO SLOW" in text
