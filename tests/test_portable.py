"""Moving the setup to another PC: what travels, what never does, and a zip that cannot write outside the project."""

import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from shiur.config import Config, EditConfig, SourceConfig
from shiur.errors import PermanentError
from shiur.portable import MAGIC, MANIFEST, is_sealed, pack, unpack
from shiur.secrets import MemoryStore

KEYS = {"anthropic": "sk-ant-TEST-ONLY", "youtube": "refresh-yt", "google-client": '{"client_id": "x"}'}
ALLOWED = ("anthropic", "youtube", "gmail", "gcloud", "google-client")
PASS = "correct horse battery"


def project(tmp_path, *, absolute_logo=None):
    home = tmp_path / "project"
    (home / "assets").mkdir(parents=True)
    for name, text in (("config.toml", "[mail]\nto='a@b.c'\n"), ("catalog.json", "{}"), ("STYLE_GUIDE.md", "# s"),
                       ("past_titles.txt", "t\tp\n"), ("assets/intro.mp4", "intro"), ("assets/overlay.png", "png")):
        (home / name).write_text(text, encoding="utf-8")
    (home / "work").mkdir()
    (home / "work" / "huge.mp4").write_text("never packed")
    logo = str(absolute_logo) if absolute_logo else "assets/overlay.png"
    cfg = Config(
        data_dir=tmp_path / "data",
        source=SourceConfig(catalog_path="catalog.json", style_guide_path="STYLE_GUIDE.md"),
        edit=EditConfig(intro_path="assets/intro.mp4", outro_path="assets/intro.mp4", logo_path=logo),
    )
    return home, cfg


def make_db(cfg):
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(cfg.db_path)
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("INSERT INTO meta VALUES ('reply_secret', 'abc')")
    db.commit()
    db.close()


def test_the_named_files_travel_and_nothing_else(tmp_path):
    home, cfg = project(tmp_path)
    out = tmp_path / "setup.zip"
    report = pack(cfg, home / "config.toml", out, home)
    assert sorted(report.packed) == sorted(["assets/intro.mp4", "assets/overlay.png", "catalog.json", "config.toml",
                                            "past_titles.txt", "STYLE_GUIDE.md"])  # the intro is named twice, packed once
    assert report.skipped == [] and not report.state
    with zipfile.ZipFile(out) as z:
        names = z.namelist()
    assert "work/huge.mp4" not in names and "state.db" not in names and MANIFEST in names


def test_a_file_outside_the_project_or_missing_is_reported_not_packed(tmp_path):
    outside = tmp_path / "elsewhere" / "logo.png"
    outside.parent.mkdir()
    outside.write_text("x")
    home, cfg = project(tmp_path, absolute_logo=outside)
    (home / "catalog.json").unlink()
    report = pack(cfg, home / "config.toml", tmp_path / "s.zip", home)
    text = "\n".join(report.skipped)
    assert "outside the project folder" in text and "catalog.json: not found" in text
    assert "catalog.json" not in report.packed


def test_the_database_is_copied_only_when_asked_and_consistently(tmp_path):
    home, cfg = project(tmp_path)
    with pytest.raises(PermanentError, match="no database"):
        pack(cfg, home / "config.toml", tmp_path / "a.zip", home, with_state=True)
    make_db(cfg)
    report = pack(cfg, home / "config.toml", tmp_path / "b.zip", home, with_state=True)
    assert report.state
    other = tmp_path / "new-data"
    result = unpack(tmp_path / "b.zip", tmp_path / "newproject", other)
    assert result.state == "written"
    copy = sqlite3.connect(other / "state.db")
    assert copy.execute("SELECT value FROM meta WHERE key='reply_secret'").fetchone() == ("abc",)
    copy.close()


def test_unpack_restores_the_files_and_keeps_what_is_already_there(tmp_path):
    home, cfg = project(tmp_path)
    pack(cfg, home / "config.toml", tmp_path / "s.zip", home)
    new = tmp_path / "new"
    first = unpack(tmp_path / "s.zip", new, tmp_path / "d")
    assert (new / "assets" / "intro.mp4").read_text() == "intro" and "config.toml" in first.written and first.state == ""
    (new / "config.toml").write_text("edited here")
    second = unpack(tmp_path / "s.zip", new, tmp_path / "d")
    assert second.written == [] and "config.toml" in second.kept and (new / "config.toml").read_text() == "edited here"
    third = unpack(tmp_path / "s.zip", new, tmp_path / "d", force=True)
    assert (new / "config.toml").read_text() == "[mail]\nto='a@b.c'\n" and "config.toml" in third.written


