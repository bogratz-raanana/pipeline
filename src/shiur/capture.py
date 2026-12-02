"""How a recording was shot, and what that means for processing.

Lessons will not all be filmed the same way: today 4K 60 fps, tomorrow 1080p 30 fps, sometimes
HDR, sometimes held upright, later a second phone for another angle. Each recording therefore
carries its own `CaptureProfile` (read once with ffprobe when it arrives) and the pipeline asks
`plan_normalization` what has to happen to bring it to the single output format.

Warnings are CODES, not sentences: all user-facing text is Hebrew and lives in the email
templates. `describe()` gives an English line for logs only.

This module decides WHAT must be done (tone-map, pad, change frame rate). Building the actual
FFmpeg filter strings is the renderer's job and must be tested against a real FFmpeg.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Any, Mapping

from .errors import PermanentError

# ffprobe `color_transfer` values that mean HDR.
HDR_TRANSFERS = {"smpte2084": "PQ", "arib-std-b67": "HLG"}

# Warning codes (translated into Hebrew by the email templates).
HEAVY_SOURCE = "heavy_source"
HDR_TONEMAPPED = "hdr_tonemapped"
PORTRAIT_PADDED = "portrait_padded"
ODD_ASPECT_PADDED = "odd_aspect_padded"
NO_AUDIO = "no_audio"
UPSCALED = "upscaled"
FPS_REDUCED = "fps_reduced"
FPS_RAISED = "fps_raised"
VFR_CONVERTED = "vfr_converted"

_ENGLISH = {
    HEAVY_SOURCE: "heavy source: much slower to process and much larger than 1080p 30 fps",
    HDR_TONEMAPPED: "HDR source converted to SDR; colours may differ slightly",
    PORTRAIT_PADDED: "portrait video placed on a landscape frame with side bars",
    ODD_ASPECT_PADDED: "unusual picture shape placed on a 16:9 frame with bars",
    NO_AUDIO: "no audio track",
    UPSCALED: "source is smaller than the output and will be enlarged",
    FPS_REDUCED: "frame rate reduced to the output frame rate",
    FPS_RAISED: "frame rate raised to the output frame rate by repeating frames",
    VFR_CONVERTED: "variable frame rate converted to constant",
}


def describe(code: str) -> str:
    return _ENGLISH.get(code, code)


class ProbeError(PermanentError):
    """The file has no usable video, so retrying will not help."""


def _fps(value: Any) -> float:
    try:
        return float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError):
        return 0.0


@dataclass(frozen=True)
class CaptureProfile:
    """Facts about one recording. Width and height are as DISPLAYED (rotation already applied)."""

    width: int
    height: int
    fps: float
    codec: str
    bit_depth: int
    color_transfer: str | None
    dolby_vision: bool
    rotation: int
    variable_frame_rate: bool
    duration: float
    bitrate: int | None
    size_bytes: int | None
    has_audio: bool
    audio_channels: int

    # ------------------------------------------------------------ derived facts

    @property
    def hdr(self) -> bool:
        return self.dolby_vision or self.color_transfer in HDR_TRANSFERS

    @property
    def hdr_kind(self) -> str | None:
        if self.dolby_vision:
            return "Dolby Vision"
        return HDR_TRANSFERS.get(self.color_transfer or "")

    @property
    def is_portrait(self) -> bool:
        return self.height > self.width

    @property
    def work_factor(self) -> float:
        """Processing weight relative to 1080p at 30 fps (4K at 60 fps is 8)."""
        return (self.width * self.height) / (1920 * 1080) * (self.fps / 30.0)

    @property
    def bytes_per_hour(self) -> float | None:
        if self.size_bytes and self.duration:
            return self.size_bytes / self.duration * 3600
        return None

    @property
    def label(self) -> str:
        short = min(self.width, self.height)
        if short >= 2160:
            res = "4K"
        elif short >= 1440:
            res = "1440p"
        elif short >= 1080:
            res = "1080p"
        elif short >= 720:
            res = "720p"
        else:
            res = f"{short}p"
        codec = {"hevc": "HEVC", "h264": "H.264"}.get(self.codec, self.codec.upper())
        parts = [f"{res}{round(self.fps)}", codec, "HDR" if self.hdr else "SDR"]
        if self.is_portrait:
            parts.append("portrait")
        return " ".join(parts)

    # ------------------------------------------------------------ storage

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "CaptureProfile":
        return cls(**json.loads(text))

    @classmethod
    def from_ffprobe(cls, probe: Mapping[str, Any], size_bytes: int | None = None) -> "CaptureProfile":
        """Build a profile from `ffprobe -show_streams -show_format -of json` output."""
        streams = probe.get("streams") or []
        video = next(
            (
                s
                for s in streams
                if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
            ),
            None,
        )
        if video is None or not video.get("width") or not video.get("height"):
            raise ProbeError("the file has no video stream")
        fmt = probe.get("format") or {}

        width, height = int(video["width"]), int(video["height"])
        rotation = 0
        for side in video.get("side_data_list") or []:
            if "rotation" in side:
                rotation = int(float(side["rotation"]))
        if not rotation and (video.get("tags") or {}).get("rotate"):
            rotation = int(float(video["tags"]["rotate"]))
        rotation %= 360
        if rotation in (90, 270):
            width, height = height, width

        average, nominal = _fps(video.get("avg_frame_rate")), _fps(video.get("r_frame_rate"))
        fps = average or nominal
        vfr = bool(average and nominal and abs(average - nominal) / max(average, nominal) > 0.02)

        pix_fmt = str(video.get("pix_fmt") or "")
        depth = int(video.get("bits_per_raw_sample") or (10 if "10" in pix_fmt else 8))
        dolby = any(
            str(side.get("side_data_type", "")).startswith("DOVI")
            for side in video.get("side_data_list") or []
        )
        audio = [s for s in streams if s.get("codec_type") == "audio"]

        def number(*values: Any) -> float | None:
            for v in values:
                try:
                    if v not in (None, "N/A"):
                        return float(v)
                except (TypeError, ValueError):
                    continue
            return None

        duration = number(video.get("duration"), fmt.get("duration")) or 0.0
        bitrate = number(fmt.get("bit_rate"), video.get("bit_rate"))
        size = number(fmt.get("size"), size_bytes)
        return cls(
            width=width,
            height=height,
            fps=round(fps, 3),
            codec=str(video.get("codec_name") or "unknown"),
            bit_depth=depth,
            color_transfer=video.get("color_transfer"),
            dolby_vision=dolby,
            rotation=rotation,
            variable_frame_rate=vfr,
            duration=duration,
            bitrate=int(bitrate) if bitrate else None,
            size_bytes=int(size) if size else None,
            has_audio=bool(audio),
            audio_channels=int(audio[0].get("channels") or 0) if audio else 0,
        )


@dataclass(frozen=True)
class OutputTarget:
    width: int = 1920
    height: int = 1080
    fps: int = 30


def output_fps(source_fps: float, setting: int = 0, max_fps: int = 60) -> int:
    """The frame rate of the finished video: `setting` when the owner fixed one, otherwise the
    recording's own rate (59.94 becomes 60), never above `max_fps`."""
    if setting > 0:
        return setting
    return max(1, min(round(source_fps), max_fps))


