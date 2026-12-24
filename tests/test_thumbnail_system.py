"""The thumbnail system in thumbnails/ and its wiring. Only the paths that need no image libraries:
rendering itself needs thumbnails/.venv, Chrome and the Office fonts (see thumbnails/README.md)."""

import json
import sys
from pathlib import Path

import pytest

from shiur.config import Config, SourceConfig, ThumbnailConfig, load_config
from shiur.context import build_real_context
from shiur.fakes.llm import ScriptedLLM
from shiur.thumbnail.contract import ThumbnailError, ThumbnailRequest
from shiur.thumbnail.external import ExternalThumbnailProvider

ROOT = Path(__file__).resolve().parent.parent
SYSTEM = ROOT / "thumbnails"


def config(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return load_config(path).thumbnail


def test_command_is_read_from_the_config(tmp_path):
    cfg = config(tmp_path, '[thumbnail]\ncommand = ["python", "thumbnails/answer.py"]\ntimeout_s = 60\n')
    assert (cfg.mode, cfg.command, cfg.timeout_s) == ("provider", ("python", "thumbnails/answer.py"), 60.0)


def test_not_connected_by_default(tmp_path):
    assert config(tmp_path, "").command == ()


@pytest.mark.parametrize("command", [(), ("python", "answer.py")])
def test_the_real_context_uses_the_command(tmp_path, command):
    (tmp_path / "phone").mkdir()
    (tmp_path / "catalog.json").write_text('{"rabbis": [], "playlists": [], "series": []}', encoding="utf-8")
    cfg = Config(data_dir=tmp_path / "data", thumbnail=ThumbnailConfig(command=command, timeout_s=9.0),
                 source=SourceConfig(device_folder=str(tmp_path / "phone"), catalog_path=str(tmp_path / "catalog.json")))
    ctx = build_real_context(cfg, llm=ScriptedLLM(lambda p: {}))
    try:
        if command:
            assert ctx.thumbnails.command == list(command) and ctx.thumbnails.timeout_s == 9.0
        else:
            assert ctx.thumbnails is None  # the placeholder
    finally:
        ctx.db.close()


@pytest.mark.parametrize("value", ['"python answer.py"', '["python", ""]', "[1]"])
def test_a_bad_command_is_refused(tmp_path, value):
    with pytest.raises(ValueError, match="thumbnail"):
        config(tmp_path, f"[thumbnail]\ncommand = {value}\n")


def test_a_lesson_without_an_entry_gets_an_error_not_an_invented_title(tmp_path):
    request = ThumbnailRequest("r1", "BM-1999-0001", "v.mp4", None, "הרב כהן", "גמרא", str(tmp_path / "out"))
    result = ExternalThumbnailProvider([sys.executable, str(SYSTEM / "answer.py")], timeout_s=60).generate(request)
    assert isinstance(result, ThumbnailError) and "BM-1999-0001 has no entry" in result.message


def test_a_rejected_thumbnail_is_not_offered_again_unchanged(tmp_path):
    import hashlib

    lesson = json.loads((SYSTEM / "configs" / "lessons.json").read_text(encoding="utf-8"))["lessons"][0]
    out = tmp_path / "out"
    out.mkdir()
    (out / "entry.sha256").write_text(hashlib.sha256(json.dumps(lesson, sort_keys=True).encode()).hexdigest())
    request = ThumbnailRequest("r2", lesson["id"], "v.mp4", None, None, None, str(out), 2, "not good")
    result = ExternalThumbnailProvider([sys.executable, str(SYSTEM / "answer.py")], timeout_s=60).generate(request)
    assert isinstance(result, ThumbnailError) and "rejected" in result.message


def test_every_lesson_has_its_entry_and_still():
    data = json.loads((SYSTEM / "configs" / "lessons.json").read_text(encoding="utf-8"))
    ids = [x["id"] for x in data["lessons"]]
    assert len(ids) == len(set(ids)) >= 50
    for lesson in data["lessons"]:
        still = lesson.get("frame", f"{lesson['id']}_maxres.jpg")
        assert (SYSTEM / "assets" / "frames" / still).is_file(), still
        assert lesson["series"] in data["series"] and lesson["headline"]
        assert lesson.get("rabbi") or data["series"][lesson["series"]]["rabbi"], lesson["id"]
        if "palette" in lesson and lesson["series"] == "carlebach":
            assert (SYSTEM / "assets" / "textures" / f"wc_{lesson['palette']}_ground.png").is_file()