def test_the_existing_database_of_the_new_pc_is_never_replaced_without_force(tmp_path):
    home, cfg = project(tmp_path)
    make_db(cfg)
    pack(cfg, home / "config.toml", tmp_path / "s.zip", home, with_state=True)
    data = tmp_path / "newdata"
    data.mkdir()
    (data / "state.db").write_text("the new PC's own lessons")
    assert unpack(tmp_path / "s.zip", tmp_path / "n", data).state == "kept"
    assert (data / "state.db").read_text() == "the new PC's own lessons"
    assert unpack(tmp_path / "s.zip", tmp_path / "n", data, force=True).state == "written"


@pytest.mark.parametrize("name", ["../evil.txt", "/abs/evil.txt", "C:/evil.txt", "a\\..\\evil.txt", "assets/../../evil.txt"])
def test_a_zip_cannot_write_outside_the_project(tmp_path, name):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr(MANIFEST, json.dumps({"format": 1, "files": [name], "state": False}))
        z.writestr(name, "pwned")
    with pytest.raises(PermanentError, match="unsafe"):
        unpack(bad, tmp_path / "project", tmp_path / "data")
    assert not (tmp_path / "evil.txt").exists()


def test_something_that_is_not_a_setup_pack_is_refused(tmp_path):
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(PermanentError, match="not a setup pack"):
        unpack(other, tmp_path / "p", tmp_path / "d")
    wrong = tmp_path / "wrong.zip"
    with zipfile.ZipFile(wrong, "w") as z:
        z.writestr(MANIFEST, json.dumps({"format": 99, "files": []}))
    with pytest.raises(PermanentError, match="unknown pack format"):
        unpack(wrong, tmp_path / "p", tmp_path / "d")


def test_the_command_line_round_trip(tmp_path, monkeypatch, capsys):
    from shiur.cli import main

    home, _ = project(tmp_path)
    (home / "config.toml").write_text('[source]\ncatalog_path = "catalog.json"\n[edit]\nlogo_path = "assets/overlay.png"\n', encoding="utf-8")
    monkeypatch.chdir(home)
    assert main(["--data-dir", str(tmp_path / "d1"), "pack-setup", str(tmp_path / "x.zip")]) == 0
    printed = capsys.readouterr().out
    assert "catalog.json" in printed and "do NOT travel" in printed and "USB stick" in printed
    new = tmp_path / "newhome"
    new.mkdir()
    monkeypatch.chdir(new)
    assert main(["--data-dir", str(tmp_path / "d2"), "unpack-setup", str(tmp_path / "x.zip")]) == 0
    assert (new / "assets" / "overlay.png").read_text() == "png" and (new / "config.toml").is_file()


# ---------------------------------------------------------------- the sealed pack (keys and sign-ins)


def test_keys_travel_only_sealed_and_never_readable_in_the_file(tmp_path):
    home, cfg = project(tmp_path)
    make_db(cfg)
    with pytest.raises(PermanentError, match="sealed pack"):
        pack(cfg, home / "config.toml", tmp_path / "plain.zip", home, secrets=KEYS)
    out = tmp_path / "move.pack"
    report = pack(cfg, home / "config.toml", out, home, with_state=True, secrets=KEYS, passphrase=PASS)
    assert report.secrets == sorted(KEYS) and report.state and is_sealed(out)
    blob = out.read_bytes()
    assert blob.startswith(MAGIC)
    for value in [*KEYS.values(), "a@b.c", "reply_secret"]:
        assert value.encode() not in blob  # nothing readable without the passphrase
    with pytest.raises(zipfile.BadZipFile):
        zipfile.ZipFile(out)


def test_the_sealed_round_trip_restores_files_database_and_keys(tmp_path):
    home, cfg = project(tmp_path)
    make_db(cfg)
    out = tmp_path / "move.pack"
    pack(cfg, home / "config.toml", out, home, with_state=True, secrets=KEYS, passphrase=PASS)
    store, new, data = MemoryStore(), tmp_path / "new", tmp_path / "newdata"
    result = unpack(out, new, data, passphrase=PASS, store=store, allowed_secrets=ALLOWED)
    assert result.secrets_written == sorted(KEYS) and result.state == "written"
    assert all(store.get(k) == v for k, v in KEYS.items())
    assert (new / "catalog.json").read_text() == "{}"


