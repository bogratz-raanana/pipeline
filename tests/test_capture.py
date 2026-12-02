"""Different ways of shooting must each be recognised and planned for.

The ffprobe documents below are written by hand in the shape of `ffprobe -show_streams
-show_format -of json`. They are NOT captured from a real iPhone; Phase 0 adds real ones.
"""

import copy

import pytest

from shiur import capture
from shiur.capture import (
    CaptureProfile,
    OutputTarget,
    ProbeError,
    plan_normalization,
)
from shiur.fakes.seed import seed_fake_lessons
from shiur.models import State
from shiur.orchestrator import Orchestrator
from shiur.steps.fake_steps import build_fake_steps


def probe(width=1920, height=1080, fps="30/1", codec="hevc", transfer="bt709", pix_fmt="yuv420p",
          rotation=None, dolby=False, nominal=None, audio=True, size="3600000000", duration="3600.0"):
    side = []
    if rotation is not None:
        side.append({"side_data_type": "Display Matrix", "rotation": rotation})
    if dolby:
        side.append({"side_data_type": "DOVI configuration record", "dv_profile": 8})
    streams = [
        {
            "codec_type": "video",
            "codec_name": codec,
            "width": width,
            "height": height,
            "pix_fmt": pix_fmt,
            "avg_frame_rate": fps,
            "r_frame_rate": nominal or fps,
            "color_transfer": transfer,
            "duration": duration,
            "side_data_list": side,
        }
    ]
    if audio:
        streams.append({"codec_type": "audio", "codec_name": "aac", "channels": 2})
    return {"streams": streams, "format": {"duration": duration, "size": size, "bit_rate": "8000000"}}


# ---------------------------------------------------------------- reading the profile


def test_the_chosen_setting_needs_no_special_handling():
    p = CaptureProfile.from_ffprobe(probe())
    plan = plan_normalization(p)
    assert p.label == "1080p30 HEVC SDR"
    assert (plan.tonemap_to_sdr, plan.scale, plan.fit, plan.fps_action) == (False, "none", "fill", "none")
    assert plan.warnings == () and plan.work_factor == 1.0
    assert p.bytes_per_hour == pytest.approx(3.6e9)


def test_4k_60fps_is_heavy_scaled_down_and_halved():
    p = CaptureProfile.from_ffprobe(probe(3840, 2160, "60/1", size="24000000000"))
    plan = plan_normalization(p)
    assert p.label == "4K60 HEVC SDR"
    assert plan.scale == "downscale" and plan.fps_action == "reduce"
    assert plan.work_factor == 8.0
    assert capture.HEAVY_SOURCE in plan.warnings and capture.FPS_REDUCED in plan.warnings


def test_hdr_dolby_vision_held_upright_is_rotated_tonemapped_and_padded():
    p = CaptureProfile.from_ffprobe(
        probe(3840, 2160, transfer="arib-std-b67", pix_fmt="yuv420p10le", rotation=-90, dolby=True)
    )
    plan = plan_normalization(p)
    assert (p.width, p.height, p.rotation) == (2160, 3840, 270)  # displayed size, rotation applied
    assert p.is_portrait and p.hdr and p.hdr_kind == "Dolby Vision" and p.bit_depth == 10
    assert p.label == "4K30 HEVC HDR portrait"
    assert plan.tonemap_to_sdr and plan.fit == "pad" and plan.scale == "downscale"
    assert capture.PORTRAIT_PADDED in plan.warnings and capture.HDR_TONEMAPPED in plan.warnings


def test_hlg_and_pq_both_count_as_hdr_but_bt709_does_not():
    assert CaptureProfile.from_ffprobe(probe(transfer="smpte2084")).hdr_kind == "PQ"
    assert CaptureProfile.from_ffprobe(probe(transfer="arib-std-b67")).hdr_kind == "HLG"
    assert not CaptureProfile.from_ffprobe(probe(transfer="bt709")).hdr


def test_ntsc_frame_rates_are_not_a_change_but_59_94_is_halved():
    ntsc = plan_normalization(CaptureProfile.from_ffprobe(probe(fps="30000/1001")))
    assert ntsc.fps_action == "none"
    fast = plan_normalization(CaptureProfile.from_ffprobe(probe(fps="60000/1001")))
    assert fast.fps_action == "reduce"


def test_the_output_keeps_the_recordings_own_frame_rate_unless_fixed():
    from shiur.capture import output_fps, target_for

    sixty = CaptureProfile.from_ffprobe(probe(fps="60/1"))
    assert output_fps(sixty.fps) == 60 and output_fps(59.94) == 60 and output_fps(29.97) == 30
    assert output_fps(120.0) == 60  # the ceiling
    assert output_fps(120.0, max_fps=50) == 50
    assert output_fps(60.0, setting=30) == 30  # fixed in config: that rate, whatever the recording
    plan = plan_normalization(sixty, target_for(sixty))
    assert plan.fps_action == "none" and capture.FPS_REDUCED not in plan.warnings  # no warning for 60 -> 60
    assert plan_normalization(sixty, target_for(sixty, setting=30)).fps_action == "reduce"


def test_slower_sources_are_raised_to_the_output_rate():
    plan = plan_normalization(CaptureProfile.from_ffprobe(probe(fps="24/1")))
    assert plan.fps_action == "raise" and capture.FPS_RAISED in plan.warnings


def test_variable_frame_rate_is_detected():
    p = CaptureProfile.from_ffprobe(probe(fps="30/1", nominal="240/1"))
    assert p.variable_frame_rate
    assert capture.VFR_CONVERTED in plan_normalization(p).warnings
    assert plan_normalization(p).force_constant_fps


