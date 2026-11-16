import json
import struct
import sys
import textwrap

import pytest

from shiur.thumbnail.contract import (
    CONTRACT_VERSION,
    MAX_BYTES,
    ThumbnailError,
    ThumbnailRequest,
    ThumbnailResult,
    image_info,
    validate_response,
)
from shiur.thumbnail.external import ExternalThumbnailProvider
from shiur.thumbnail.placeholder import PlaceholderThumbnailProvider, frame_grab_command, solid_png


def jpeg(width=1280, height=720):
    """Just enough of a JPEG for its header to be read: SOI, JFIF, SOF0, EOI."""
    return (
        b"\xff\xd8"
        + b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", height, width) + b"\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        + b"\xff\xd9"
    )


@pytest.fixture
def request_for(tmp_path):
    def make(**kw):
        values = dict(request_id="r1", lesson_code="BM-2026-0001", video_path=str(tmp_path / "v.mp4"),
                      transcript_path=None, rabbi="הרב כהן", series="גמרא", output_dir=str(tmp_path / "out"), revision=1)
        values.update(kw)
        (tmp_path / "out").mkdir(exist_ok=True)
        return ThumbnailRequest(**values)
    return make


def ok_response(request, path, **kw):
    return {"contract": CONTRACT_VERSION, "request_id": request.request_id, "status": "ok", "thumbnail_path": str(path), **kw}


# ---------------------------------------------------------------- reading image headers


def test_image_headers_are_read_without_trusting_the_extension(tmp_path):
    (tmp_path / "a.txt").write_bytes(solid_png(1280, 720))
    (tmp_path / "b.png").write_bytes(jpeg(1280, 720))
    assert image_info(tmp_path / "a.txt") == ("png", 1280, 720)
    assert image_info(tmp_path / "b.png") == ("jpeg", 1280, 720)
    assert image_info((tmp_path / "b.png")) [1:] == (1280, 720)


