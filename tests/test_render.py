"""These tests check the TEXT of the FFmpeg commands and the render flow with a fake runner.
They do not prove the filters work in a real FFmpeg (it was not installed): see render.py."""

import re
import subprocess
from pathlib import Path

import pytest

from shiur.capture import CaptureProfile, plan_normalization
from shiur.config import EditConfig
from shiur.edit import audio_chain
from shiur.edit.edl import Edl, Logo, Segment, edl_from_trim, from_json, read_edl, to_json, validate, write_edl
from shiur.edit.render import build_command, build_graph, render, video_norm
from shiur.edit.trim_planner import TrimPlan
from shiur.errors import PermanentError, RetryableError
from test_capture import probe

CFG = EditConfig(fps=30)  # the render itself always gets a concrete rate (the step resolves 0 before)


def plan_for(**kw):
    return plan_normalization(CaptureProfile.from_ffprobe(probe(**kw), 100))


def graph(edl, plans=None, audio=True, **kw):
    plans = plans or {"A": plan_for()}
    return build_graph(edl, plans, {"A": audio}, CFG, {"A": Path("a.mov")}, **kw)


def edl(**kw):
    return Edl((Segment("A", 120.0, 3500.0),), **kw)


def check_labels(filter_complex):
    """Every output label is defined once and used once, except the final [v] and [a]."""
    defined, used = [], []
    for chain in filter_complex.split(";"):
        labels = re.findall(r"\[([^\]]+)\]", chain)
        head = re.match(r"^((?:\[[^\]]+\])+)", chain)
        n_in = len(re.findall(r"\[[^\]]+\]", head.group(1))) if head else 0
        used += [x for x in labels[:n_in] if not re.fullmatch(r"\d+:[va]", x)]
        defined += labels[n_in:]
    assert len(defined) == len(set(defined)), f"label defined twice: {defined}"
    assert set(used) <= set(defined), f"used but never defined: {set(used) - set(defined)}"
    unused = set(defined) - set(used)
    assert unused <= {"v", "a", "ba"} or unused == set(), unused


# ---------------------------------------------------------------- EDL

def test_edl_round_trips_and_is_written_atomically(tmp_path):
    e = edl(intro="i.mp4", outro="o.mp4", logos=(Logo("l.png", 0.02, 0.03, 0.12, 0.9),))
    assert from_json(to_json(e)) == e
    write_edl(tmp_path / "edl.json", e)
    assert read_edl(tmp_path / "edl.json") == e and not list(tmp_path.glob("*.tmp"))
    assert e.body_duration == 3380.0


def test_edl_from_a_trim_plan():
    plan = TrimPlan(33.0, 3500.0, True, True)
    assert edl_from_trim(plan, intro="i.mp4").segments == (Segment("A", 33.0, 3500.0),)


@pytest.mark.parametrize("bad", [
    Edl(()), Edl((Segment("A", 5, 5),)), Edl((Segment("A", -1, 5),)), Edl((Segment("", 1, 5),)),
    Edl((Segment("A", 1, 5),), logos=(Logo("l", 1.5, 0, 0.1),)),
    Edl((Segment("A", 1, 5),), logos=(Logo("l", 0.1, 0.1, 0),)),
])
def test_bad_edl_is_permanent(bad):
    with pytest.raises(PermanentError):
        validate(bad)


def test_unreadable_edl_is_permanent():
    for text in ("{", '{"version": 2, "segments": []}', '{"version": 1}'):
        with pytest.raises(PermanentError):
            from_json(text)


# ---------------------------------------------------------------- filters

def test_a_source_that_already_fits_is_only_retimed_and_squared():
    assert video_norm(plan_for(), CFG) == (
        "fps=30,scale=1920:1080:flags=lanczos,setsar=1,format=yuv420p,"
        "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"
    )


def test_4k_60fps_is_reduced_to_30_before_scaling():
    chain = video_norm(plan_for(width=3840, height=2160, fps="60/1"), CFG)
    assert chain.startswith("fps=30,scale=1920:1080")


def test_hdr_is_tonemapped_to_bt709_before_scaling():
    chain = video_norm(plan_for(transfer="arib-std-b67", pix_fmt="yuv420p10le"), CFG)
    assert "tonemap=tonemap=hable" in chain and chain.index("tonemap") < chain.index(",scale=")


