"""Phase 0 benchmark: how fast, and how well, can this PC transcribe Hebrew?

This decides local versus cloud transcription. Run on the OFFICE PC with a real lesson:

    uv sync --group phase0
    uv run python tools/bench_transcribe.py "C:\\path\\to\\lesson.MOV" --seconds 300

The first run DOWNLOADS the speech model (over a gigabyte) from huggingface.co. Nothing from your
video leaves the PC. Read the saved transcript file (UTF-8; open it in Notepad) and judge the
Hebrew: names, Aramaic phrases, quotations. Compare models with --models. Interface checked
against the faster-whisper documentation on 2026-11-12; not yet run on this PC.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_MODELS = ["ivrit-ai/whisper-large-v3-turbo-ct2"]


# ---------------------------------------------------------------- pure helpers (tested)


def extract_audio_command(ffmpeg: str, sample: str, start: float, seconds: float, out_wav: str) -> list[str]:
    """16 kHz mono WAV of the excerpt, the format speech models expect."""
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", str(start), "-t", str(seconds),
            "-i", sample, "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", out_wav]


def realtime_factor(audio_seconds: float, work_seconds: float) -> float:
    """Audio seconds transcribed per second of work. Above 1 is faster than real time."""
    return audio_seconds / work_seconds if work_seconds > 0 else 0.0


def hours_to_transcribe(factor: float, audio_hours: float = 1.0) -> float | None:
    return audio_hours / factor if factor > 0 else None


def verdict(factor: float) -> str:
    """The thresholds from PLAN.md, section 2: up to about 1.5 hours of work per audio hour is fine."""
    if factor <= 0:
        return "no result"
    needed = 1.0 / factor
    if needed <= 1.0:
        return "FAST ENOUGH: local transcription is comfortable"
    if needed <= 1.5:
        return "ACCEPTABLE: local transcription works, possibly overnight"
    return "TOO SLOW for the weekly volume: try a smaller model, overnight batches, or cloud transcription"


def format_summary(model: str, load_s: float, audio_s: float, work_s: float, words: int) -> list[str]:
    factor = realtime_factor(audio_s, work_s)
    hour = hours_to_transcribe(factor)
    return [
        f"model: {model}",
        f"  loading the model: {load_s:.0f} s",
        f"  transcribed {audio_s:.0f} s of audio in {work_s:.0f} s = {factor:.2f}x realtime, {words} words",
        f"  one hour of audio would take about {hour * 60:.0f} minutes" if hour else "  (no speed)",
        f"  verdict: {verdict(factor)}",
    ]


# ---------------------------------------------------------------- running


def prepare_audio(sample: str, start: float, seconds: float, workdir: Path, say) -> tuple[str, float]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        say("ffmpeg not found: transcribing the whole file instead of an excerpt (the speed is still valid per audio second).")
        return sample, 0.0
    wav = str(workdir / "excerpt.wav")
    proc = subprocess.run(extract_audio_command(ffmpeg, sample, start, seconds, wav), capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        raise RuntimeError("could not extract audio: " + proc.stderr.strip()[-300:])
    return wav, seconds


def transcribe_with(model_name: str, audio: str, args, say, out_dir: Path) -> None:
    from faster_whisper import WhisperModel

    say(f"\nLoading {model_name} (first time: downloads the model)...")
    began = time.perf_counter()
    kwargs = {"device": "cpu", "compute_type": args.compute}
    if args.threads:
        kwargs["cpu_threads"] = args.threads
    model = WhisperModel(model_name, **kwargs)
    load_s = time.perf_counter() - began

    began = time.perf_counter()
    segments, info = model.transcribe(audio, language="he", beam_size=args.beam, vad_filter=args.vad)
    text_parts = []
    audio_seconds = 0.0
    for segment in segments:  # the work happens while iterating
        text_parts.append(f"[{segment.start:7.1f}] {segment.text.strip()}")
        audio_seconds = max(audio_seconds, segment.end)
    work_s = time.perf_counter() - began
    duration = getattr(info, "duration", None) or audio_seconds

    safe = model_name.replace("/", "_")
    transcript = out_dir / f"transcript_{safe}.txt"
    transcript.write_text("\n".join(text_parts) + "\n", encoding="utf-8")
    words = sum(len(p.split()) for p in text_parts)
    for line in format_summary(model_name, load_s, duration, work_s, words):
        say(line)
    say(f"  transcript saved to {transcript} (open in Notepad and judge the Hebrew)")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("sample", help="a real lesson video (or audio file)")
    parser.add_argument("--start", type=float, default=300.0, help="seconds into the lesson to start (skip the setup)")
    parser.add_argument("--seconds", type=float, default=300.0, help="how much audio to transcribe")
    parser.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    parser.add_argument("--compute", default="int8", help="CPU number format; int8 is the fast one")
    parser.add_argument("--threads", type=int, default=os.cpu_count() or 4)
    parser.add_argument("--beam", type=int, default=1, help="1 is fastest; 5 is the library default")
    parser.add_argument("--vad", action="store_true", help="skip silence (can speed things up)")
    parser.add_argument("--out", default="bench_transcribe_out")
    parser.add_argument("--report", default="bench_transcribe_report.txt")
    args = parser.parse_args()

    lines: list[str] = []

    def say(text: str = "") -> None:
        user = os.environ.get("USERNAME")
        if user:
            text = text.replace(user, "<user>")
        lines.append(text)
        print(text, flush=True)

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    say(f"Hebrew transcription benchmark; cpu threads available {os.cpu_count()}, using {args.threads}; "
        f"compute {args.compute}, beam {args.beam}, vad {args.vad}")
    code = 0
    with tempfile.TemporaryDirectory() as tmp:
        try:
            audio, _ = prepare_audio(args.sample, args.start, args.seconds, Path(tmp), say)
            for model_name in args.models:
                transcribe_with(model_name, audio, args, say, out_dir)
        except Exception as exc:  # noqa: BLE001 - report the failure instead of hiding it
            say(f"FAILED: {type(exc).__name__}: {exc}")
            code = 1
    Path(args.report).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nReport saved to {args.report}; paste its contents back into the chat "
          f"(the transcript files in {out_dir} are for you to read, not to send).")
    return code


if __name__ == "__main__":
    sys.exit(main())
