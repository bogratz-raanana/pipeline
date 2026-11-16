"""`shiur doctor`: is everything in place for the real thing? Offline checks only: nothing is sent,
no account is contacted, no secret is shown."""

from __future__ import annotations

import shutil
from pathlib import Path

from .config import Config
from .secrets import SecretStore

OK, WARN, BAD = "ok", "warn", "bad"


def check(cfg: Config, store: SecretStore, which=shutil.which) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def add(status: str, text: str) -> None:
        out.append((status, text))

    for name, hint in (("anthropic", "shiur secrets anthropic"), ("google-client", "shiur secrets google-client FILE"),
                       ("youtube", "shiur auth youtube"), ("gmail", "shiur auth gmail")):
        add(OK if store.get(name) else BAD, f"{name}: " + ("stored" if store.get(name) else f"missing (run `{hint}`)"))

    for name in ("ffmpeg", "ffprobe"):
        add(OK if which(name) else BAD, f"{name}: " + ("found" if which(name) else "not on PATH"))

    m = cfg.mail
    for label, value in (("[mail] sender", m.sender), ("[mail] to", m.to)):
        placeholder = value.endswith(".invalid") or not value
        add(BAD if placeholder else OK, f"{label}: " + ("still the placeholder, set a real address" if placeholder else "set"))
    add(OK if m.trusted_authserv else WARN,
        "[mail] trusted_authserv: " + ("set" if m.trusted_authserv else 'empty (use "mx.google.com" once Gmail is connected)'))
    add(OK if m.require_dmarc else BAD, "[mail] require_dmarc: " + ("on" if m.require_dmarc else "OFF: replies would not be authenticated"))

    src = cfg.source
    for label, value, must_be_dir in (("[source] device_folder", src.device_folder, True),
                                      ("[source] catalog_path", src.catalog_path, False),
                                      ("[source] style_guide_path", src.style_guide_path, False)):
        if not value:
            add(WARN if "style" in label else BAD, f"{label}: not set")
        else:
            ok = Path(value).is_dir() if must_be_dir else Path(value).is_file()
            add(OK if ok else BAD, f"{label}: " + ("found" if ok else f"{value} does not exist"))
    e = cfg.edit
    for label, value in (("[edit] intro_path", e.intro_path), ("[edit] outro_path", e.outro_path), ("[edit] logo_path", e.logo_path)):
        if not value:
            add(WARN, f"{label}: not set (the video gets none)")
        else:
            add(OK if Path(value).is_file() else BAD, f"{label}: " + ("found" if Path(value).is_file() else f"{value} does not exist"))

    free = shutil.disk_usage(cfg.data_dir if cfg.data_dir.exists() else cfg.data_dir.anchor or ".").free
    need = cfg.disk.largest_file_gb * 1e9 * cfg.disk.warn_factor
    add(OK if free >= need else WARN, f"disk: {free / 1e9:.0f} GB free (warning level {need / 1e9:.0f} GB)")
    return out
