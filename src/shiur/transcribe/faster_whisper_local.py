"""Hebrew speech to text with faster-whisper, on the CPU, with word timestamps.

Output JSON: {"language","duration","segments":[{"start","end","text","words":[{"start","end","word"}]}]}
(a transcript of only the start and the end also has "windows": [[start, end], ...], the parts covered)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from .. import faults
from ..config import TranscribeConfig
from ..errors import PermanentError
from ..fsutil import atomic_write_text
from ..models import Transcript
from .audio import below_normal_priority


def _default_model_factory(cfg: TranscribeConfig) -> Any:
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise PermanentError("faster-whisper is not installed (run `uv sync`)") from e
    return WhisperModel(cfg.model, device="cpu", compute_type="int8", cpu_threads=cfg.threads)


def load_valid(path: Path) -> Transcript | None:
    """The transcript in `path`, or None if it is missing or not a complete, well-formed one."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        segments = data["segments"]
        ok = (
            isinstance(data["language"], str)
            and isinstance(data["duration"], (int, float))
            and isinstance(segments, list)
            and all(
                isinstance(s.get("text"), str) and isinstance(s.get("start"), (int, float))
                and isinstance(s.get("end"), (int, float)) and isinstance(s.get("words"), list)
                for s in segments
            )
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return Transcript(data["language"], float(data["duration"]), tuple(segments)) if ok else None


def read_wav(path: Path) -> Any:
    """A 16 kHz mono 16-bit WAV (what `audio.extract` writes) as float32 samples in [-1, 1].

    Handing faster-whisper an array instead of a path avoids its use of PyAV to decode files,
    which broke with PyAV 19 ("open() got an unexpected keyword argument 'metadata_errors'")."""
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
            raise PermanentError(f"{Path(path).name} is not 16 kHz mono 16-bit audio")
        data = w.readframes(w.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


class FasterWhisperTranscriber:
    def __init__(self, cfg: TranscribeConfig, model_factory: Callable[[TranscribeConfig], Any] | None = None) -> None:
        self.cfg = cfg
        self._factory = model_factory or (lambda c: _default_model_factory(c))  # looked up when used
        self._model: Any = None

    def transcribe(self, wav_path: Path, out_json: Path) -> Transcript:
        existing = load_valid(out_json)
        if existing is not None:
            return existing  # already done: no work
        with below_normal_priority():
            if self._model is None:
                self._model = self._factory(self.cfg)
            segments, info = self._model.transcribe(
                read_wav(wav_path),
                language="he",
                vad_filter=True,
                word_timestamps=True,
                initial_prompt=self.cfg.initial_prompt or None,
            )
            out = [
                {
                    "start": float(s.start),
                    "end": float(s.end),
                    "text": s.text.strip(),
                    "words": [
                        {"start": float(w.start), "end": float(w.end), "word": w.word.strip()}
                        for w in (s.words or [])
                    ],
                }
                for s in segments  # a generator: the real work happens here
            ]
        result = {"language": "he", "duration": float(info.duration), "segments": out}
        atomic_write_text(Path(out_json), json.dumps(result, ensure_ascii=False))
        return Transcript("he", result["duration"], tuple(out))


def edge_windows(duration_s: float, head_minutes: float, tail_minutes: float) -> list[tuple[float, float]] | None:
    """The two parts the trim planner reads (start, end on the raw timeline), or None when they touch
    or overlap, so transcribing the whole recording costs no more."""
    head_end, tail_start = head_minutes * 60, duration_s - tail_minutes * 60
    if head_end <= 0 or tail_start <= head_end:
        return None
    return [(0.0, head_end), (tail_start, duration_s)]


def _shifted(segments: list, by: float) -> list:
    return [
        {**s, "start": float(s["start"]) + by, "end": float(s["end"]) + by,
         "words": [{**w, "start": float(w["start"]) + by, "end": float(w["end"]) + by} for w in s["words"]]}
        for s in segments
    ]


def step_accepted(ctx, lesson):
    """The real ACCEPTED step: transcribe the lesson's main (longest) recording, in full or (choice
    "edges") only its first and last minutes. The WAVs are temporary and deleted afterwards;
    `transcript.json` is the artifact, on the raw timeline, with the full duration either way."""
    from ..models import ArtifactSpec, State, StepResult
    from . import audio

    import time

    from .choice import EDGES, FULL, SKIP, effective_choice, record_ratio

    # Not asked yet (no gate in use) counts as "transcribe", which is how the pipeline always worked.
    choice = effective_choice(lesson, ctx.cfg.transcribe)
    if choice == SKIP:
        return StepResult(State.TRANSCRIBED, data_updates={"transcribe": SKIP})
    if ctx.transcriber is None:
        raise PermanentError("no transcriber configured")
    rows, profiles = ctx.db.recordings_for(lesson.id), ctx.db.profiles_for(lesson.id)
    if not rows or not profiles:
        raise PermanentError(f"{lesson.code}: no probed recording to transcribe")
    main = max(range(len(profiles)), key=lambda i: profiles[i].duration)
    duration = profiles[main].duration
    work = ctx.cfg.work_dir / lesson.code
    video = work / "raw" / Path(rows[main]["phone_path"]).name
    out = work / "transcript.json"
    windows = edge_windows(duration, ctx.cfg.trim.head_minutes, ctx.cfg.trim.tail_minutes) if choice == EDGES else None
    if load_valid(out) is None:
        started, audio_s = time.monotonic(), 0.0
        if windows is None:
            wav = audio.extract(video, work / "audio.wav")
            ctx.transcriber.transcribe(wav, out)
            wav.unlink(missing_ok=True)
            audio_s = duration
        else:
            # Each part in its own file, so a crash between them keeps the finished one.
            parts = []
            for i, (start, end) in enumerate(windows):
                part = work / f"transcript.edge{i}.json"
                if load_valid(part) is None:
                    last = i == len(windows) - 1  # the last part runs to the real end of the file
                    wav = audio.extract(video, work / f"audio.edge{i}.wav", start, None if last else end)
                    ctx.transcriber.transcribe(wav, part)
                    wav.unlink(missing_ok=True)
                    audio_s += end - start
                parts.append((start, load_valid(part)))
            segments = [s for start, t in parts for s in _shifted(list(t.segments), start)]
            merged = {"language": "he", "duration": float(duration), "segments": segments,
                      "windows": [list(w) for w in windows]}
            atomic_write_text(out, json.dumps(merged, ensure_ascii=False))
            for i in range(len(windows)):
                (work / f"transcript.edge{i}.json").unlink(missing_ok=True)
        faults.crash_point("after_effect")
        if ctx.cfg.transcribe.engine == "local":  # the cloud engine's time is waiting, not this PC's speed
            record_ratio(ctx.db, time.monotonic() - started, audio_s)  # learn this PC's speed
    # Edges of a recording too short to have two separate parts were transcribed whole: a full transcript.
    done = EDGES if windows is not None else FULL
    return StepResult(State.TRANSCRIBED, [ArtifactSpec("transcript", out)], data_updates={"transcribe": done})
