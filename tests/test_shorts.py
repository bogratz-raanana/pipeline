"""The doorway for the separate Shorts system: the contract, the command runner, the request built from a
real finished lesson, and `shiur shorts`. No Shorts system exists yet: a tiny script plays it."""

import json
import sys
import textwrap
from pathlib import Path

import pytest

from shiur.config import load_config
from shiur.shorts.contract import (
    CONTRACT_VERSION, MAX_CLIPS, Moment, ShortsError, ShortsRequest, ShortsResult, validate_response,
)
from shiur.shorts.external import ExternalShortsProvider
from shiur.shorts.request import build_request
from test_real_steps import rig  # noqa: F401  (a fixture)
from test_revising import to_review


def make_request(tmp_path, **over):
    base = dict(request_id="BM-1-shorts-1", lesson_code="BM-1", title="כותרת", video_path="final.mp4", raw_video_path="raw.mov",
                transcript_path=None, intro_seconds=7.0, cut_start=120.0, cut_end=3500.0, output_dir=str(tmp_path / "shorts"),
                moments=(Moment(907.0, 950.0, 1020.0, 1063.0, "רגע", "שלם"),))
    base.update(over)
    return ShortsRequest(**base)


def clip(tmp_path, name="a.mp4", data=b"video"):
    folder = tmp_path / "shorts"
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


def ok(request, *clips):
    return {"contract": CONTRACT_VERSION, "request_id": request.request_id, "status": "ok",
            "clips": [{"path": str(c), "title": "קליפ", "start": 10, "end": 55} for c in clips]}


# ---------------------------------------------------------------- the contract

def test_a_good_answer_gives_clips_inside_the_output_folder(tmp_path):
    request = make_request(tmp_path)
    result = validate_response(ok(request, clip(tmp_path), clip(tmp_path, "b.MOV")), request)
    assert isinstance(result, ShortsResult) and [c.path.name for c in result.clips] == ["a.mp4", "b.MOV"]
    assert result.clips[0].title == "קליפ" and (result.clips[0].start, result.clips[0].end) == (10.0, 55.0)
    assert validate_response(ok(request), request).clips == ()  # no clips is a fine answer


def test_the_request_file_carries_both_timelines():
    request = make_request(Path("."))
    data = json.loads(request.to_json())
    assert data["contract"] == 1 and data["moments"] == [
        {"start": 907.0, "end": 950.0, "raw_start": 1020.0, "raw_end": 1063.0, "title": "רגע", "why": "שלם"}]
    assert data["intro_seconds"] == 7.0 and data["cut_start"] == 120.0 and data["video_path"] == "final.mp4"


@pytest.mark.parametrize("change, text", [
    ({"contract": 2}, "unsupported contract"),
    ({"request_id": "other"}, "different request"),
    ({"status": "error", "error": "no GPU"}, "no GPU"),
    ({"status": "maybe"}, "unknown status"),
    ({"clips": "nope"}, "no clips list"),
    ({"clips": [{"title": "x"}]}, "has no path"),
    ({"clips": [None]}, "has no path"),
])
def test_a_bad_answer_is_an_error_value_never_an_exception(tmp_path, change, text):
    request = make_request(tmp_path)
    out = validate_response({**ok(request, clip(tmp_path)), **change}, request)
    assert isinstance(out, ShortsError) and text in out.message


def test_clips_must_be_real_videos_inside_the_output_folder(tmp_path):
    request = make_request(tmp_path)
    outside = tmp_path / "elsewhere.mp4"
    outside.write_bytes(b"x")
    assert "outside the output folder" in validate_response(ok(request, outside), request).message
    sneaky = tmp_path / "shorts" / ".." / "elsewhere.mp4"
    assert "outside the output folder" in validate_response(ok(request, sneaky), request).message
    assert "not a video file" in validate_response(ok(request, clip(tmp_path, "notes.txt")), request).message
    assert "does not exist or is empty" in validate_response(ok(request, clip(tmp_path, "e.mp4", b"")), request).message
    assert "does not exist" in validate_response(ok(request, tmp_path / "shorts" / "ghost.mp4"), request).message
    many = [clip(tmp_path, f"{i}.mp4") for i in range(MAX_CLIPS + 1)]
    assert "too many clips" in validate_response(ok(request, *many), request).message
    assert isinstance(validate_response("not an object", request), ShortsError)


