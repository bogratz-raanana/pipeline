"""Hebrew speech to text with Google Cloud Speech-to-Text V2 (model chirp_3), as a `Transcriber`.

It writes the same JSON as `faster_whisper_local.py` (segments with words, on the timeline of the
audio it was given), so nothing after it can tell the engines apart.

  * Short audio (the filter's sample, the start and end of a lesson): cut at pauses into pieces of
    at most 55 seconds and sent inline to `Recognize`. Nothing is stored in the cloud.
  * Long audio (a lesson): cut at pauses into pieces of `piece_minutes`, each uploaded to the bucket
    and sent as its own `BatchRecognize` (Google allows at most 20 minutes per file with word
    timestamps, and is cutting the files-per-request limit down to 1). Each submission is an action
    in the `ActionLog`, so a restart never sends (and pays for) the same piece twice; the operation
    names are kept. While Google works the step raises `StillProcessing` and is run again later.
    Every piece's result is kept in its own file; objects are deleted from the bucket after use.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import tempfile
import urllib.parse
import wave
from pathlib import Path
from typing import Any

from ..actions import ActionLog
from ..config import TranscribeConfig
from ..errors import PermanentError, RetryableError, StillProcessing
from ..fsutil import atomic_write_text
from ..models import Transcript
from ..youtube.http import Transport
from .faster_whisper_local import load_valid
from .gcloud import GCloud, TokenProvider
from .gcs import Storage
from .silence import cut_flac, detect, plan_pieces

SYNC_PIECE_S = 55.0  # `Recognize` takes at most a minute of audio
MAX_PHRASES = 1000  # chirp_3: more is an INVALID_ARGUMENT
MAX_PHRASE_CHARS = 100
# Operation codes that mean "Google had a problem, send it again": UNAVAILABLE, DEADLINE_EXCEEDED,
# INTERNAL, RESOURCE_EXHAUSTED.
_RETRY_CODES = {4, 8, 13, 14}


# ---------------------------------------------------------------- pure helpers


def phrases_from(prompt: str, extra: tuple[str, ...] = ()) -> list[str]:
    """The glossary in `initial_prompt` (names and terms separated by commas, semicolons or lines) as the
    phrase list Google biases towards. chirp_3 ignores boost values, so there are none."""
    seen: dict[str, None] = {}
    for part in [*re.split(r"[,;\n،]+", prompt or ""), *extra]:
        clean = part.strip().strip(".").strip()
        if clean and len(clean) <= MAX_PHRASE_CHARS:
            seen.setdefault(clean, None)
    return list(seen)[:MAX_PHRASES]


def seconds(offset: Any) -> float:
    """Google's duration text ("1.200s"; absent for zero) as seconds."""
    if not offset:
        return 0.0
    return float(str(offset).rstrip("s"))


def parse_results(results: list[dict], shift: float = 0.0) -> list[dict]:
    """Google's `results` as our segments, moved `shift` seconds later. A result with words becomes a
    segment from its first word to its last; a result with text but no words keeps its text with an
    empty word list, placed after the previous one."""
    out: list[dict] = []
    cursor = shift
    for r in results:
        alts = r.get("alternatives") or []
        if not alts:
            continue
        alt = alts[0]
        text = str(alt.get("transcript", "")).strip()
        words = [
            {"start": seconds(w.get("startOffset")) + shift, "end": seconds(w.get("endOffset")) + shift,
             "word": str(w.get("word", "")).strip()}
            for w in alt.get("words") or []
        ]
        if not text and not words:
            continue
        if words:
            start, end = words[0]["start"], words[-1]["end"]
        else:
            start = cursor
            end = max(start, seconds(r.get("resultEndOffset")) + shift)
        out.append({"start": start, "end": end, "text": text, "words": words})
        cursor = end
    return out


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


# ---------------------------------------------------------------- the transcriber


