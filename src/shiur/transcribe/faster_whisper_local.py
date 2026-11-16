"""Hebrew speech to text with faster-whisper, on the CPU, with word timestamps.

Output JSON: {"language","duration","segments":[{"start","end","text","words":[{"start","end","word"}]}]}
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
        raise PermanentError("faster-whisper is not installed (uv sync --group phase0)") from e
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


def step_accepted(ctx, lesson):
    """The real ACCEPTED step: transcribe the lesson's main (longest) recording in full. The WAV is
    temporary and deleted afterwards; `transcript.json` is the artifact, on the raw timeline."""
    from ..models import ArtifactSpec, State, StepResult
    from . import audio

    import time

    from .choice import SKIP, effective_choice, record_ratio

    # Not asked yet (no gate in use) counts as "transcribe", which is how the pipeline always worked.
    if effective_choice(lesson, ctx.cfg.transcribe) == SKIP:
        return StepResult(State.TRANSCRIBED, data_updates={"transcribe": SKIP})
    if ctx.transcriber is None:
        raise PermanentError("no transcriber configured")
    rows, profiles = ctx.db.recordings_for(lesson.id), ctx.db.profiles_for(lesson.id)
    if not rows or not profiles:
        raise PermanentError(f"{lesson.code}: no probed recording to transcribe")
    main = max(range(len(profiles)), key=lambda i: profiles[i].duration)
    work = ctx.cfg.work_dir / lesson.code
    video = work / "raw" / Path(rows[main]["phone_path"]).name
    out = work / "transcript.json"
    if load_valid(out) is None:
        started = time.monotonic()
        wav = audio.extract(video, work / "audio.wav")
        ctx.transcriber.transcribe(wav, out)
        wav.unlink(missing_ok=True)
        faults.crash_point("after_effect")
        record_ratio(ctx.db, time.monotonic() - started, profiles[main].duration)  # learn this PC's speed
    return StepResult(State.TRANSCRIBED, [ArtifactSpec("transcript", out)], data_updates={"transcribe": "full"})