# ---------------------------------------------------------------- the command runner

SCRIPT = textwrap.dedent('''
    import json, sys, pathlib
    request = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = pathlib.Path(request["output_dir"]); out.mkdir(exist_ok=True)
    clips = []
    for i, m in enumerate(request["moments"], 1):
        p = out / f"short{i}.mp4"; p.write_bytes(b"clip"); clips.append({"path": str(p), "title": m["title"], "start": m["start"], "end": m["end"]})
    (out / "response.json").write_text(json.dumps({"contract": 1, "request_id": request["request_id"], "status": "ok", "clips": clips}), encoding="utf-8")
''')


def script(tmp_path, body=SCRIPT, name="make_shorts.py"):
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return [sys.executable, str(path)]


def test_a_command_that_follows_the_contract_gives_clips(tmp_path):
    request = make_request(tmp_path)
    result = ExternalShortsProvider(script(tmp_path)).generate(request)
    assert isinstance(result, ShortsResult) and [c.title for c in result.clips] == ["רגע"]
    assert json.loads((tmp_path / "shorts" / "request.json").read_text(encoding="utf-8"))["lesson_code"] == "BM-1"


def test_every_way_a_command_can_go_wrong_is_an_error_value(tmp_path):
    request = make_request(tmp_path)
    assert "exit 3" in ExternalShortsProvider(script(tmp_path, "import sys; sys.exit(3)", "bad.py")).generate(request).message
    assert "no readable response.json" in ExternalShortsProvider(script(tmp_path, "pass", "silent.py")).generate(request).message
    assert "timed out" in ExternalShortsProvider(script(tmp_path, "import time; time.sleep(5)", "slow.py"), timeout_s=0.3).generate(request).message
    assert "cannot run" in ExternalShortsProvider(["definitely-not-a-command-xyz"]).generate(request).message
    stale = tmp_path / "shorts" / "response.json"
    stale.write_text('{"contract": 1}', encoding="utf-8")  # an answer left by an earlier run is never read
    assert "no readable response.json" in ExternalShortsProvider(script(tmp_path, "pass", "silent2.py")).generate(request).message


# ---------------------------------------------------------------- the request built from a finished lesson

def test_the_request_is_built_from_a_rendered_lesson(rig):  # noqa: F811
    ctx = rig
    _, lesson = to_review(ctx)
    lesson = ctx.db.get_lesson(lesson.id)
    request = build_request(ctx.cfg, ctx.db, lesson, ctx.catalog)
    work = ctx.cfg.work_dir / lesson.code
    assert request.request_id == f"{lesson.code}-shorts-1" and request.video_path == str(work / "final.mp4")
    assert request.output_dir == str(work / "shorts") and request.transcript_path == str(work / "transcript.json")
    assert request.raw_video_path and Path(request.raw_video_path).name == "a.MOV"
    assert (request.rabbi, request.series) == ("הרב כהן", "מסכת ברכות")
    assert request.intro_seconds == 3.0 and request.cut_start == 0.0
    [m] = request.moments  # the AI suggested 900-940 on the recording: 3 s of intro later on the finished video
    assert (m.raw_start, m.raw_end, m.start, m.end) == (900.0, 940.0, 903.0, 943.0) and m.title == "רגע"


def test_a_lesson_without_a_finished_video_has_no_request(rig):  # noqa: F811
    from shiur.errors import PermanentError
    from shiur.fakes.seed import seed_fake_lessons

    ctx = rig
    seed_fake_lessons(ctx.db, 1)
    with pytest.raises(PermanentError, match="no finished video"):
        build_request(ctx.cfg, ctx.db, ctx.db.list_lessons()[0])


# ---------------------------------------------------------------- shiur shorts

def test_the_command_line_without_a_command_only_writes_the_request(rig, monkeypatch, capsys, tmp_path):  # noqa: F811
    from shiur.cli import main

    ctx = rig
    _, lesson = to_review(ctx)
    monkeypatch.chdir(tmp_path)
    assert main(["--data-dir", str(ctx.cfg.data_dir), "shorts", lesson.code]) == 0
    out = capsys.readouterr().out
    assert "request.json" in out and "No [shorts] command" in out
    assert (ctx.cfg.work_dir / lesson.code / "shorts" / "request.json").is_file()


