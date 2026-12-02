
import pytest

from shiur.config import Config, SourceConfig, load_config
from shiur.context import build_real_context
from shiur.errors import PermanentError
from shiur.fakes.llm import ScriptedLLM


def make(tmp_path, **source):
    return Config(data_dir=tmp_path / "data", source=SourceConfig(**source))


def test_it_refuses_to_start_without_an_ai(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(PermanentError, match="AI"):
        build_real_context(make(tmp_path))


def test_it_refuses_a_missing_phone_folder_or_catalog(tmp_path):
    llm = ScriptedLLM(lambda p: {})
    with pytest.raises(PermanentError, match="device_folder"):
        build_real_context(make(tmp_path), llm=llm)
    (tmp_path / "phone").mkdir()
    with pytest.raises(PermanentError, match="catalog"):
        build_real_context(make(tmp_path, device_folder=str(tmp_path / "phone")), llm=llm)


def test_a_complete_setup_builds_the_real_context(tmp_path):
    (tmp_path / "phone").mkdir()
    (tmp_path / "catalog.json").write_text('{"rabbis": [], "playlists": [{"id": "P", "name": "גמרא"}], "series": []}', encoding="utf-8")
    ctx = build_real_context(
        make(tmp_path, device_folder=str(tmp_path / "phone"), catalog_path=str(tmp_path / "catalog.json")),
        llm=ScriptedLLM(lambda p: {}),
    )
    try:
        assert ctx.device.connected() and ctx.transcriber is not None and ctx.catalog.playlists == {"P": "גמרא"}
        assert "Style guide" in ctx.style_guide  # the default rules when no file is named
    finally:
        ctx.db.close()


def test_the_cable_needs_no_phone_folder(tmp_path):
    from shiur.ingest.afc_device import AfcDevice

    catalog = tmp_path / "catalog.json"
    catalog.write_text('{"rabbis": [], "playlists": [], "series": []}', encoding="utf-8")
    ctx = build_real_context(make(tmp_path, device="iphone", phone_udid="00008140-001A", catalog_path=str(catalog)),
                             llm=ScriptedLLM(lambda p: {}))  # built, not called: no phone is asked
    try:
        assert isinstance(ctx.device, AfcDevice) and ctx.device.wanted == "00008140-001A"
    finally:
        ctx.db.close()
    with pytest.raises(PermanentError, match='"iphone" or "folder"'):
        build_real_context(make(tmp_path, device="usb-stick", catalog_path=str(catalog)), llm=ScriptedLLM(lambda p: {}))
    with pytest.raises(PermanentError, match="device_folder"):
        build_real_context(make(tmp_path, device="folder", catalog_path=str(catalog)), llm=ScriptedLLM(lambda p: {}))


def test_the_doctor_does_not_ask_for_a_folder_when_the_phone_is_on_a_cable(tmp_path):
    from shiur.doctor import check
    from shiur.secrets import MemoryStore

    cfg = make(tmp_path, device="iphone")
    lines = [text for _status, text in check(cfg, MemoryStore(), which=lambda name: name)]
    assert any("[source] device: iphone" in t for t in lines)
    assert not any("device_folder" in t for t in lines)


def test_the_source_section_is_read_from_the_config_file(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[source]\ndevice_folder = "D:/phone"\ncatalog_path = "c.json"\n', encoding="utf-8")
    cfg = load_config(f, tmp_path / "d")
    assert cfg.source.device_folder == "D:/phone" and cfg.source.style_guide_path == ""


def test_an_api_key_in_the_environment_gives_the_real_adapter(tmp_path, monkeypatch):
    from shiur.llm.claude import ClaudeLLM

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    phone = tmp_path / "phone"
    phone.mkdir()
    catalog = tmp_path / "catalog.json"
    catalog.write_text('{"rabbis": [], "playlists": [], "series": []}', encoding="utf-8")
    ctx = build_real_context(make(tmp_path, device_folder=str(phone), catalog_path=str(catalog)))
    assert isinstance(ctx.llm, ClaudeLLM)  # built, not called: no network is touched


def test_the_production_context_needs_the_key_and_both_sign_ins(tmp_path):
    import json

    from shiur.context import build_production_context
    from shiur.secrets import MemoryStore

    store = MemoryStore()
    phone, catalog = tmp_path / "phone", tmp_path / "catalog.json"
    phone.mkdir()
    catalog.write_text('{"rabbis": [], "playlists": [], "series": []}', encoding="utf-8")
    cfg = make(tmp_path, device_folder=str(phone), catalog_path=str(catalog))
    with pytest.raises(PermanentError, match="shiur secrets anthropic"):
        build_production_context(cfg, store=store)
    store.set("anthropic", "k")
    with pytest.raises(PermanentError, match="shiur auth youtube"):
        build_production_context(cfg, store=store)
    store.set("youtube", "r1")
    with pytest.raises(PermanentError, match="shiur auth gmail"):
        build_production_context(cfg, store=store)
    store.set("gmail", "r2")
    with pytest.raises(PermanentError, match="google-client"):
        build_production_context(cfg, store=store)
    store.set("google-client", json.dumps({"client_id": "c", "client_secret": "s"}))

    from shiur.llm.claude import ClaudeLLM
    from shiur.mail.gmail import GmailMailbox
    from shiur.youtube.client import YouTubeClient

    ctx = build_production_context(cfg, store=store)  # builds everything, calls nothing
    assert isinstance(ctx.llm, ClaudeLLM) and ctx.llm.api_key == "k"
    assert isinstance(ctx.video_host, YouTubeClient) and isinstance(ctx.mailbox, GmailMailbox)
