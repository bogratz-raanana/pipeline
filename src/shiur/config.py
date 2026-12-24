"""Configuration: one optional config.toml, sensible defaults for everything."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class RetryConfig:
    max_attempts: int = 5
    base_delay_s: float = 30.0
    max_delay_s: float = 3600.0

    def delay_for(self, attempts: int) -> float:
        """Backoff before retry number `attempts` (1-based): base, 2*base, 4*base ... capped."""
        return min(self.max_delay_s, self.base_delay_s * (2 ** (attempts - 1)))


@dataclass(frozen=True)
class DiskConfig:
    largest_file_gb: float = 3.6  # one hour at 1080p 30 fps
    pause_factor: float = 2.5  # pause ingest and rendering below this many largest files
    warn_factor: float = 5.0  # warn below this many (twice the pause level)


@dataclass(frozen=True)
class FilterConfig:
    min_minutes: float = 20.0  # shorter recordings are rejected without asking the AI
    sample_start_s: float = 60.0  # the transcript sample the AI sees
    sample_end_s: float = 180.0
    min_confidence: float = 0.7  # accept only when the AI is at least this sure


@dataclass(frozen=True)
class TrimConfig:
    head_minutes: float = 10.0  # how much of the start and of the end the AI reads
    tail_minutes: float = 10.0
    min_confidence: float = 0.8  # below this a side is left uncut and flagged
    min_silence_s: float = 0.6  # a pause this long counts as a place to cut
    snap_window_s: float = 20.0  # farthest a cut may move to reach a pause
    pad_s: float = 0.4  # kept before the first and after the last lesson word
    min_keep_fraction: float = 0.5  # a plan keeping less than this of the video is not trusted


@dataclass(frozen=True)
class GoogleSpeechConfig:
    """`[transcribe.google]`: used only when `[transcribe] engine = "google"`."""

    project_id: str = ""
    location: str = "eu"  # chirp_3 runs only in the "eu" and "us" multi-regions
    bucket: str = ""  # in the same location, with a 1-day lifecycle rule (docs/GO_LIVE.md)
    model: str = "chirp_3"
    language: str = "iw-IL"
    dynamic_batch: bool = False  # about 5x cheaper, but a lesson may wait up to 24 hours
    piece_minutes: float = 15.0  # a batch piece; with word timestamps Google allows 20 minutes
    sync_max_minutes: float = 6.0  # audio up to this long is sent inline, without the bucket
    # Phrase biasing from the glossary. Off: checked 2026-11-25, chirp_3 answers 404 when word timestamps
    # (which the trim planner needs) and phrases are asked for together, in eu and us, inline or stored.
    use_phrases: bool = False
    extra_phrases: tuple[str, ...] = ()  # added to the phrases taken from `initial_prompt`
    poll_seconds: float = 30.0  # how often a running operation is looked at (x20 with dynamic batch)
    speed_ratio: float = 0.15  # seconds of waiting per second of audio, for the estimate shown to the owner


@dataclass(frozen=True)
class TranscribeConfig:
    model: str = "ivrit-ai/whisper-large-v3-turbo-ct2"  # the slower, more accurate: ivrit-ai/whisper-large-v3-ct2
    threads: int = 4
    initial_prompt: str = ""  # a glossary of rabbis' names and common terms helps Aramaic and names
    # "popup" (default): a window asks the moment the phone connects; the answer covers every video of
    # that connection; no answer means No.
    # "wait": lessons wait until you run `shiur choose`. "always" / "never": no question.
    # "edges": no question; only the start and the end are transcribed (enough to cut them, no AI titles).
    mode: str = "popup"
    popup_timeout_s: float = 120.0  # no answer in this time counts as No
    connect_check_s: float = 3.0  # how often the service checks whether the phone is connected
    device_check_s: float = 30.0  # how often it looks at a connected phone for new videos
    speed_ratio: float = 0.76  # seconds of work per second of audio; measured on the laptop, then learned from real runs
    engine: str = "local"  # "local" (faster-whisper on this PC) or "google" (Speech-to-Text in the cloud)
    google: GoogleSpeechConfig = field(default_factory=GoogleSpeechConfig)


@dataclass(frozen=True)
class EditConfig:
    width: int = 1920
    height: int = 1080
    fps: int = 0  # 0: keep the recording's own frame rate (see max_fps); a number forces that rate
    max_fps: int = 60  # the ceiling when fps is 0: a 120 fps recording is brought down to this
    encoder: str = "h264_qsv"  # Intel Quick Sync; falls back to libx264 if it will not start
    qsv_quality: int = 23  # lower is better quality, larger file
    x264_crf: int = 20
    preset: str = "medium"
    noise_reduction_db: float = 12.0  # strength of the audio denoiser
    # Placeholders until the real layout arrives: fractions of the frame (x, y, width).
    logo_x: float = 0.02
    logo_y: float = 0.03
    logo_width: float = 0.12
    logo_opacity: float = 0.9
    intro_path: str = ""  # empty means none
    outro_path: str = ""
    logo_path: str = ""


@dataclass(frozen=True)
class ShortsConfig:
    # The separate Shorts system (contract: shiur/shorts/contract.py, docs/SHORTS_CONTRACT.md). It is run by
    # hand with `shiur shorts CODE`; nothing in the pipeline calls it by itself yet. Empty = not connected:
    # the command then only writes request.json for it to read.
    command: tuple[str, ...] = ()  # e.g. ["python", "D:/shorts/make_shorts.py"]; gets request.json's path last
    timeout_s: float = 1800.0
    outro_path: str = ""  # a vertical clip the Shorts system puts at the end of every Short; empty = none


THUMBNAIL_MODES = ("youtube", "provider")


@dataclass(frozen=True)
class ThumbnailConfig:
    # "youtube": nothing is uploaded, YouTube keeps the picture it suggests itself, and the owner has no
    # thumbnail to approve. "provider": the thumbnail system (or the plain placeholder) makes one that the
    # owner approves and the pipeline uploads. config.toml of the owner says "youtube" until the
    # thumbnail system exists; the default stays "provider", which is what the tests and fakes use.
    mode: str = "provider"
    # Mode "provider": the command that answers the thumbnail contract (thumbnails/answer.py). It gets
    # request.json's path last. Empty = not connected: the plain placeholder is used.
    command: tuple[str, ...] = ()
    timeout_s: float = 300.0


@dataclass(frozen=True)
class MailConfig:
    sender: str = "bot@shiur.invalid"  # real addresses are set in Phase 14
    to: str = "owner@shiur.invalid"
    message_id_domain: str = "shiur.invalid"
    # Replies from the owner (Phase 10): only mail that our own receiving server vouches for is obeyed.
    trusted_authserv: str = ""  # e.g. "mx.google.com"; empty = any server's Authentication-Results
    require_dmarc: bool = True
    reply_poll_s: float = 30.0  # how often the service looks for replies
    review_page_url: str = ""  # where web/review/index.html is hosted; empty = the email has no link to it


@dataclass(frozen=True)
class SourceConfig:
    """Where the real pipeline gets its inputs (empty = not set)."""

    device: str = ""  # "iphone" (USB cable, Apple's file service), "folder", or empty: "folder" when device_folder is set
    phone_udid: str = ""  # with device = "iphone": only this iPhone (empty: the first one plugged in)
    device_folder: str = ""  # a folder that plays the phone (device = "folder")
    catalog_path: str = ""  # catalog.json: rabbis, series, playlists
    style_guide_path: str = ""  # STYLE_GUIDE.md built by tools/build_style_guide.py


@dataclass(frozen=True)
class QuietConfig:
    enabled: bool = True
    latitude: float = 32.184  # Ra'anana
    longitude: float = 34.871
    altitude: float = 40.0
    timezone: str = "Asia/Jerusalem"
    candle_lighting_minutes: int = 40  # before sunset; cautious
    havdalah_minutes: int = 42  # after sunset; cautious
    fixed_hours: str = ""  # e.g. "23:00-06:00"; empty means none
    pause_processing: bool = False  # True also pauses local work, not only outgoing steps


@dataclass(frozen=True)
class DigestConfig:
    """The summary email: one a day, and on `weekly_weekday` (Monday=0 ... Sunday=6) the weekly one instead."""

    enabled: bool = True
    hour: int = 8  # local time (the quiet section's timezone); never sent during quiet hours
    weekly_weekday: int = 6


@dataclass(frozen=True)
class Config:
    data_dir: Path
    retry: RetryConfig = field(default_factory=RetryConfig)
    disk: DiskConfig = field(default_factory=DiskConfig)
    quiet: QuietConfig = field(default_factory=QuietConfig)
    filter: FilterConfig = field(default_factory=FilterConfig)
    trim: TrimConfig = field(default_factory=TrimConfig)
    transcribe: TranscribeConfig = field(default_factory=TranscribeConfig)
    edit: EditConfig = field(default_factory=EditConfig)
    thumbnail: ThumbnailConfig = field(default_factory=ThumbnailConfig)
    shorts: ShortsConfig = field(default_factory=ShortsConfig)
    mail: MailConfig = field(default_factory=MailConfig)
    digest: DigestConfig = field(default_factory=DigestConfig)
    source: SourceConfig = field(default_factory=SourceConfig)
    code_prefix: str = "BM"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "state.db"

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"

    @property
    def rejected_dir(self) -> Path:
        return self.data_dir / "rejected"

    @property
    def fake_dir(self) -> Path:
        return self.data_dir / "fake"


TRANSCRIBE_MODES = ("popup", "wait", "always", "never", "edges")


def _transcribe_mode(value: object) -> str:
    if value not in TRANSCRIBE_MODES:
        raise ValueError(f"[transcribe] mode must be one of {', '.join(TRANSCRIBE_MODES)}, not {value!r}")
    return str(value)


TRANSCRIBE_ENGINES = ("local", "google")
GOOGLE_LOCATIONS = ("eu", "us")


def _choice(section: str, name: str, value: object, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"[{section}] {name} must be one of {', '.join(allowed)}, not {value!r}")
    return str(value)


def _thumbnail_config(raw: dict) -> ThumbnailConfig:
    d = ThumbnailConfig()
    command = raw.get("command", [])
    if not isinstance(command, list) or not all(isinstance(x, str) and x for x in command):
        raise ValueError('[thumbnail] command must be a list of non-empty strings, e.g. ["python", "thumbnails/answer.py"]')
    mode = _choice("thumbnail", "mode", raw.get("mode", d.mode), THUMBNAIL_MODES)
    return ThumbnailConfig(mode, tuple(command), float(raw.get("timeout_s", d.timeout_s)))


def _shorts_config(raw: dict) -> ShortsConfig:
    command = raw.get("command", [])
    if not isinstance(command, list) or not all(isinstance(x, str) and x for x in command):
        raise ValueError('[shorts] command must be a list of non-empty strings, e.g. ["python", "make_shorts.py"]')
    outro = raw.get("outro_path", "")
    if not isinstance(outro, str):
        raise ValueError("[shorts] outro_path must be a path in quotes")
    return ShortsConfig(tuple(command), float(raw.get("timeout_s", ShortsConfig().timeout_s)), outro)


def _google_config(raw: dict) -> GoogleSpeechConfig:
    d = GoogleSpeechConfig()
    values = {k: _coerce(getattr(d, k), raw.get(k, getattr(d, k))) for k in d.__dataclass_fields__ if k != "extra_phrases"}  # noqa: E501
    phrases = raw.get("extra_phrases", d.extra_phrases)
    if isinstance(phrases, str):
        phrases = [phrases]
    values["extra_phrases"] = tuple(str(p) for p in phrases)
    values["location"] = _choice("transcribe.google", "location", values["location"], GOOGLE_LOCATIONS)
    return GoogleSpeechConfig(**values)


def default_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "ShiurPipeline" if base else Path.home() / ".shiur"


def _coerce(default, value):
    """A config value as the type of its default (a TOML bool or number stays one; "false" is False)."""
    if isinstance(default, bool):
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    return type(default)(value)


def load_config(config_path: Path | None = None, data_dir: Path | None = None) -> Config:
    raw: dict = {}
    if config_path is not None:
        with open(config_path, "rb") as f:
            raw = tomllib.load(f)
    paths = raw.get("paths", {})
    retry = raw.get("retry", {})
    disk = raw.get("disk", {})
    quiet = raw.get("quiet", {})
    qd = QuietConfig()
    fd = FilterConfig()
    flt = raw.get("filter", {})
    td = TrimConfig()
    trm = raw.get("trim", {})
    tcd = TranscribeConfig()
    tsc = raw.get("transcribe", {})
    ed = EditConfig()
    edt = raw.get("edit", {})
    dg = DigestConfig()
    dgr = raw.get("digest", {})
    ml = MailConfig()
    mlr = raw.get("mail", {})
    sd = SourceConfig()
    src = raw.get("source", {})
    chosen_dir = data_dir or (Path(paths["data_dir"]) if "data_dir" in paths else default_data_dir())
    return Config(
        data_dir=chosen_dir,
        retry=RetryConfig(
            max_attempts=int(retry.get("max_attempts", 5)),
            base_delay_s=float(retry.get("base_delay_s", 30)),
            max_delay_s=float(retry.get("max_delay_s", 3600)),
        ),
        disk=DiskConfig(
            largest_file_gb=float(disk.get("largest_file_gb", 3.6)),
            pause_factor=float(disk.get("pause_factor", 2.5)),
            warn_factor=float(disk.get("warn_factor", 5.0)),
        ),
        quiet=QuietConfig(
            enabled=bool(quiet.get("enabled", qd.enabled)),
            latitude=float(quiet.get("latitude", qd.latitude)),
            longitude=float(quiet.get("longitude", qd.longitude)),
            altitude=float(quiet.get("altitude", qd.altitude)),
            timezone=str(quiet.get("timezone", qd.timezone)),
            candle_lighting_minutes=int(quiet.get("candle_lighting_minutes", qd.candle_lighting_minutes)),
            havdalah_minutes=int(quiet.get("havdalah_minutes", qd.havdalah_minutes)),
            fixed_hours=str(quiet.get("fixed_hours", qd.fixed_hours)),
            pause_processing=bool(quiet.get("pause_processing", qd.pause_processing)),
        ),
        filter=FilterConfig(
            min_minutes=float(flt.get("min_minutes", fd.min_minutes)),
            sample_start_s=float(flt.get("sample_start_s", fd.sample_start_s)),
            sample_end_s=float(flt.get("sample_end_s", fd.sample_end_s)),
            min_confidence=float(flt.get("min_confidence", fd.min_confidence)),
        ),
        trim=TrimConfig(**{k: float(trm.get(k, getattr(td, k))) for k in td.__dataclass_fields__}),
        transcribe=TranscribeConfig(
            model=str(tsc.get("model", tcd.model)),
            threads=int(tsc.get("threads", tcd.threads)),
            initial_prompt=str(tsc.get("initial_prompt", tcd.initial_prompt)),
            mode=_transcribe_mode(tsc.get("mode", tcd.mode)),
            popup_timeout_s=float(tsc.get("popup_timeout_s", tcd.popup_timeout_s)),
            connect_check_s=float(tsc.get("connect_check_s", tcd.connect_check_s)),
            device_check_s=float(tsc.get("device_check_s", tcd.device_check_s)),
            speed_ratio=float(tsc.get("speed_ratio", tcd.speed_ratio)),
            engine=_choice("transcribe", "engine", tsc.get("engine", tcd.engine), TRANSCRIBE_ENGINES),
            google=_google_config(tsc.get("google", {})),
        ),
        edit=EditConfig(
            **{k: type(getattr(ed, k))(edt.get(k, getattr(ed, k))) for k in ed.__dataclass_fields__}
        ),
        thumbnail=_thumbnail_config(raw.get("thumbnail", {})),
        shorts=_shorts_config(raw.get("shorts", {})),
        digest=DigestConfig(**{k: _coerce(getattr(dg, k), dgr.get(k, getattr(dg, k))) for k in dg.__dataclass_fields__}),
        mail=MailConfig(**{k: _coerce(getattr(ml, k), mlr.get(k, getattr(ml, k))) for k in ml.__dataclass_fields__}),
        source=SourceConfig(**{k: str(src.get(k, getattr(sd, k))) for k in sd.__dataclass_fields__}),
        code_prefix=str(raw.get("lessons", {}).get("code_prefix", "BM")),
    )