def test_the_command_line_runs_the_command_and_keeps_the_answer_on_the_lesson(rig, monkeypatch, capsys, tmp_path):  # noqa: F811
    from shiur.cli import main

    ctx = rig
    _, lesson = to_review(ctx)
    cmd = script(tmp_path)
    config = tmp_path / "c.toml"
    config.write_text(f"[shorts]\ncommand = [{', '.join(repr(c) for c in cmd)}]\ntimeout_s = 60\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    argv = ["--config", str(config), "--data-dir", str(ctx.cfg.data_dir), "shorts", lesson.code]
    assert main(argv) == 0 and "1 clip(s)" in capsys.readouterr().out
    saved = ctx.db.get_lesson(lesson.id).data["shorts"]
    assert saved["runs"] == 1 and saved["error"] is None and Path(saved["clips"][0]["path"]).name == "short1.mp4"
    assert ctx.db.get_lesson(lesson.id).state == lesson.state  # the lesson itself is untouched
    assert main(argv) == 0 and ctx.db.get_lesson(lesson.id).data["shorts"]["runs"] == 2  # the next request has its own id
    assert (ctx.cfg.work_dir / lesson.code / "shorts" / "request.json").read_text(encoding="utf-8").count("shorts-2") == 1


def test_a_failing_shorts_system_is_reported_and_remembered(rig, monkeypatch, capsys, tmp_path):  # noqa: F811
    from shiur.cli import main

    ctx = rig
    _, lesson = to_review(ctx)
    cmd = script(tmp_path, "import sys; sys.exit(2)", "boom.py")
    config = tmp_path / "c.toml"
    config.write_text(f"[shorts]\ncommand = [{', '.join(repr(c) for c in cmd)}]\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["--config", str(config), "--data-dir", str(ctx.cfg.data_dir), "shorts", lesson.code]) == 1
    assert "failed" in capsys.readouterr().out
    saved = ctx.db.get_lesson(lesson.id).data["shorts"]
    assert saved["runs"] == 1 and "exit 2" in saved["error"] and saved["clips"] == []


def test_the_config_wants_a_list_of_words(tmp_path):
    good = tmp_path / "g.toml"
    good.write_text('[shorts]\ncommand = ["python", "x.py"]\ntimeout_s = 5\n', encoding="utf-8")
    cfg = load_config(good, tmp_path / "d")
    assert cfg.shorts.command == ("python", "x.py") and cfg.shorts.timeout_s == 5.0
    assert load_config(None, tmp_path / "d").shorts.command == ()
    bad = tmp_path / "b.toml"
    bad.write_text('[shorts]\ncommand = "python x.py"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="list of non-empty strings"):
        load_config(bad, tmp_path / "d")


def test_the_request_names_the_shorts_outro_only_when_the_file_is_there(rig, tmp_path):  # noqa: F811
    from dataclasses import replace

    ctx = rig
    _, lesson = to_review(ctx)
    lesson = ctx.db.get_lesson(lesson.id)
    assert build_request(ctx.cfg, ctx.db, lesson).outro_path is None  # not configured
    outro = tmp_path / "shorts_outro.mp4"
    cfg = replace(ctx.cfg, shorts=replace(ctx.cfg.shorts, outro_path=str(outro)))
    assert build_request(cfg, ctx.db, lesson).outro_path is None  # configured, but the file is missing
    outro.write_bytes(b"video")
    request = build_request(cfg, ctx.db, lesson)
    assert request.outro_path == str(outro.resolve())
    assert json.loads(request.to_json())["outro_path"] == str(outro.resolve())


def test_the_shorts_outro_is_read_from_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[shorts]\noutro_path = "assets/shorts_outro.mp4"\n', encoding="utf-8")
    assert load_config(path, data_dir=tmp_path).shorts.outro_path == "assets/shorts_outro.mp4"
    path.write_text("[shorts]\noutro_path = 3\n", encoding="utf-8")
    with pytest.raises(ValueError, match="outro_path"):
        load_config(path, data_dir=tmp_path)