class GoogleSpeechTranscriber:
    def __init__(self, cfg: TranscribeConfig, transport: Transport, token: TokenProvider, actions: ActionLog | None = None) -> None:
        g = cfg.google
        if not g.project_id:
            raise PermanentError("[transcribe.google] project_id is not set (docs/GO_LIVE.md)")
        self.cfg, self.g = cfg, g
        self.actions = actions
        self.cloud = GCloud(transport, token)
        self.host = f"https://{g.location}-speech.googleapis.com/v2"
        self.parent = f"projects/{g.project_id}/locations/{g.location}"
        self._storage: Storage | None = None

    # ---- requests

    def _recognition_config(self) -> dict:
        config: dict = {
            "model": self.g.model,
            "languageCodes": [self.g.language],
            "autoDecodingConfig": {},
            "features": {"enableWordTimeOffsets": True},
        }
        phrases = phrases_from(self.cfg.initial_prompt, self.g.extra_phrases)
        if phrases:
            config["adaptation"] = {"phraseSets": [{"inlinePhraseSet": {"phrases": [{"value": p} for p in phrases]}}]}
        return config

    def _post(self, method: str, body: dict, what: str) -> dict:
        resp = self.cloud.call("POST", f"{self.host}/{self.parent}/recognizers/_:{method}", what,
                               json.dumps(body).encode("utf-8"), {"Content-Type": "application/json"})
        return resp.json()

    @property
    def storage(self) -> Storage:
        if self._storage is None:
            self._storage = Storage(self.cloud, self.g.bucket)
        return self._storage

    def ping(self) -> None:
        """One second of silence through `Recognize`: proves the API is on, billing works and the model
        and language are accepted. Costs a fraction of a cent."""
        import io

        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 16000)
        body = {"config": self._recognition_config(), "content": base64.b64encode(buffer.getvalue()).decode("ascii")}
        self._post("recognize", body, "Speech-to-Text check")

    # ---- the Transcriber port

    def transcribe(self, wav_path: Path, out_json: Path) -> Transcript:
        existing = load_valid(out_json)
        if existing is not None:
            return existing  # already done: no work, nothing sent
        duration = wav_seconds(wav_path)
        if duration <= self.g.sync_max_minutes * 60:
            segments = self._sync(Path(wav_path), duration)
        else:
            segments = self._batch(Path(wav_path), Path(out_json), duration)
        result = {"language": "he", "duration": duration, "segments": segments, "engine": "google", "model": self.g.model}
        atomic_write_text(Path(out_json), json.dumps(result, ensure_ascii=False))
        return Transcript("he", duration, tuple(segments))

    # ---- short audio: inline, no bucket

    def _sync(self, wav: Path, duration: float) -> list[dict]:
        silences = detect(wav, duration) if duration > SYNC_PIECE_S else []
        pieces = plan_pieces(duration, silences, SYNC_PIECE_S, window_s=10.0)
        config = self._recognition_config()
        segments: list[dict] = []
        with tempfile.TemporaryDirectory(prefix="shiur-stt-") as tmp:
            for i, (start, end) in enumerate(pieces):
                flac = cut_flac(wav, start, end, Path(tmp) / f"p{i}.flac")
                body = {"config": config, "content": base64.b64encode(flac.read_bytes()).decode("ascii")}
                answer = self._post("recognize", body, "Speech-to-Text recognize")
                segments += parse_results(answer.get("results") or [], shift=start)
        return segments

    # ---- long audio: bucket + one BatchRecognize per piece

    def _identity(self, wav: Path, out_json: Path) -> str:
        """A name for this audio that is safe in bucket paths and action keys (the lesson's folder, the
        file, and the audio's size, so different audio never meets a stale action)."""
        folder = re.sub(r"[^A-Za-z0-9._-]", "_", out_json.parent.name) or "x"
        digest = hashlib.sha1(f"{out_json.name}|{wav.stat().st_size}".encode("utf-8")).hexdigest()[:10]
        return f"{folder}-{digest}"

    def _batch(self, wav: Path, out_json: Path, duration: float) -> list[dict]:
        if self.actions is None:
            raise PermanentError("the cloud transcriber needs the action log for long audio")
        work = out_json.with_name(out_json.stem + ".stt")
        ident = self._identity(wav, out_json)
        state = self._state(work, wav, duration)
        pending = 0
        for p in state["pieces"]:
            result_file = work / f"p{p['i']}.json"
            if result_file.is_file():
                continue
            op_name = self._submit(wav, work, ident, p, state)
            segments = self._poll(op_name, self._uri(ident, p), p, work, state)
            if segments is None:
                pending += 1
                continue
            atomic_write_text(result_file, json.dumps(segments, ensure_ascii=False))
            self.storage.delete(self._object(ident, p))  # the bucket only ever holds what is in flight
        if pending:
            wait = self.g.poll_seconds * (20 if self.g.dynamic_batch else 1)
            raise StillProcessing(f"Google is still transcribing {pending} of {len(state['pieces'])} pieces", wait)
        merged: list[dict] = []
        for p in state["pieces"]:
            for s in json.loads((work / f"p{p['i']}.json").read_text(encoding="utf-8")):
                merged.append(s)
        shutil.rmtree(work, ignore_errors=True)
        return merged

    def _state(self, work: Path, wav: Path, duration: float) -> dict:
        path = work / "state.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        pieces = plan_pieces(duration, detect(wav, duration), self.g.piece_minutes * 60)
        state = {"duration": duration, "pieces": [{"i": i, "start": a, "end": b, "attempt": 1} for i, (a, b) in enumerate(pieces)]}
        work.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(state))
        return state

    @staticmethod
    def _object(ident: str, p: dict) -> str:
        return f"{ident}/p{p['i']}.a{p['attempt']}.flac"

    def _uri(self, ident: str, p: dict) -> str:
        return self.storage.uri(self._object(ident, p))

    def _submit(self, wav: Path, work: Path, ident: str, p: dict, state: dict) -> str:
        """The name of the operation for this piece, sending it only if it was never sent."""
        uri = self._uri(ident, p)

        def do() -> dict:
            flac = cut_flac(wav, p["start"], p["end"], work / f"p{p['i']}.flac")
            self.storage.upload(self._object(ident, p), flac)
            body: dict = {
                "config": self._recognition_config(),
                "files": [{"uri": uri}],
                "recognitionOutputConfig": {"inlineResponseConfig": {}},
            }
            if self.g.dynamic_batch:
                body["processingStrategy"] = "DYNAMIC_BATCHING"
            answer = self._post("batchRecognize", body, "Speech-to-Text batchRecognize")
            if not answer.get("name"):
                raise RetryableError("Google accepted the piece but gave no operation name")
            return {"operation": answer["name"]}

        key = f"stt:{ident}:p{p['i']}:a{p['attempt']}"
        done = self.actions.perform(key, "stt-submit", None, do, reconcile=lambda: self._find_operation(uri))
        (work / f"p{p['i']}.flac").unlink(missing_ok=True)  # uploaded: the local copy is not needed
        return done["operation"]

    def _find_operation(self, uri: str) -> dict | None:
        """After a crash between sending and noting the answer: is there an operation for this file?"""
        url = f"{self.host}/{self.parent}/operations?pageSize=100"
        for _ in range(5):
            data = self.cloud.call("GET", url, "listing Speech-to-Text operations").json()
            for op in data.get("operations") or []:
                if uri in _operation_uris(op):
                    return {"operation": op["name"]}
            token = data.get("nextPageToken")
            if not token:
                return None
            url = f"{self.host}/{self.parent}/operations?pageSize=100&pageToken={urllib.parse.quote(token)}"
        return None

    def _poll(self, op_name: str, uri: str, p: dict, work: Path, state: dict) -> list[dict] | None:
        """The piece's segments (on the piece's own timeline, moved to the audio's), or None if Google
        is still working. A retryable failure moves the piece to a new attempt and raises."""
        op = self.cloud.call("GET", f"{self.host}/{op_name}", f"Speech-to-Text operation {op_name}").json()
        if not op.get("done"):
            return None
        error = op.get("error")
        entry: dict = {}
        if not error:
            results = (op.get("response") or {}).get("results") or {}
            entry = results.get(uri) or next(iter(results.values()), {})
            error = entry.get("error")
        if error:
            code, message = int(error.get("code", 0) or 0), str(error.get("message", ""))
            if code in _RETRY_CODES:
                p["attempt"] += 1  # a new object name and action key: the failed one is not matched again
                atomic_write_text(work / "state.json", json.dumps(state))
                raise RetryableError(f"Google could not transcribe a piece (code {code}): {message}")
            raise PermanentError(f"Google refused a piece of the audio (code {code}): {message}")
        transcript = (entry.get("inlineResult") or {}).get("transcript") or entry.get("transcript") or {}
        return parse_results(transcript.get("results") or [], shift=float(p["start"]))


def _operation_uris(op: dict) -> set[str]:
    meta = op.get("metadata") or {}
    found = {f.get("uri", "") for f in (meta.get("batchRecognizeRequest") or {}).get("files") or []}
    for key, value in ((meta.get("batchRecognizeMetadata") or {}).get("transcriptionMetadata") or {}).items():
        found.add(key)
        found.add((value or {}).get("uri", ""))
    return found