def target_for(profile: CaptureProfile, setting: int = 0, max_fps: int = 60) -> OutputTarget:
    return OutputTarget(fps=output_fps(profile.fps, setting, max_fps))


@dataclass(frozen=True)
class NormalizationPlan:
    """What must happen to bring one recording to the output format."""

    tonemap_to_sdr: bool
    scale: str  # "none" | "downscale" | "upscale"
    fit: str  # "fill" (same shape as the output) | "pad" (bars; content is never cropped)
    fps_action: str  # "none" | "reduce" | "raise"
    force_constant_fps: bool  # always true: the output has one steady frame rate
    work_factor: float
    warnings: tuple[str, ...]


def plan_normalization(profile: CaptureProfile, target: OutputTarget = OutputTarget()) -> NormalizationPlan:
    warnings: list[str] = []

    source_shape = profile.width / profile.height
    target_shape = target.width / target.height
    fit = "fill" if abs(source_shape / target_shape - 1) < 0.01 else "pad"
    if fit == "pad":
        warnings.append(PORTRAIT_PADDED if profile.is_portrait else ODD_ASPECT_PADDED)

    # Never crop: a lesson's picture is scaled to fit inside the frame, bars fill the rest.
    factor = min(target.width / profile.width, target.height / profile.height)
    if factor < 0.99:
        scale = "downscale"
    elif factor > 1.01:
        scale = "upscale"
        warnings.append(UPSCALED)
    else:
        scale = "none"

    if profile.fps > target.fps * 1.01:
        fps_action = "reduce"
        warnings.append(FPS_REDUCED)
    elif profile.fps < target.fps * 0.99:
        fps_action = "raise"
        warnings.append(FPS_RAISED)
    else:
        fps_action = "none"
    if profile.variable_frame_rate:
        warnings.append(VFR_CONVERTED)

    if profile.hdr:
        warnings.append(HDR_TONEMAPPED)
    if not profile.has_audio:
        warnings.append(NO_AUDIO)
    if profile.work_factor >= 4:
        warnings.append(HEAVY_SOURCE)

    return NormalizationPlan(
        tonemap_to_sdr=profile.hdr,
        scale=scale,
        fit=fit,
        fps_action=fps_action,
        force_constant_fps=True,
        work_factor=round(profile.work_factor, 2),
        warnings=tuple(dict.fromkeys(warnings)),
    )