def test_a_smaller_source_is_enlarged_with_a_warning():
    plan = plan_normalization(CaptureProfile.from_ffprobe(probe(1280, 720)))
    assert plan.scale == "upscale" and capture.UPSCALED in plan.warnings


def test_an_unusual_shape_gets_bars_and_is_never_cropped():
    plan = plan_normalization(CaptureProfile.from_ffprobe(probe(1440, 1080)))  # 4:3
    assert plan.fit == "pad" and capture.ODD_ASPECT_PADDED in plan.warnings


def test_a_missing_audio_track_is_flagged():
    p = CaptureProfile.from_ffprobe(probe(audio=False))
    assert not p.has_audio and p.audio_channels == 0
    assert capture.NO_AUDIO in plan_normalization(p).warnings


def test_a_different_output_format_changes_the_plan():
    p = CaptureProfile.from_ffprobe(probe())
    plan = plan_normalization(p, OutputTarget(1280, 720, 25))
    assert plan.scale == "downscale" and plan.fps_action == "reduce"


def test_cover_art_is_not_mistaken_for_the_video():
    doc = probe()
    doc["streams"].insert(0, {"codec_type": "video", "width": 600, "height": 600, "disposition": {"attached_pic": 1}})
    assert CaptureProfile.from_ffprobe(doc).width == 1920


def test_a_file_without_video_is_a_permanent_error():
    with pytest.raises(ProbeError):
        CaptureProfile.from_ffprobe({"streams": [{"codec_type": "audio"}], "format": {}})


def test_every_warning_code_has_an_english_description_for_logs():
    codes = [v for k, v in vars(capture).items() if k.isupper() and isinstance(v, str) and k not in ("HDR_TRANSFERS",)]
    assert all(capture.describe(c) != c for c in codes if "_" in c)


def test_profile_survives_json_round_trip():
    p = CaptureProfile.from_ffprobe(probe(3840, 2160, "60/1", rotation=-90))
    assert CaptureProfile.from_json(p.to_json()) == p


def test_probe_input_is_not_modified():
    doc = probe()
    before = copy.deepcopy(doc)
    CaptureProfile.from_ffprobe(doc)
    assert doc == before


# ---------------------------------------------------------------- stored per recording


def test_profile_is_stored_per_recording(ctx):
    lesson, _ = ctx.db.register_recording("U", "a.MOV", 1, 1)
    rec_id = ctx.db.recordings_for(lesson.id)[0]["id"]
    assert ctx.db.profiles_for(lesson.id) == []  # not probed yet
    p = CaptureProfile.from_ffprobe(probe(3840, 2160, "60/1"))
    ctx.db.set_recording_profile(rec_id, p)
    assert ctx.db.profiles_for(lesson.id) == [p]


def test_two_camera_angles_keep_their_own_profile(ctx):
    lesson, _ = ctx.db.register_recording("PHONE-A", "a.MOV", 1, 1)
    second = ctx.db.conn.execute(
        "INSERT INTO recordings(lesson_id, device_udid, phone_path, size, mtime, angle) "
        "VALUES(?, 'PHONE-B', 'b.MOV', 2, 2, 'B')",
        (lesson.id,),
    ).lastrowid
    first_id = ctx.db.recordings_for(lesson.id)[0]["id"]
    a = CaptureProfile.from_ffprobe(probe())
    b = CaptureProfile.from_ffprobe(probe(3840, 2160, "60/1", transfer="arib-std-b67"))
    ctx.db.set_recording_profile(first_id, a)
    ctx.db.set_recording_profile(second, b)
    assert ctx.db.profiles_for(lesson.id) == [a, b]


def test_an_older_database_gets_the_profile_column_added(tmp_path, clock):
    from shiur.db import Database

    path = tmp_path / "old.db"
    db = Database(path, clock=clock)
    db.conn.execute("ALTER TABLE recordings DROP COLUMN profile")
    db.close()
    reopened = Database(path, clock=clock)
    lesson, _ = reopened.register_recording("U", "a.MOV", 1, 1)
    reopened.set_recording_profile(reopened.recordings_for(lesson.id)[0]["id"], CaptureProfile.from_ffprobe(probe()))
    assert len(reopened.profiles_for(lesson.id)) == 1


# ---------------------------------------------------------------- through the pipeline


def test_mixed_shooting_settings_each_get_their_own_decisions(ctx):
    seed_fake_lessons(ctx.db, 4)
    Orchestrator(ctx, build_fake_steps(), ctx.cfg.retry).run_until_idle()
    lessons = ctx.db.list_lessons()
    assert len(lessons) == 4

    plain, heavy, hdr_portrait, vfr_silent = (l.data for l in lessons)
    assert plain["shooting"] == ["1080p30 HEVC SDR"] and plain["warnings"] == [] and plain["work_factor"] == 1.0
    assert heavy["shooting"] == ["4K60 HEVC SDR"] and heavy["work_factor"] == 8.0
    assert "heavy_source" in heavy["warnings"] and "fps_reduced" not in heavy["warnings"]  # 60 stays 60 now
    assert hdr_portrait["shooting"] == ["4K30 HEVC HDR portrait"]
    assert {"hdr_tonemapped", "portrait_padded"} <= set(hdr_portrait["warnings"])
    assert {"no_audio", "vfr_converted"} <= set(vfr_silent["warnings"]) and "fps_reduced" not in vfr_silent["warnings"]
    # the non-lesson (third recording) is still rejected whatever way it was shot
    assert lessons[2].state == State.REJECTED
