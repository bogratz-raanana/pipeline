"""Turn an edit list into the finished video with one FFmpeg command.

NOT YET CHECKED AGAINST A REAL FFMPEG. The command and filter text are built by tested pure
functions, but nobody has run the result: FFmpeg was not installed when this was written. The
first real run (4K 60 fps, HDR, portrait, variable frame rate, no audio) will probably need small
corrections to the filter strings.

Steps: (1) measure the loudness of the body audio; (2) render everything, applying the measured
values; the output is written under a temporary name and renamed when complete.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from ..capture import NormalizationPlan
from ..config import EditConfig
from ..errors import PermanentError, RetryableError
from ..fsutil import atomic_write_text, replace_durably, sha256_file
from . import audio_chain
from .edl import Edl, validate

TONEMAP = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p"
)
GENERIC_PLAN = NormalizationPlan(False, "none", "pad", "none", True, 1.0, ())  # intro and outro


@dataclass(frozen=True)
class RenderResult:
    path: Path
    intro_duration: float
    body_duration: float


def video_norm(plan: NormalizationPlan, cfg: EditConfig) -> str:
    """Frame rate first (cheap on 60 fps sources), then tone-map, scale/pad, square pixels."""
    w, h = cfg.width, cfg.height
    parts = [f"fps={cfg.fps}"]
    if plan.tonemap_to_sdr:
        parts.append(TONEMAP)
    if plan.fit == "fill":
        parts.append(f"scale={w}:{h}:flags=lanczos")
    else:  # never crop: shrink to fit, bars fill the rest
        parts.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos")
        parts.append(f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black")
    # setparams: the frames themselves must carry BT.709, or the encoder writes "unknown" (found with a real FFmpeg)
    parts += ["setsar=1", "format=yuv420p", "setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"]
    return ",".join(parts)


_AUDIO_FMT = "aresample=48000,aformat=channel_layouts=stereo"


def build_graph(
    edl: Edl,
    plans: Mapping[str, NormalizationPlan],
    has_audio: Mapping[str, bool],
    cfg: EditConfig,
    sources: Mapping[str, Path],
    measured: audio_chain.Measured | None = None,
    audio_only: bool = False,
) -> tuple[list[Path], str, list[str]]:
    """Returns (input files in order, filter_complex, the -map arguments)."""
    validate(edl)
    keys = sorted({s.source for s in edl.segments})
    missing = [k for k in keys if k not in sources or k not in plans or k not in has_audio]
    if missing:
        raise PermanentError(f"render: no file or profile for source {missing}")
    inputs: list[Path] = [Path(sources[k]) for k in keys]
    index = {k: i for i, k in enumerate(keys)}
    chains: list[str] = []

    for n, seg in enumerate(edl.segments):
        i = index[seg.source]
        if not audio_only:
            chains.append(
                f"[{i}:v]trim=start={seg.start:.3f}:end={seg.end:.3f},setpts=PTS-STARTPTS,"
                f"{video_norm(plans[seg.source], cfg)}[v{n}]"
            )
        if has_audio[seg.source]:
            chains.append(
                f"[{i}:a]atrim=start={seg.start:.3f}:end={seg.end:.3f},asetpts=PTS-STARTPTS,{_AUDIO_FMT}[a{n}]"
            )
        else:  # silence of the right length keeps picture and sound together
            chains.append(
                f"anullsrc=r=48000:cl=stereo,atrim=duration={seg.end - seg.start:.3f},asetpts=PTS-STARTPTS[a{n}]"
            )
    count = len(edl.segments)
    pairs = "".join(f"[v{n}][a{n}]" if not audio_only else f"[a{n}]" for n in range(count))
    tail = "[bv0][ba0]" if not audio_only else "[ba0]"
    chains.append(f"{pairs}concat=n={count}:v={0 if audio_only else 1}:a=1{tail}")
    if audio_only or measured is None:
        loud = audio_chain.loudnorm_measure()
    elif measured.silent:
        loud = "anull"  # nothing to level (a recording with no sound)
    else:
        loud = audio_chain.loudnorm_apply(measured)
    chains.append(f"[ba0]{audio_chain.cleanup(cfg.noise_reduction_db)},{loud}[ba]")
    if audio_only:
        return inputs, ";".join(chains), ["-map", "[ba]"]

    current = "bv0"
    for j, logo in enumerate(edl.logos):
        idx = len(inputs)
        inputs.append(Path(logo.path))
        chains.append(
            f"[{idx}:v]scale={round(cfg.width * logo.width)}:-1,format=rgba,"
            f"colorchannelmixer=aa={logo.opacity:g}[lg{j}]"
        )
        chains.append(
            f"[{current}][lg{j}]overlay=x={round(cfg.width * logo.x)}:y={round(cfg.height * logo.y)}[bv{j + 1}]"
        )
        current = f"bv{j + 1}"

    order = []  # (video label, audio label)
    for name, path in (("intro", edl.intro), ("outro", edl.outro)):
        if path is None:
            continue
        idx = len(inputs)
        inputs.append(Path(path))
        chains.append(f"[{idx}:v]{video_norm(GENERIC_PLAN, cfg)}[{name}v]")
        chains.append(f"[{idx}:a]{_AUDIO_FMT},{audio_chain.loudnorm_single_pass()}[{name}a]")
    if edl.intro is not None:
        order.append(("introv", "introa"))
    order.append((current, "ba"))
    if edl.outro is not None:
        order.append(("outrov", "outroa"))
    if len(order) == 1:
        chains.append(f"[{current}]null[v];[ba]anull[a]")
    else:
        chains.append("".join(f"[{v}][{a}]" for v, a in order) + f"concat=n={len(order)}:v=1:a=1[v][a]")
    return inputs, ";".join(chains), ["-map", "[v]", "-map", "[a]"]


def encoder_args(encoder: str, cfg: EditConfig) -> list[str]:
    if encoder == "libx264":
        return ["-c:v", "libx264", "-preset", cfg.preset, "-crf", str(cfg.x264_crf)]
    return ["-c:v", encoder, "-preset", cfg.preset, "-global_quality", str(cfg.qsv_quality)]


def build_command(
    ffmpeg: str, inputs: list[Path], graph: str, maps: list[str], out: Path, cfg: EditConfig, encoder: str | None
) -> list[str]:
    cmd = [ffmpeg, "-nostdin", "-hide_banner", "-y"]
    for p in inputs:
        cmd += ["-i", str(p)]
    cmd += ["-filter_complex", graph, *maps]
    if encoder is None:  # measuring: audio only, nothing written
        return cmd + ["-vn", "-f", "null", "-"]
    return cmd + [
        *encoder_args(encoder, cfg), "-pix_fmt", "yuv420p", "-r", str(cfg.fps),
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-f", "mp4", str(out),
    ]


def _probe_duration(path: Path) -> float:
    exe = shutil.which("ffprobe")
    if exe is None:
        raise PermanentError("ffprobe was not found; install FFmpeg")
    out = subprocess.run(
        [exe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    try:
        return float(out.stdout.strip())
    except ValueError as e:
        raise PermanentError(f"ffprobe could not read the duration of {path.name}") from e


def _inputs_key(edl, sources, plans, has_audio, cfg) -> str:
    """What the output was made from. A new cut (a different edit list) must never be answered with the
    earlier file, even though that file is intact."""
    stats = {}
    for name, path in sorted(sources.items()):
        try:
            st = Path(path).stat()
            stats[name] = (str(path), st.st_size, int(st.st_mtime))
        except OSError:
            stats[name] = (str(path), None, None)
    text = repr((edl, stats, sorted(plans.items(), key=lambda kv: kv[0]), sorted(has_audio.items()), cfg))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sidecar(out: Path) -> Path:
    return out.with_name(out.name + ".sha256")


def render(
    edl: Edl,
    sources: Mapping[str, Path],
    plans: Mapping[str, NormalizationPlan],
    has_audio: Mapping[str, bool],
    out_path: Path,
    cfg: EditConfig,
    *,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    probe_duration: Callable[[Path], float] = _probe_duration,
) -> RenderResult:
    """Render `edl` to `out_path`. Returns the intro and body durations (chapter offsets need them)."""
    out_path = Path(out_path)
    intro = probe_duration(Path(edl.intro)) if edl.intro else 0.0
    result = RenderResult(out_path, intro, edl.body_duration)
    side = _sidecar(out_path)
    key = _inputs_key(edl, sources, plans, has_audio, cfg)
    if out_path.is_file() and side.is_file() and side.read_text().split() == [sha256_file(out_path), key]:
        return result  # already rendered from these very inputs and untouched since
    ffmpeg = which("ffmpeg")
    if ffmpeg is None:
        raise PermanentError("ffmpeg was not found; install FFmpeg, then retry the lesson")
    flags = 0x00004000 if os.name == "nt" else 0  # below-normal priority: the PC stays usable

    def go(cmd: list[str]) -> subprocess.CompletedProcess:
        return run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, creationflags=flags)

    inputs, graph, maps = build_graph(edl, plans, has_audio, cfg, sources, audio_only=True)
    first = go(build_command(ffmpeg, inputs, graph, maps, out_path, cfg, None))
    if first.returncode != 0:
        raise RetryableError(f"loudness measurement failed: {first.stderr.strip()[-300:]}")
    measured = audio_chain.parse_measured(first.stderr)

    inputs, graph, maps = build_graph(edl, plans, has_audio, cfg, sources, measured=measured)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.stem + ".tmp.mp4")
    encoders = [cfg.encoder] + (["libx264"] if cfg.encoder != "libx264" else [])
    last = None
    for encoder in encoders:  # Quick Sync that fails to start falls back to software
        tmp.unlink(missing_ok=True)
        last = go(build_command(ffmpeg, inputs, graph, maps, tmp, cfg, encoder))
        if last.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            break
    else:
        tmp.unlink(missing_ok=True)
        raise RetryableError(f"ffmpeg render failed: {(last.stderr if last else '').strip()[-300:]}")
    replace_durably(tmp, out_path)
    atomic_write_text(side, f"{sha256_file(out_path)}\n{key}")
    return result
