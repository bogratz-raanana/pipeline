"""Everything a step needs, bundled so steps stay plain functions."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .actions import ActionLog
from .config import Config
from .db import Database
from .metadata.catalog import Catalog
from .ports import LLM, DeviceSource, Mailbox, ThumbnailProvider, Transcriber, VideoHost


@dataclass
class Context:
    db: Database
    cfg: Config
    clock: Callable[[], float]
    video_host: VideoHost
    mailbox: Mailbox
    actions: ActionLog
    device: DeviceSource | None = None
    ffprobe: Callable[[Path], dict] | None = None
    transcriber: Transcriber | None = None
    llm: LLM | None = None
    catalog: "Catalog | None" = None
    style_guide: str = ""
    thumbnails: ThumbnailProvider | None = None


def build_fake_context(cfg: Config, clock: Callable[[], float] = time.time) -> Context:
    from .fakes.mailbox import FakeMailbox
    from .fakes.video_host import FakeVideoHost

    db = Database(cfg.db_path, clock=clock, code_prefix=cfg.code_prefix)
    return Context(
        db=db,
        cfg=cfg,
        clock=clock,
        video_host=FakeVideoHost(cfg.fake_dir / "videos"),
        mailbox=FakeMailbox(cfg.fake_dir / "outbox"),
        actions=ActionLog(db),
    )


def build_transcriber(tcfg, actions: ActionLog | None = None, store=None, transport=None, clock: Callable[[], float] = time.time):
    """The speech-to-text engine `[transcribe] engine` names: faster-whisper on this PC (the default),
    or Google Speech-to-Text in the cloud (needs `shiur auth gcloud`)."""
    from .errors import PermanentError

    if tcfg.engine != "google":
        from .transcribe.faster_whisper_local import FasterWhisperTranscriber

        return FasterWhisperTranscriber(tcfg)
    from .oauth import StoredToken, load_client
    from .secrets import default_store
    from .transcribe.google_stt import GoogleSpeechTranscriber
    from .youtube.http import UrllibTransport

    store = store or default_store()
    if not store.get("gcloud"):
        raise PermanentError("not signed in to Google Cloud yet: run `shiur auth gcloud` (docs/GO_LIVE.md)")
    transport = transport or UrllibTransport()
    token = StoredToken(load_client(store), store, "gcloud", transport=transport, clock=clock)
    return GoogleSpeechTranscriber(tcfg, transport, token, actions)


def build_real_context(cfg: Config, clock: Callable[[], float] = time.time, llm: LLM | None = None) -> Context:
    """The context for the real steps: a folder playing the phone, the Whisper transcriber, the
    catalog and style guide from `[source]`. YouTube and Gmail are still the fakes (Phase 14), and
    so is the AI unless one is passed in: with none, this refuses to start rather than let lessons
    halt one by one."""
    from .errors import PermanentError
    from .ingest.folder_device import FolderDevice
    from .metadata.catalog import load_catalog
    from .metadata.style_guide import load_style_guide
    from .transcribe.faster_whisper_local import FasterWhisperTranscriber

    if llm is None and os.environ.get("ANTHROPIC_API_KEY"):
        from .llm.claude import ClaudeLLM

        llm = ClaudeLLM()
    if llm is None:
        raise PermanentError(
            "no AI connection yet: filtering, trimming and the titles need Claude "
            "(set ANTHROPIC_API_KEY; production setup is Phase 14)"
        )
    src = cfg.source
    kind = src.device or ("folder" if src.device_folder else "")
    if kind not in ("iphone", "folder"):
        raise PermanentError('[source] device must be "iphone" or "folder" (or leave it empty and set device_folder)')
    if kind == "folder" and (not src.device_folder or not Path(src.device_folder).is_dir()):
        raise PermanentError("[source] device_folder must be an existing folder (it plays the phone)")
    if not src.catalog_path or not Path(src.catalog_path).is_file():
        raise PermanentError("[source] catalog_path must be an existing catalog.json")
    ctx = build_fake_context(cfg, clock)
    if kind == "iphone":
        from .ingest.afc_device import AfcDevice, PyMobileBackend

        ctx.device = AfcDevice(PyMobileBackend(), src.phone_udid or None)
    else:
        ctx.device = FolderDevice(Path(src.device_folder), "FOLDER-DEVICE")
    ctx.transcriber = FasterWhisperTranscriber(cfg.transcribe)
    ctx.llm = llm
    ctx.catalog = load_catalog(Path(src.catalog_path))
    ctx.style_guide = load_style_guide(Path(src.style_guide_path) if src.style_guide_path else None)
    if cfg.thumbnail.command:
        from .thumbnail.external import ExternalThumbnailProvider

        ctx.thumbnails = ExternalThumbnailProvider(cfg.thumbnail.command, cfg.thumbnail.timeout_s)
    return ctx


def build_production_context(cfg: Config, clock: Callable[[], float] = time.time, store=None) -> Context:
    """The real thing: Claude, the channel on YouTube and the bot's Gmail, with the keys and sign-ins
    from Windows Credential Manager (`shiur secrets ...`, `shiur auth ...`). The phone is still the
    [source] folder until the iPhone reader exists."""
    from .errors import PermanentError
    from .llm.claude import ClaudeLLM
    from .mail.gmail import GmailMailbox
    from .oauth import StoredToken, load_client
    from .secrets import default_store
    from .youtube.client import DbUploadSessions, YouTubeClient
    from .youtube.http import UrllibTransport
    from .youtube.quota import QuotaLedger

    store = store or default_store()
    key = store.get("anthropic")
    if not key:
        raise PermanentError("no Anthropic key stored yet: run `shiur secrets anthropic`")
    for name in ("youtube", "gmail"):
        if not store.get(name):
            raise PermanentError(f"not signed in to {name} yet: run `shiur auth {name}`")
    oauth_client = load_client(store)
    ctx = build_real_context(cfg, clock, llm=ClaudeLLM(api_key=key))
    transport = UrllibTransport()
    ctx.video_host = YouTubeClient(
        transport, StoredToken(oauth_client, store, "youtube", transport=transport, clock=clock),
        QuotaLedger(ctx.db, clock), DbUploadSessions(ctx.db),
    )
    ctx.mailbox = GmailMailbox(
        StoredToken(oauth_client, store, "gmail", transport=transport, clock=clock), cfg.mail.to, transport=transport,
    )
    if cfg.transcribe.engine == "google":
        ctx.transcriber = build_transcriber(cfg.transcribe, ctx.actions, store, transport, clock)
    return ctx
