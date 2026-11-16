"""Snapshots used to prove that a crashed-and-resumed run ends exactly like an undisturbed one."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path


def _without_random_ids(data: str) -> str:
    """Video ids are random per run, so lists of them are compared by length only."""
    d = json.loads(data)
    if "previous_video_ids" in d:
        d["previous_video_ids"] = len(d["previous_video_ids"])
    return json.dumps(d, sort_keys=True)


def _without_video_id(key: str) -> str:
    """Publish actions are keyed per video (details:CODE:VIDEO:hash); video ids are random per run."""
    return re.sub(r"^(details|playlist|thumbnail):([^:]+):[0-9a-f]{12}:", r"\1:\2:<video>:", key)


def snapshot(data_dir: Path) -> dict:
    con = sqlite3.connect(data_dir / "state.db")
    con.row_factory = sqlite3.Row
    try:
        lessons = [
            (
                r["code"],
                r["state"],
                r["status"],
                bool(r["youtube_video_id"]),
                r["attempts"],
                r["chosen_title"],
                r["playlist_id"],
                r["archive_state"],
                _without_random_ids(r["data"]),
            )
            for r in con.execute("SELECT * FROM lessons ORDER BY code")
        ]
        artifacts = [
            (r["code"], r["kind"], r["revision"], r["sha256"])
            for r in con.execute(
                "SELECT l.code, a.kind, a.revision, a.sha256 FROM artifacts a "
                "JOIN lessons l ON l.id = a.lesson_id ORDER BY l.code, a.kind, a.revision"
            )
        ]
        actions = [
            (_without_video_id(r["key"]), r["status"])
            for r in con.execute("SELECT key, status FROM actions ORDER BY key")
        ]
        actions.sort()
        recordings = con.execute("SELECT COUNT(*) FROM recordings").fetchone()[0]
    finally:
        con.close()
    return {"lessons": lessons, "artifacts": artifacts, "actions": actions, "recordings": recordings}


def effects(data_dir: Path) -> dict:
    """What the outside world saw: videos (with privacy history), emails, and every send attempt."""
    videos = sorted(
        (rec["code"], tuple(rec["history"]))
        for rec in (
            json.loads(p.read_text(encoding="utf-8"))
            for p in (data_dir / "fake" / "videos").glob("*.json")
        )
    )
    details = sorted(
        (rec["code"], rec.get("title"), tuple(rec.get("playlists", ())), Path(rec["thumbnail"]).name if rec.get("thumbnail") else None, rec.get("description"))
        for rec in (
            json.loads(p.read_text(encoding="utf-8"))
            for p in (data_dir / "fake" / "videos").glob("*.json")
        )
    )
    outbox = data_dir / "fake" / "outbox"
    mails = sorted(p.name for p in outbox.glob("*.eml"))
    attempts_file = outbox / "attempts.log"
    attempts = sorted(attempts_file.read_text(encoding="utf-8").split()) if attempts_file.exists() else []
    return {"videos": videos, "mails": mails, "mail_attempts": attempts, "details": details}


def video_ids_match_lessons(data_dir: Path) -> list[str]:
    """Every lesson's stored video id must point at the remote video that belongs to THAT lesson.
    Returns a list of problems (empty means consistent)."""
    problems = []
    con = sqlite3.connect(data_dir / "state.db")
    con.row_factory = sqlite3.Row
    try:
        for r in con.execute("SELECT code, youtube_video_id FROM lessons WHERE youtube_video_id IS NOT NULL"):
            remote = data_dir / "fake" / "videos" / f"{r['youtube_video_id']}.json"
            if not remote.exists():
                problems.append(f"{r['code']}: video {r['youtube_video_id']} does not exist")
            elif re.sub(r"-r\d+$", "", json.loads(remote.read_text(encoding="utf-8"))["code"]) != r["code"]:  # "-rN": a re-cut
                problems.append(f"{r['code']}: video id points at another lesson's video")
    finally:
        con.close()
    return problems
