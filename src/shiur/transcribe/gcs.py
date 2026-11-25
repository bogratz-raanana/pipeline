"""The little of Cloud Storage the cloud transcriber needs: put a file, delete it, look at the bucket."""

from __future__ import annotations

import urllib.parse
from pathlib import Path

from ..errors import PermanentError
from .gcloud import GCloud, raise_for_status

_API = "https://storage.googleapis.com/storage/v1"
_UPLOAD = "https://storage.googleapis.com/upload/storage/v1"


class Storage:
    def __init__(self, cloud: GCloud, bucket: str) -> None:
        if not bucket:
            raise PermanentError("[transcribe.google] bucket is not set (docs/GO_LIVE.md)")
        self.cloud, self.bucket = cloud, bucket

    def uri(self, name: str) -> str:
        return f"gs://{self.bucket}/{name}"

    def upload(self, name: str, path: Path, content_type: str = "audio/flac") -> None:
        """Put `path` at `name`. Only when the object does not exist yet (`ifGenerationMatch=0`): a repeat
        after a crash finds it there (412), which is as good as an upload."""
        query = urllib.parse.urlencode({"uploadType": "media", "name": name, "ifGenerationMatch": "0"})
        resp = self.cloud.request(
            "POST", f"{_UPLOAD}/b/{self.bucket}/o?{query}", Path(path).read_bytes(),
            {"Content-Type": content_type}, timeout=600.0,
        )
        if resp.status != 412:
            raise_for_status(resp, f"upload of {name} to the bucket")

    def delete(self, name: str) -> None:
        """Remove an object; one that is already gone (404) counts as removed."""
        resp = self.cloud.request("DELETE", f"{_API}/b/{self.bucket}/o/{urllib.parse.quote(name, safe='')}")
        if resp.status != 404:
            raise_for_status(resp, f"removal of {name} from the bucket")

    def info(self) -> dict:
        """The bucket's metadata (`location`, `lifecycle`, ...). Raises if it cannot be read."""
        return self.cloud.call("GET", f"{_API}/b/{self.bucket}", f"bucket {self.bucket}").json()
