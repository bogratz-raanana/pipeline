"""Phase 0 benchmark: how fast can this PC turn a real iPhone video into the final 1080p 30 fps?

Run on the OFFICE PC after installing FFmpeg. It reads one sample video and writes short test
encodes into a folder; it changes nothing else.

    uv run python tools/bench_encode.py "C:\\path\\to\\lesson.MOV" --seconds 120

Each variant encodes the same excerpt, so the speeds can be compared. "x realtime" above 1 means
faster than the video plays. WATCH the output files (they are kept) to judge quality: software
(libx264) versus Intel Quick Sync (h264_qsv). Variants whose encoder is missing are skipped, and a
variant that fails is reported with FFmpeg's message, not hidden. FFmpeg arguments are written from
documentation and have NOT yet been run on this PC; that is what this script is for.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

FINAL_FILTER = "scale=1920:1080:flags=bicubic,fps=30"


@dataclass(frozen=True)
class Variant:
    name: str
    encoder: str  # encoder that must exist in this FFmpeg build
    pre_input: tuple[str, ...] = ()
    video_filter: str | None = None
    codec_args: tuple[str, ...] = ()
    audio_only: bool = False
    note: str = ""


VARIANTS: dict[str, Variant] = {
    v.name: v
    for v in (
        Variant(
            "libx264",
            "libx264",
            video_filter=FINAL_FILTER,
            codec_args=("-c:v", "libx264", "-preset", "medium", "-crf", "21", "-pix_fmt", "yuv420p"),
            note="software, best quality for its size",
        ),
        Variant(
            "libx264-veryfast",
            "libx264",
            video_filter=FINAL_FILTER,
            codec_args=("-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"),
            note="software, quicker and a little larger",
        ),
        Variant(
            "qsv-software-decode",
            "h264_qsv",
            video_filter=FINAL_FILTER + ",format=nv12",
            codec_args=("-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "23"),
            note="Intel Quick Sync encode, CPU decode",
        ),
        Variant(
            "qsv-hardware-decode",
            "h264_qsv",
            pre_input=("-hwaccel", "qsv", "-hwaccel_output_format", "qsv"),
            video_filter="vpp_qsv=w=1920:h=1080:framerate=30",
            codec_args=("-c:v", "h264_qsv", "-preset", "medium", "-global_quality", "23"),
            note="Intel Quick Sync for decode, scale and encode (experimental arguments)",
        ),
        Variant(
            "audio-chain",
            "aac",
            video_filter=None,
            codec_args=("-af", "highpass=f=80,afftdn,loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k"),
            audio_only=True,
            note="noise reduction and loudness for the audio",
        ),
    )
}


@dataclass
class Result:
    name: str
    ok: bool
    seconds: float = 0.0
    speed: float = 0.0  # excerpt seconds encoded per second of work ("x realtime")
    size_bytes: int = 0
    message: str = ""
    out_path: str = ""


# ---------------------------------------------------------------- pure helpers (tested)


def build_command(ffmpeg: str, sample: str, variant: Variant, start: float, seconds: float, out_path: str) -> list[str]:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *variant.pre_input]
    command += ["-ss", str(start), "-t", str(seconds), "-i", sample]
    if variant.audio_only:
        command += ["-vn", *variant.codec_args]
    else:
        if variant.video_filter:
            command += ["-vf", variant.video_filter]
        command += [*variant.codec_args, "-an"]
    command.append(out_path)
    return command


def speed_of(excerpt_seconds: float, work_seconds: float) -> float:
    return excerpt_seconds / work_seconds if work_seconds > 0 else 0.0


def minutes_for_one_hour(speed: float) -> float | None:
    return 60.0 / speed if speed > 0 else None


def available_encoders(encoders_output: str) -> set[str]:
    found = set()
    for line in encoders_output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6:  # flags column, then the name
            found.add(parts[1])
    return found


def format_result(r: Result) -> str:
    if not r.ok:
        return f"  {r.name:<22} FAILED  {r.message}"
    hour = minutes_for_one_hour(r.speed)
    return (
        f"  {r.name:<22} {r.speed:5.2f}x realtime   one hour would take about "
        f"{hour:.0f} min   output {r.size_bytes / 1e6:.0f} MB"
    )


# ---------------------------------------------------------------- running


def run_variant(ffmpeg: str, sample: str, variant: Variant, start: float, seconds: float, out_dir: Path) -> Result:
    out_path = out_dir / f"{variant.name}.{'m4a' if variant.audio_only else 'mp4'}"
    command = build_command(ffmpeg, sample, variant, start, seconds, str(out_path))
    began = time.perf_counter()
    proc = subprocess.run(command, capture_output=True, text=True, errors="replace")
    elapsed = time.perf_counter() - began
    if proc.returncode != 0 or not out_path.exists():
        tail = " | ".join(proc.stderr.strip().splitlines()[-3:])
        return Result(variant.name, False, elapsed, message=tail or f"exit code {proc.returncode}")
    return Result(variant.name, True, elapsed, speed_of(seconds, elapsed), out_path.stat().st_size, out_path=str(out_path))


def probe_sample(sample: str, say) -> None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        say("ffprobe not found; skipping the description of the sample")
        return
    out = subprocess.run(
        [ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", sample],
        capture_output=True, text=True, errors="replace",
    )
    if out.returncode != 0:
        say("ffprobe could not read the sample: " + out.stderr.strip()[:200])
        return
    document = json.loads(out.stdout)
    Path("sample_probe.json").write_text(json.dumps(document, indent=2), encoding="utf-8")
    say("ffprobe output saved as sample_probe.json (send it too: it becomes a real test sample)")
    try:
        from shiur.capture import CaptureProfile, plan_normalization

        profile = CaptureProfile.from_ffprobe(document)
        plan = plan_normalization(profile)
        say(f"Sample was shot as: {profile.label}")
        say(f"  needs: tone-map={plan.tonemap_to_sdr}, scale={plan.scale}, fit={plan.fit}, fps={plan.fps_action}, "
            f"work factor {plan.work_factor}, warnings {list(plan.warnings)}")
    except Exception as exc:  # noqa: BLE001 - description is a bonus, never fatal
        say(f"(could not describe the sample with shiur.capture: {exc})")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sample", help="a real lesson video")
    parser.add_argument("--start", type=float, default=60.0, help="seconds into the video to start")
    parser.add_argument("--seconds", type=float, default=120.0, help="length of the excerpt to encode")
    parser.add_argument("--out", default="bench_encode_out")
    parser.add_argument("--only", nargs="*", help="run only these variants")
    parser.add_argument("--report", default="bench_encode_report.txt")
    args = parser.parse_args()

    lines: list[str] = []

    def say(text: str = "") -> None:
        user = os.environ.get("USERNAME")
        if user:
            text = text.replace(user, "<user>")
        lines.append(text)
        print(text, flush=True)

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        say("ffmpeg not found on PATH. Install a full build first (see PLAN.md, setup step 2).")
        return 2
    say(subprocess.run([ffmpeg, "-version"], capture_output=True, text=True).stdout.splitlines()[0])
    encoders = available_encoders(subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout)
    say(f"cpu threads: {os.cpu_count()}")
    probe_sample(args.sample, say)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    say(f"\nEncoding {args.seconds:.0f} s starting at {args.start:.0f} s:")
    results: list[Result] = []
    for variant in VARIANTS.values():
        if args.only and variant.name not in args.only:
            continue
        if variant.encoder not in encoders:
            say(f"  {variant.name:<22} skipped: this FFmpeg has no {variant.encoder}")
            continue
        result = run_variant(ffmpeg, args.sample, variant, args.start, args.seconds, out_dir)
        results.append(result)
        say(format_result(result) + f"   ({variant.note})")

    say(f"\nOpen the files in {out_dir} and compare them by eye (quality, blockiness, colours).")
    Path(args.report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Report saved to {args.report}; paste its contents back into the chat.")
    return 0 if results and any(r.ok for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