def test_portrait_is_padded_never_cropped():
    chain = video_norm(plan_for(width=1080, height=1920), CFG)
    assert "force_original_aspect_ratio=decrease" in chain and "pad=1920:1080:(ow-iw)/2:(oh-ih)/2" in chain
    assert "crop" not in chain


# ---------------------------------------------------------------- graph

def test_plain_graph_trims_normalises_cleans_and_measures():
    inputs, g, maps = graph(edl())
    assert inputs == [Path("a.mov")] and maps == ["-map", "[v]", "-map", "[a]"]
    assert "[0:v]trim=start=120.000:end=3500.000,setpts=PTS-STARTPTS," in g
    assert "[0:a]atrim=start=120.000:end=3500.000" in g
    assert "highpass=f=80,afftdn=nr=12" in g and "loudnorm=I=-14:TP=-1.5" in g
    check_labels(g)


def test_second_pass_uses_the_measured_values():
    m = audio_chain.Measured(-23.1, -4.0, 7.0, -33.5, 0.4)
    _, g, _ = graph(edl(), measured=m)
    assert "measured_I=-23.1" in g and "measured_thresh=-33.5" in g and "offset=0.4" in g and "linear=true" in g


def test_intro_outro_and_logos_are_joined_in_order():
    e = edl(intro="i.mp4", outro="o.mp4", logos=(Logo("l1.png", 0.02, 0.03, 0.12, 0.9), Logo("l2.png", 0.8, 0.03, 0.1)))
    inputs, g, _ = graph(e)
    assert inputs == [Path("a.mov"), Path("l1.png"), Path("l2.png"), Path("i.mp4"), Path("o.mp4")]
    assert "overlay=x=38:y=32" in g and "overlay=x=1536:y=32" in g  # fractions of 1920 x 1080
    assert "[introv][introa][bv2][ba][outrov][outroa]concat=n=3:v=1:a=1[v][a]" in g
    check_labels(g)


def test_missing_audio_gets_silence_of_the_same_length():
    _, g, _ = graph(edl(), audio=False)
    assert "anullsrc=r=48000:cl=stereo,atrim=duration=3380.000" in g and "[0:a]" not in g


def test_two_segments_are_concatenated():
    e = Edl((Segment("A", 0.0, 100.0), Segment("A", 200.0, 300.0)))
    _, g, _ = graph(e)
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[bv0][ba0]" in g
    check_labels(g)


def test_audio_only_graph_for_the_measurement_has_no_video():
    _, g, maps = graph(edl(intro="i.mp4"), audio_only=True)
    assert "[0:v]" not in g and "concat=n=1:v=0:a=1[ba0]" in g and maps == ["-map", "[ba]"]
    check_labels(g)


def test_unknown_source_is_permanent():
    with pytest.raises(PermanentError):
        build_graph(Edl((Segment("B", 0, 5),)), {"A": plan_for()}, {"A": True}, CFG, {"A": Path("a.mov")})


def test_command_encoders():
    inputs, g, maps = graph(edl())
    qsv = build_command("ffmpeg", inputs, g, maps, Path("o.mp4"), CFG, "h264_qsv")
    x264 = build_command("ffmpeg", inputs, g, maps, Path("o.mp4"), CFG, "libx264")
    assert "h264_qsv" in qsv and "-global_quality" in qsv and "+faststart" in qsv and "-crf" not in qsv
    assert "libx264" in x264 and "-crf" in x264 and qsv[-1] == "o.mp4"
    assert build_command("ffmpeg", inputs, g, maps, Path("o"), CFG, None)[-4:] == ["-vn", "-f", "null", "-"]


def test_loudness_measurement_is_read_from_ffmpeg_output():
    stderr = 'noise\n{\n "input_i" : "-23.10",\n "input_tp" : "-4.00",\n "input_lra" : "7.00",\n' \
             ' "input_thresh" : "-33.50",\n "output_i" : "-14.0",\n "target_offset" : "0.40"\n}\n'
    m = audio_chain.parse_measured(stderr)
    assert (m.input_i, m.target_offset) == (-23.1, 0.4)
    with pytest.raises(RetryableError):
        audio_chain.parse_measured("nothing useful")


# ---------------------------------------------------------------- render flow (fake ffmpeg)