def test_a_wrong_or_missing_passphrase_or_a_changed_byte_writes_nothing(tmp_path):
    home, cfg = project(tmp_path)
    out = tmp_path / "move.pack"
    pack(cfg, home / "config.toml", out, home, secrets=KEYS, passphrase=PASS)
    store, new = MemoryStore(), tmp_path / "new"
    with pytest.raises(PermanentError, match="passphrase is needed"):
        unpack(out, new, tmp_path / "d", store=store, allowed_secrets=ALLOWED)
    with pytest.raises(PermanentError, match="wrong passphrase"):
        unpack(out, new, tmp_path / "d", passphrase="not the passphrase", store=store, allowed_secrets=ALLOWED)
    blob = bytearray(out.read_bytes())
    blob[-5] ^= 1
    out.write_bytes(bytes(blob))
    with pytest.raises(PermanentError, match="damaged"):
        unpack(out, new, tmp_path / "d", passphrase=PASS, store=store, allowed_secrets=ALLOWED)
    assert not new.exists() and store.get("anthropic") is None


def test_keys_already_on_the_new_pc_are_kept_unless_forced(tmp_path):
    home, cfg = project(tmp_path)
    out = tmp_path / "move.pack"
    pack(cfg, home / "config.toml", out, home, secrets=KEYS, passphrase=PASS)
    store = MemoryStore()
    store.set("anthropic", "the new PC's own key")
    result = unpack(out, tmp_path / "n", tmp_path / "d", passphrase=PASS, store=store, allowed_secrets=ALLOWED)
    assert result.secrets_kept == ["anthropic"] and store.get("anthropic") == "the new PC's own key"
    unpack(out, tmp_path / "n", tmp_path / "d", passphrase=PASS, store=store, allowed_secrets=ALLOWED, force=True)
    assert store.get("anthropic") == KEYS["anthropic"]


def test_a_short_passphrase_and_unexpected_or_unsealed_keys_are_refused(tmp_path):
    home, cfg = project(tmp_path)
    with pytest.raises(PermanentError, match="at least"):
        pack(cfg, home / "config.toml", tmp_path / "x.pack", home, secrets=KEYS, passphrase="short")
    out = tmp_path / "odd.pack"
    pack(cfg, home / "config.toml", out, home, secrets={**KEYS, "windows-password": "x"}, passphrase=PASS)
    with pytest.raises(PermanentError, match="unexpected secrets"):
        unpack(out, tmp_path / "n", tmp_path / "d", passphrase=PASS, store=MemoryStore(), allowed_secrets=ALLOWED)
    plain = tmp_path / "plain.zip"  # a hand-made plain zip that claims to carry keys
    with zipfile.ZipFile(plain, "w") as z:
        z.writestr(MANIFEST, json.dumps({"format": 1, "files": [], "state": False, "secrets": ["anthropic"]}))
        z.writestr("secrets.json", json.dumps({"anthropic": "x"}))
    with pytest.raises(PermanentError, match="unsealed"):
        unpack(plain, tmp_path / "n", tmp_path / "d", store=MemoryStore(), allowed_secrets=ALLOWED)


def test_the_sealed_command_line_round_trip(tmp_path, monkeypatch, capsys):
    import shiur.secrets
    from shiur.cli import main

    old_pc, new_pc = MemoryStore(), MemoryStore()
    for k, v in KEYS.items():
        old_pc.set(k, v)
    home, _ = project(tmp_path)
    (home / "config.toml").write_text('[source]\ncatalog_path = "catalog.json"\n', encoding="utf-8")
    monkeypatch.chdir(home)
    monkeypatch.setattr(shiur.secrets, "default_store", lambda: old_pc)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": PASS)
    out = tmp_path / "m.pack"
    assert main(["--data-dir", str(tmp_path / "d1"), "pack-setup", str(out), "--with-secrets"]) == 0
    printed = capsys.readouterr().out
    assert "sealed" in printed and "anthropic" in printed and KEYS["anthropic"] not in printed
    new = tmp_path / "newhome"
    new.mkdir()
    monkeypatch.chdir(new)
    monkeypatch.setattr(shiur.secrets, "default_store", lambda: new_pc)
    assert main(["--data-dir", str(tmp_path / "d2"), "unpack-setup", str(out)]) == 0
    printed = capsys.readouterr().out
    assert new_pc.get("youtube") == "refresh-yt" and KEYS["youtube"] not in printed
    assert (new / "catalog.json").is_file()


def test_mismatched_passphrases_write_nothing(tmp_path, monkeypatch, capsys):
    import shiur.secrets
    from shiur.cli import main

    home, _ = project(tmp_path)
    monkeypatch.chdir(home)
    monkeypatch.setattr(shiur.secrets, "default_store", lambda: MemoryStore())
    answers = iter([PASS, PASS + "x"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert main(["--data-dir", str(tmp_path / "d"), "pack-setup", str(tmp_path / "m.pack"), "--with-secrets"]) == 1
    assert not (tmp_path / "m.pack").exists() and "differ" in capsys.readouterr().out