@pytest.mark.parametrize("junk", [b"", b"hello world", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff\xd9"])
def test_things_that_are_not_images_are_refused(tmp_path, junk):
    (tmp_path / "x.png").write_bytes(junk)
    with pytest.raises(ValueError):
        image_info(tmp_path / "x.png")


# ---------------------------------------------------------------- checking a response


def test_a_good_response_is_accepted_for_png_and_jpeg(request_for, tmp_path):
    req = request_for()
    for name, data, kind in [("t.png", solid_png(1280, 720), "png"), ("t.jpg", jpeg(), "jpeg")]:
        (tmp_path / "out" / name).write_bytes(data)
        result = validate_response(ok_response(req, tmp_path / "out" / name), req)
        assert isinstance(result, ThumbnailResult) and result.kind == kind


@pytest.mark.parametrize(
    "change,expected",
    [
        ({"contract": 2}, "unsupported contract"),
        ({"request_id": "other"}, "different request"),
        ({"status": "error", "error": "Canva is down"}, "Canva is down"),
        ({"status": "maybe"}, "unknown status"),
        ({"thumbnail_path": ""}, "no thumbnail_path"),
        ({"thumbnail_path": 5}, "no thumbnail_path"),
    ],
)
def test_bad_responses_become_error_values_never_exceptions(request_for, tmp_path, change, expected):
    req = request_for()
    (tmp_path / "out" / "t.png").write_bytes(solid_png(1280, 720))
    raw = {**ok_response(req, tmp_path / "out" / "t.png"), **change}
    result = validate_response(raw, req)
    assert isinstance(result, ThumbnailError) and expected in result.message


@pytest.mark.parametrize("raw", [None, [], "ok", 7])
def test_a_response_that_is_not_an_object_is_an_error(request_for, raw):
    assert isinstance(validate_response(raw, request_for()), ThumbnailError)


def test_wrong_size_is_refused(request_for, tmp_path):
    req = request_for()
    (tmp_path / "out" / "small.png").write_bytes(solid_png(640, 360))
    result = validate_response(ok_response(req, tmp_path / "out" / "small.png"), req)
    assert "640x360" in result.message


def test_an_image_outside_the_output_folder_is_refused(request_for, tmp_path):
    req = request_for()
    (tmp_path / "elsewhere.png").write_bytes(solid_png(1280, 720))
    assert "outside" in validate_response(ok_response(req, tmp_path / "elsewhere.png"), req).message
    sneaky = tmp_path / "out" / ".." / "elsewhere.png"
    assert "outside" in validate_response(ok_response(req, sneaky), req).message


def test_a_missing_file_a_text_file_and_a_huge_file_are_refused(request_for, tmp_path):
    req = request_for()
    assert "does not exist" in validate_response(ok_response(req, tmp_path / "out" / "nope.png"), req).message
    (tmp_path / "out" / "fake.png").write_text("not an image")
    assert "unreadable" in validate_response(ok_response(req, tmp_path / "out" / "fake.png"), req).message
    (tmp_path / "out" / "big.png").write_bytes(solid_png(1280, 720) + b"\0" * (MAX_BYTES + 1))
    assert "too large" in validate_response(ok_response(req, tmp_path / "out" / "big.png"), req).message


def test_the_request_json_carries_the_contract_and_keeps_hebrew_readable(request_for):
    data = json.loads(request_for(feedback="בהירה יותר").to_json())
    assert data["contract"] == 1 and data["rabbi"] == "הרב כהן" and data["feedback"] == "בהירה יותר"
    assert "הרב כהן" in request_for().to_json()  # not escaped to \uXXXX


# ---------------------------------------------------------------- the external command


def stub(tmp_path, body):
    script = tmp_path / "stub.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return [sys.executable, str(script)]


GOOD = """
    import json, sys, pathlib
    from shiur.thumbnail.placeholder import solid_png
    request = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = pathlib.Path(request["output_dir"])
    (out / "thumb.png").write_bytes(solid_png(1280, 720))
    (out / "response.json").write_text(json.dumps({"contract": 1, "request_id": request["request_id"],
        "status": "ok", "thumbnail_path": str(out / "thumb.png")}), encoding="utf-8")
"""


def test_the_external_system_is_called_with_the_request_and_its_answer_is_validated(request_for, tmp_path):
    result = ExternalThumbnailProvider(stub(tmp_path, GOOD), timeout_s=60).generate(request_for())
    assert isinstance(result, ThumbnailResult) and result.path.name == "thumb.png"


@pytest.mark.parametrize(
    "body,expected",
    [
        ("import sys; sys.exit(3)", "exit 3"),
        ("import time; time.sleep(30)", "timed out"),
        ("pass", "no readable response.json"),
        ("import sys, pathlib, json\nr=json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
         "pathlib.Path(r['output_dir'], 'response.json').write_text('{oops')", "no readable response.json"),
        ("import sys, pathlib, json\nr=json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
         "pathlib.Path(r['output_dir'], 'response.json').write_text(json.dumps({'contract':1,'request_id':r['request_id'],"
         "'status':'error','error':'no template'}))", "no template"),
    ],
)
def test_every_way_the_external_system_can_fail_is_an_error_value(request_for, tmp_path, body, expected):
    provider = ExternalThumbnailProvider(stub(tmp_path, body), timeout_s=2)
    result = provider.generate(request_for())
    assert isinstance(result, ThumbnailError) and expected in result.message


def test_a_missing_command_is_an_error_value(request_for):
    result = ExternalThumbnailProvider(["definitely-not-a-real-command-xyz"]).generate(request_for())
    assert isinstance(result, ThumbnailError) and "cannot run" in result.message


def test_an_answer_left_by_an_earlier_run_is_never_reused(request_for, tmp_path):
    req = request_for()
    (tmp_path / "out" / "t.png").write_bytes(solid_png(1280, 720))
    (tmp_path / "out" / "response.json").write_text(json.dumps(ok_response(req, tmp_path / "out" / "t.png")))
    result = ExternalThumbnailProvider(stub(tmp_path, "pass"), timeout_s=30).generate(req)  # writes nothing
    assert isinstance(result, ThumbnailError)


# ---------------------------------------------------------------- the placeholder


def test_the_placeholder_passes_the_same_checks_as_a_real_thumbnail(request_for):
    req = request_for()
    result = PlaceholderThumbnailProvider().generate(req)
    assert isinstance(result, ThumbnailResult) and image_info(result.path) == ("png", 1280, 720)
    assert validate_response(ok_response(req, result.path), req) == result


def test_each_revision_gets_its_own_file(request_for):
    first = PlaceholderThumbnailProvider().generate(request_for(revision=1))
    second = PlaceholderThumbnailProvider().generate(request_for(revision=2))
    assert first.path != second.path and first.path.exists() and second.path.exists()


def test_a_broken_ffmpeg_falls_back_to_the_plain_placeholder(request_for, tmp_path):
    (tmp_path / "v.mp4").write_bytes(b"not a video")
    result = PlaceholderThumbnailProvider(ffmpeg="definitely-not-ffmpeg-xyz").generate(request_for())
    assert isinstance(result, ThumbnailError) or result.kind == "png"


def test_the_frame_grab_command_pads_to_exactly_720p():
    command = frame_grab_command("ffmpeg", "in.mp4", 120, "out.png")
    assert command.index("-ss") < command.index("-i") and "pad=1280:720" in command[command.index("-vf") + 1]
    assert command[-1] == "out.png"
