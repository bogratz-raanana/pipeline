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


def check_online(cfg: Config, store: SecretStore, *, transport=None, llm=None, clock=None) -> list[tuple[str, str]]:
    """One tiny read-only call each to Claude, YouTube and Gmail. Proves that the keys and the sign-ins
    work, and that each sign-in belongs to the right account (the bot, not you, for Gmail)."""
    import time

    from .llm.claude import ClaudeLLM
    from .oauth import StoredToken, load_client
    from .youtube.http import UrllibTransport

    out: list[tuple[str, str]] = []
    transport = transport or UrllibTransport()
    clock = clock or time.time

    # Claude: a one-word question, no lesson data
    try:
        llm = llm or ClaudeLLM(api_key=store.get("anthropic"))
        answer = llm.complete_json('Reply with the JSON {"ok": true}.', {"type": "object", "properties": {"ok": {"type": "boolean"}}})
        out.append((OK if answer.get("ok") is True else WARN, "Claude: answered"))
    except Exception as exc:  # noqa: BLE001 - every failure is a finding, not a crash
        out.append((BAD, f"Claude: {type(exc).__name__}: {exc}"))

    try:
        client = load_client(store)
    except Exception as exc:  # noqa: BLE001
        return out + [(BAD, f"Google client: {exc}")]

    def get(service: str, url: str):
        token = StoredToken(client, store, service, transport=transport, clock=clock).access_token()
        return transport.request("GET", url, {"Authorization": f"Bearer {token}"}, None, timeout=30.0)

    try:  # YouTube: the channel the sign-in belongs to
        r = get("youtube", "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true")
        items = r.json().get("items") or []
        if r.status != 200:
            out.append((BAD, f"YouTube: answered {r.status}"))
        elif not items:
            out.append((BAD, "YouTube: this sign-in has no channel (sign in as the account that owns the channel)"))
        else:
            out.append((OK, f"YouTube: channel \"{items[0]['snippet']['title']}\""))
    except Exception as exc:  # noqa: BLE001
        out.append((BAD, f"YouTube: {type(exc).__name__}: {exc}"))

    try:  # Gmail: the sign-in must be the bot
        r = get("gmail", "https://gmail.googleapis.com/gmail/v1/users/me/profile")
        address = str(r.json().get("emailAddress", "")).lower()
        if r.status != 200:
            out.append((BAD, f"Gmail: answered {r.status}"))
        elif address != cfg.mail.sender.lower():
            out.append((BAD, f"Gmail: signed in as {address}, but [mail] sender is {cfg.mail.sender}: run `shiur auth gmail` again as the bot"))
        else:
            out.append((OK, f"Gmail: signed in as the bot ({address})"))
    except Exception as exc:  # noqa: BLE001
        out.append((BAD, f"Gmail: {type(exc).__name__}: {exc}"))
    return out
