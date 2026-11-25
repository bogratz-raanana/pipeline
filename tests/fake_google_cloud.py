"""A simulated Google Cloud for the cloud transcriber: Speech-to-Text V2 (`recognize`, `batchRecognize`,
operations) and Cloud Storage (upload with ifGenerationMatch, delete, bucket info), behind the shared
`Transport`. Like `fake_youtube.py` it can lose an answer after the server handled the request.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from shiur.youtube.http import Response

WORDS = [("שלום", 0.5, 1.0), ("עולם", 1.2, 1.8)]


def answer(data: Any, status: int = 200) -> Response:
    return Response(status, {}, json.dumps(data).encode())


def failure(status: int, text: str, message: str = "") -> Response:
    return answer({"error": {"code": status, "status": text, "message": message or text}}, status)


def default_results() -> list[dict]:
    return [{
        "alternatives": [{
            "transcript": " ".join(w for w, _, _ in WORDS),
            "words": [{"startOffset": f"{a:.3f}s", "endOffset": f"{b:.3f}s", "word": w} for w, a, b in WORDS],
        }],
        "resultEndOffset": "1.800s",
    }]


class FakeGoogleCloud:
    def __init__(self, project: str = "proj", location: str = "eu", bucket: str = "bkt", ready_after: int = 1) -> None:
        self.project, self.location, self.bucket = project, location, bucket
        self.ready_after = ready_after  # an operation is done on its N+1st look
        self.objects: dict[str, bytes] = {}
        self.operations: dict[str, dict] = {}
        self.calls: list[tuple[str, str, dict, bytes | None]] = []
        self.injections: list[list] = []
        self.results: Callable[[str], list[dict]] = self._default_results
        self.glitch = False  # bad word times in the first piece, as chirp_3 produced live
        self.fail_with: dict[str, dict] = {}  # object name -> the operation's error, e.g. {"code": 14}
        self.bucket_info: dict = {"location": location.upper(), "lifecycle": {"rule": [{"action": {"type": "Delete"}}]}}

    def _default_results(self, uri: str) -> list[dict]:
        """Like chirp_3 seen live: a batch file comes back as ONE result holding every word (a word
        every 0.6 s, a full stop after every sixth), not as sentences. Inline calls give a short one."""
        if uri == "inline":
            return default_results()
        name = uri.split(f"gs://{self.bucket}/", 1)[-1]
        m = re.match(rb"flac ([\d.]+)-([\d.]+)", self.objects.get(name, b""))
        length = float(m.group(2)) - float(m.group(1)) if m else 10.0
        words = []
        for i in range(max(2, int(length // 0.6) - 2)):
            start = 0.5 + 0.6 * i
            words.append({"startOffset": f"{start:.3f}s", "endOffset": f"{start + 0.4:.3f}s",
                          "word": f"מילה{i}" + ("." if i % 6 == 5 else "")})
        if self.glitch and name.endswith("p0.a1.flac") and len(words) > 12:
            words[3]["endOffset"] = "0s"  # an end before its start
            for i in (7, 8, 9):  # a run of words far in the past
                words[i]["startOffset"], words[i]["endOffset"] = "2.000s", "2.300s"
        text = " ".join(w["word"] for w in words)
        return [{"alternatives": [{"transcript": text, "words": words}], "resultEndOffset": words[-1]["endOffset"]}]

    # ------------------------------------------------------------ test controls

    def inject(self, matches: Callable[[str, str, dict, bytes | None], bool], result: Any, *, after: bool = False) -> None:
        """Answer the next matching request with `result` (a Response, or an exception to raise).
        With after=True the server first handles the request, then the answer is lost."""
        self.injections.append([matches, result, after])

    def requests(self, method: str, fragment: str) -> list[tuple[str, str, dict, bytes | None]]:
        return [c for c in self.calls if c[0] == method and fragment in c[1]]

    # ------------------------------------------------------------ Transport

    def request(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float = 60.0) -> Response:
        lowered = {k.lower(): v for k, v in headers.items()}
        self.calls.append((method, url, lowered, body))
        for injection in list(self.injections):
            matches, result, after = injection
            if matches(method, url, lowered, body):
                self.injections.remove(injection)
                if after:
                    self._handle(method, url, body)
                if isinstance(result, Exception):
                    raise result
                return result
        return self._handle(method, url, body)

    # ------------------------------------------------------------ the services

    def _handle(self, method: str, url: str, body: bytes | None) -> Response:
        parts = urlparse(url)
        path, query = unquote(parts.path), parse_qs(parts.query)
        if parts.netloc == "storage.googleapis.com":
            return self._storage(method, path, query, body)
        if parts.netloc == f"{self.location}-speech.googleapis.com":
            return self._speech(method, path, query, body)
        return failure(404, "NOT_FOUND", f"unknown host {parts.netloc}")

    def _storage(self, method: str, path: str, query: dict, body: bytes | None) -> Response:
        if method == "POST" and path == f"/upload/storage/v1/b/{self.bucket}/o":
            name = query["name"][0]
            if query.get("ifGenerationMatch") == ["0"] and name in self.objects:
                return failure(412, "FAILED_PRECONDITION", "object exists")
            self.objects[name] = body or b""
            return answer({"name": name, "bucket": self.bucket})
        m = re.fullmatch(rf"/storage/v1/b/{self.bucket}/o/(.+)", path)
        if method == "DELETE" and m:
            if m.group(1) not in self.objects:
                return failure(404, "NOT_FOUND")
            del self.objects[m.group(1)]
            return Response(204, {}, b"")
        if method == "GET" and path == f"/storage/v1/b/{self.bucket}":
            return answer(self.bucket_info)
        return failure(404, "NOT_FOUND", path)

    def _speech(self, method: str, path: str, query: dict, body: bytes | None) -> Response:
        base = f"/v2/projects/{self.project}/locations/{self.location}"
        if method == "POST" and path == f"{base}/recognizers/_:recognize":
            request = json.loads(body or b"{}")
            if not request.get("content") or request["config"]["model"] != "chirp_3":
                return failure(400, "INVALID_ARGUMENT", "bad recognize request")
            if self._timestamps_with_phrases(request):
                return failure(404, "NOT_FOUND", "Requested entity was not found.")
            return answer({"results": self.results("inline")})
        if method == "POST" and path == f"{base}/recognizers/_:batchRecognize":
            request = json.loads(body or b"{}")
            files = request.get("files") or []
            if len(files) != 1 or request.get("recognitionOutputConfig") != {"inlineResponseConfig": {}}:
                return failure(400, "INVALID_ARGUMENT", "one file with an inline response")
            if self._timestamps_with_phrases(request):
                return failure(404, "NOT_FOUND", "Requested entity was not found.")
            name = f"projects/{self.project}/locations/{self.location}/operations/op{len(self.operations) + 1}"
            self.operations[name] = {"uri": files[0]["uri"], "polls": 0, "request": request}
            return answer({"name": name, "metadata": {"@type": "type.googleapis.com/google.cloud.speech.v2.OperationMetadata"}})
        if method == "GET" and path == f"{base}/operations":
            return answer({"operations": [self._operation(n, op, finished=False) for n, op in self.operations.items()]})
        m = re.fullmatch(rf"{base}/operations/(op\d+)", path)
        if method == "GET" and m:
            name = f"projects/{self.project}/locations/{self.location}/operations/{m.group(1)}"
            op = self.operations.get(name)
            if op is None:
                return failure(404, "NOT_FOUND")
            op["polls"] += 1
            return answer(self._operation(name, op, finished=op["polls"] > self.ready_after))
        return failure(404, "NOT_FOUND", path)

    @staticmethod
    def _timestamps_with_phrases(request: dict) -> bool:
        """The real chirp_3 (checked 2026-11-25) answers 404 to word timestamps together with phrases."""
        config = request.get("config") or {}
        return bool((config.get("features") or {}).get("enableWordTimeOffsets") and config.get("adaptation"))

    def _operation(self, name: str, op: dict, finished: bool) -> dict:
        uri = op["uri"]
        out: dict = {
            "name": name, "done": finished,
            "metadata": {"batchRecognizeRequest": {"files": [{"uri": uri}]},
                         "batchRecognizeMetadata": {"transcriptionMetadata": {uri: {"uri": uri}}}},
        }
        if not finished:
            return out
        obj = uri.split(f"gs://{self.bucket}/", 1)[-1]
        failing = next((e for suffix, e in self.fail_with.items() if obj.endswith(suffix)), None)
        if failing is not None:
            out["error"] = failing
        elif obj not in self.objects:
            out["error"] = {"code": 5, "message": "the file is not in the bucket"}
        else:
            out["response"] = {"results": {uri: {"inlineResult": {"transcript": {"results": self.results(uri)}}}}}
        return out