LOUD = '{"input_i":"-20","input_tp":"-3","input_lra":"5","input_thresh":"-30","target_offset":"0.1"}'


class FakeFfmpeg:
    def __init__(self, fail_encoders=()):
        self.calls, self.fail_encoders = [], set(fail_encoders)

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if cmd[-1] == "-":  # measurement
            return subprocess.CompletedProcess(cmd, 0, "", f"log\n{LOUD}\n")
        encoder = cmd[cmd.index("-c:v") + 1]
        if encoder in self.fail_encoders:
            return subprocess.CompletedProcess(cmd, 1, "", "Error initializing the encoder")
        Path(cmd[-1]).write_bytes(b"video")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def do_render(tmp_path, runner, e=None):
    return render(e or edl(intro="i.mp4"), {"A": Path("a.mov")}, {"A": plan_for()}, {"A": True},
                  tmp_path / "out" / "final.mp4", CFG, run=runner, which=lambda n: "ffmpeg",
                  probe_duration=lambda p: 6.5)


def test_render_measures_then_encodes_and_reports_durations(tmp_path):
    ff = FakeFfmpeg()
    result = do_render(tmp_path, ff)
    assert (result.intro_duration, result.body_duration) == (6.5, 3380.0)
    assert len(ff.calls) == 2 and "measured_I=-20.0" in " ".join(ff.calls[1])
    assert result.path.read_bytes() == b"video" and not list(result.path.parent.glob("*.tmp.mp4"))


def test_quick_sync_failure_falls_back_to_software_encoding(tmp_path):
    ff = FakeFfmpeg(fail_encoders={"h264_qsv"})
    do_render(tmp_path, ff)
    assert [c[c.index("-c:v") + 1] for c in ff.calls[1:]] == ["h264_qsv", "libx264"]


def test_both_encoders_failing_is_retryable_and_leaves_no_output(tmp_path):
    ff = FakeFfmpeg(fail_encoders={"h264_qsv", "libx264"})
    with pytest.raises(RetryableError):
        do_render(tmp_path, ff)
    assert list((tmp_path / "out").glob("*")) == []


def test_rerendering_an_untouched_output_does_nothing_but_a_changed_one_is_redone(tmp_path):
    ff = FakeFfmpeg()
    do_render(tmp_path, ff)
    do_render(tmp_path, ff)
    assert len(ff.calls) == 2
    (tmp_path / "out" / "final.mp4").write_bytes(b"damaged")
    do_render(tmp_path, ff)
    assert len(ff.calls) == 4


def test_missing_ffmpeg_is_permanent(tmp_path):
    with pytest.raises(PermanentError):
        render(edl(), {"A": Path("a.mov")}, {"A": plan_for()}, {"A": True}, tmp_path / "o.mp4", CFG,
               which=lambda n: None, probe_duration=lambda p: 0.0)


def test_a_silent_body_skips_loudness_levelling():
    # found with a real FFmpeg: silence measures as -inf and loudnorm refuses "measured_I=-inf"
    m = audio_chain.parse_measured('{"input_i":"-inf","input_tp":"-inf","input_lra":"0.00","input_thresh":"-70.00","target_offset":"inf"}')
    assert m.silent
    _, g, _ = graph(edl(), audio=False, measured=m)
    assert "measured_I" not in g and "[ba0]highpass=f=80,afftdn=nr=12,anull[ba]" in g
    assert not audio_chain.Measured(-23.0, -4.0, 7.0, -33.0, 0.4).silent


def test_output_is_tagged_bt709():
    inputs, g, maps = graph(edl())
    cmd = build_command("ffmpeg", inputs, g, maps, Path("o.mp4"), CFG, "libx264")
    assert cmd[cmd.index("-color_trc") + 1] == "bt709" and cmd[cmd.index("-colorspace") + 1] == "bt709"


def test_a_different_edit_list_is_rendered_again_even_if_the_old_output_is_intact(tmp_path):
    """A rejected cut is planned again into the same file name: the old video must not be reused."""
    ff = FakeFfmpeg()
    do_render(tmp_path, ff)
    assert len(ff.calls) == 2
    do_render(tmp_path, ff, e=Edl((Segment("A", 30.0, 3500.0),), intro="i.mp4"))
    assert len(ff.calls) == 4
