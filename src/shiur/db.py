"""The state store: SQLite in WAL mode. Every change that matters is one transaction.

Crash-safety rules enforced here:
  * `commit_step` records a step's artifacts and the lesson's new state in ONE transaction,
    and only if the lesson is still in the state the step started from (compare-and-set).
  * New recordings are identified by (device, path, size, mtime), so re-discovering the same
    file never creates a second lesson.
  * Public lesson codes are allocated inside the transaction that creates the lesson.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from .capture import CaptureProfile
from .errors import StateConflict
from .fsutil import fsync_file, sha256_file
from .models import Lesson, State, StepResult
from .statemachine import validate_transition

SCHEMA_VERSION = "1"

# Columns a step may set on the lesson row (names are interpolated into SQL, so keep this list closed).
UPDATABLE_COLUMNS = frozenset({"youtube_video_id", "chosen_title", "playlist_id", "archive_state"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS lessons (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    code             TEXT NOT NULL UNIQUE,
    state            TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'active',      -- active | needs_attention
    archive_state    TEXT NOT NULL DEFAULT 'NONE',
    youtube_video_id TEXT,
    chosen_title     TEXT,
    playlist_id      TEXT,
    attempts         INTEGER NOT NULL DEFAULT 0,
    next_retry_at    REAL,
    last_error       TEXT,
    data             TEXT NOT NULL DEFAULT '{}',
    created_at       REAL NOT NULL,
    updated_at       REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS recordings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id   INTEGER NOT NULL REFERENCES lessons(id),
    device_udid TEXT NOT NULL,
    phone_path  TEXT NOT NULL,
    size        INTEGER NOT NULL,
    mtime       INTEGER NOT NULL,
    sha256      TEXT,
    angle       TEXT NOT NULL DEFAULT 'A',
    local_path  TEXT,
    profile     TEXT,                                      -- CaptureProfile as JSON
    UNIQUE (device_udid, phone_path, size, mtime)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id  INTEGER NOT NULL REFERENCES lessons(id),
    kind       TEXT NOT NULL,
    revision   INTEGER NOT NULL DEFAULT 1,
    path       TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (lesson_id, kind, revision)
);
CREATE TABLE IF NOT EXISTS proposals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id  INTEGER NOT NULL REFERENCES lessons(id),
    item       TEXT NOT NULL,
    version    INTEGER NOT NULL,
    payload    TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    UNIQUE (lesson_id, item, version)
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id  INTEGER REFERENCES lessons(id),
    direction  TEXT NOT NULL,
    message_id TEXT NOT NULL,
    thread_id  TEXT,
    subject    TEXT,
    processed  INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    UNIQUE (direction, message_id)
);
CREATE TABLE IF NOT EXISTS actions (
    key         TEXT PRIMARY KEY,
    lesson_id   INTEGER REFERENCES lessons(id),
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL,                             -- started | done
    result      TEXT,
    started_at  REAL NOT NULL,
    finished_at REAL
);
CREATE TABLE IF NOT EXISTS quota (
    day   TEXT PRIMARY KEY,                                -- Pacific-time date
    units INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        REAL NOT NULL,
    lesson_id INTEGER,
    kind      TEXT NOT NULL,
    detail    TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS title_history (                -- what the owner chose: the system learns from it
    key         TEXT PRIMARY KEY,                          -- the lesson code, or "import:..." for a past video
    title       TEXT NOT NULL,
    playlist_id TEXT NOT NULL,
    source      TEXT NOT NULL,                             -- approved | imported
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lessons_state ON lessons(state, status);
CREATE INDEX IF NOT EXISTS idx_events_lesson ON events(lesson_id);
"""


class Database:
    def __init__(
        self,
        path: Path,
        clock: Callable[[], float] = time.time,
        code_prefix: str = "BM",
    ) -> None:
        self.path = Path(path)
        self.clock = clock
        self.code_prefix = code_prefix
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")  # survive power loss, not just process death
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._depth = 0  # 0 = no transaction open; 1 = outer transaction; >1 = savepoints
        self.conn.executescript(_SCHEMA)
        self._add_missing_columns()
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)", (SCHEMA_VERSION,)
        )

    def _add_missing_columns(self) -> None:
        """Additive upgrades for databases created by an earlier version."""
        columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(recordings)")}
        if "profile" not in columns:
            self.conn.execute("ALTER TABLE recordings ADD COLUMN profile TEXT")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ transactions

    @contextmanager
    def tx(self) -> Iterator[None]:
        """One atomic transaction.

        Nested use becomes a savepoint: if the inner block raises, only its own writes are
        undone, even when the caller catches the exception and carries on.
        """
        if self._depth:
            name = f"sp{self._depth}"
            self.conn.execute(f"SAVEPOINT {name}")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                self.conn.execute(f"ROLLBACK TO {name}")
                self.conn.execute(f"RELEASE {name}")
                raise
            else:
                self._depth -= 1
                self.conn.execute(f"RELEASE {name}")
            return

        self.conn.execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            try:
                self.conn.execute("ROLLBACK")
            except sqlite3.Error:
                # We can no longer say what state the connection is in. Refuse further use
                # rather than risk a later COMMIT writing half of a failed transaction.
                self.conn.close()
            raise
        finally:
            self._depth = 0

    # ------------------------------------------------------------------ reading

    def _row(self, ref: int | str) -> sqlite3.Row:
        column = "id" if isinstance(ref, int) else "code"
        row = self.conn.execute(f"SELECT * FROM lessons WHERE {column}=?", (ref,)).fetchone()
        if row is None:
            raise LookupError(f"no lesson {ref!r}")
        return row

    def get_lesson(self, ref: int | str) -> Lesson:
        return Lesson.from_row(self._row(ref))

    def list_lessons(
        self, states: Iterable[State] | None = None, status: str | None = None
    ) -> list[Lesson]:
        sql, params = "SELECT * FROM lessons WHERE 1=1", []
        if states is not None:
            values = [s.value for s in states]
            sql += f" AND state IN ({','.join('?' * len(values))})" if values else " AND 0"
            params += values
        if status is not None:
            sql += " AND status=?"
            params.append(status)
        sql += " ORDER BY id"
        return [Lesson.from_row(r) for r in self.conn.execute(sql, params)]

    def runnable(self, now: float, states: Iterable[State]) -> list[Lesson]:
        """Active lessons in a state with work to do and not waiting out a retry delay."""
        values = [s.value for s in states]
        if not values:
            return []
        sql = (
            "SELECT * FROM lessons WHERE status='active' "
            f"AND state IN ({','.join('?' * len(values))}) "
            "AND (next_retry_at IS NULL OR next_retry_at <= ?) ORDER BY id"
        )
        return [Lesson.from_row(r) for r in self.conn.execute(sql, [*values, now])]

    def next_retry_time(self, now: float) -> float | None:
        row = self.conn.execute(
            "SELECT MIN(next_retry_at) AS t FROM lessons "
            "WHERE status='active' AND next_retry_at > ?",
            (now,),
        ).fetchone()
        return row["t"]

    def counts_by_state(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT state, COUNT(*) AS n FROM lessons GROUP BY state")
        return {r["state"]: r["n"] for r in rows}

    def recordings_for(self, lesson_id: int) -> list[sqlite3.Row]:
        return list(
            self.conn.execute("SELECT * FROM recordings WHERE lesson_id=? ORDER BY id", (lesson_id,))
        )

    def latest_artifact(self, lesson_id: int, kind: str) -> sqlite3.Row | None:
        """The artifact of this kind with the highest revision (the newest version), or None."""
        return self.conn.execute(
            "SELECT * FROM artifacts WHERE lesson_id=? AND kind=? ORDER BY revision DESC LIMIT 1",
            (lesson_id, kind),
        ).fetchone()

    def set_recording_profile(self, recording_id: int, profile: CaptureProfile) -> None:
        self.conn.execute(
            "UPDATE recordings SET profile=? WHERE id=?", (profile.to_json(), recording_id)
        )

    def profiles_for(self, lesson_id: int) -> list[CaptureProfile]:
        """How each recording of the lesson (one per camera angle) was shot; unprobed ones are skipped."""
        rows = self.conn.execute(
            "SELECT profile FROM recordings WHERE lesson_id=? AND profile IS NOT NULL ORDER BY id",
            (lesson_id,),
        )
        return [CaptureProfile.from_json(r["profile"]) for r in rows]

    def events(self, lesson_id: int | None = None, limit: int = 50) -> list[sqlite3.Row]:
        if lesson_id is None:
            sql, params = "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        else:
            sql = "SELECT * FROM events WHERE lesson_id=? ORDER BY id DESC LIMIT ?"
            params = (lesson_id, limit)
        return list(self.conn.execute(sql, params))

    # ------------------------------------------------------------------ discovery

    def _next_code(self) -> str:
        year = time.localtime(self.clock()).tm_year
        key = f"seq:{year}"
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        n = int(row["value"]) + 1 if row else 1
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(n)))
        return f"{self.code_prefix}-{year}-{n:04d}"

    def register_recording(
        self, device_udid: str, phone_path: str, size: int, mtime: int
    ) -> tuple[Lesson, bool]:
        """Idempotent: the same (device, path, size, mtime) always maps to the same lesson."""
        with self.tx():
            row = self.conn.execute(
                "SELECT lesson_id FROM recordings "
                "WHERE device_udid=? AND phone_path=? AND size=? AND mtime=?",
                (device_udid, phone_path, size, mtime),
            ).fetchone()
            if row:
                return self.get_lesson(row["lesson_id"]), False
            now = self.clock()
            code = self._next_code()
            cur = self.conn.execute(
                "INSERT INTO lessons(code, state, created_at, updated_at) VALUES(?, ?, ?, ?)",
                (code, State.DISCOVERED.value, now, now),
            )
            lesson_id = cur.lastrowid
            self.conn.execute(
                "INSERT INTO recordings(lesson_id, device_udid, phone_path, size, mtime) "
                "VALUES(?, ?, ?, ?, ?)",
                (lesson_id, device_udid, phone_path, size, mtime),
            )
            self._event(lesson_id, "discovered", {"path": phone_path, "size": size})
            return self.get_lesson(lesson_id), True

    # ------------------------------------------------------------------ step results

    def commit_step(self, lesson_id: int, expected: State, result: StepResult) -> None:
        """Record a finished step atomically. Raises StateConflict if the lesson moved meanwhile."""
        validate_transition(expected, result.new_state)
        bad = set(result.updates) - UPDATABLE_COLUMNS
        if bad:
            raise ValueError(f"not updatable: {sorted(bad)}")
        # Hash and flush before the transaction: a multi-GB file must not hold the write lock,
        # and the files must be on disk before the database says they exist.
        for a in result.artifacts:
            fsync_file(a.path)
        hashed = [(a, a.sha256 or sha256_file(a.path)) for a in result.artifacts]
        with self.tx():
            row = self.conn.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            if row["state"] != expected.value or row["status"] != "active":
                raise StateConflict(
                    f"{row['code']}: expected {expected.value}/active, "
                    f"found {row['state']}/{row['status']}"
                )
            now = self.clock()
            for spec, sha in hashed:
                self.conn.execute(
                    "INSERT INTO artifacts(lesson_id, kind, revision, path, sha256, created_at) "
                    "VALUES(?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(lesson_id, kind, revision) DO UPDATE SET "
                    "path=excluded.path, sha256=excluded.sha256, created_at=excluded.created_at",
                    (lesson_id, spec.kind, spec.revision, str(spec.path), sha, now),
                )
            sets = [
                "state=?",
                "attempts=0",
                "next_retry_at=NULL",
                "last_error=NULL",
                "updated_at=?",
            ]
            params: list[Any] = [result.new_state.value, now]
            for column, value in result.updates.items():
                sets.append(f"{column}=?")
                params.append(value)
            if result.data_updates:
                data = json.loads(row["data"])
                data.update(result.data_updates)
                sets.append("data=?")
                params.append(json.dumps(data, sort_keys=True))
            params.append(lesson_id)
            self.conn.execute(f"UPDATE lessons SET {', '.join(sets)} WHERE id=?", params)
            self._event(
                lesson_id,
                "transition",
                {
                    "from": expected.value,
                    "to": result.new_state.value,
                    "artifacts": [spec.kind for spec, _ in hashed],
                },
            )

    def record_wait(self, lesson_id: int, expected: State, message: str, delay_s: float, *, event: bool = True) -> str:
        """Note that the lesson is waiting for something (an unplugged phone, the network) and look
        again after `delay_s`. Unlike a failure this does not count as an attempt. `event=False`
        for a repeat of the same wait, so a long outage does not fill the history."""
        with self.tx():
            row = self.conn.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            if row["state"] != expected.value or row["status"] != "active":
                return "conflict"
            now = self.clock()
            self.conn.execute(
                "UPDATE lessons SET next_retry_at=?, last_error=?, updated_at=? WHERE id=?",
                (now + delay_s, message, now, lesson_id),
            )
            if event:
                self._event(lesson_id, "waiting", {"state": expected.value, "reason": message})
            return "waiting"

    def record_failure(
        self,
        lesson_id: int,
        expected: State,
        message: str,
        *,
        retryable: bool,
        max_attempts: int,
        delay_for: Callable[[int], float],
    ) -> str:
        """Count a failed attempt. Returns "retry", "halted" or "conflict"."""
        with self.tx():
            row = self.conn.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
            if row["state"] != expected.value or row["status"] != "active":
                return "conflict"
            now = self.clock()
            attempts = row["attempts"] + 1
            if not retryable or attempts >= max_attempts:
                self.conn.execute(
                    "UPDATE lessons SET status='needs_attention', attempts=?, next_retry_at=NULL, "
                    "last_error=?, updated_at=? WHERE id=?",
                    (attempts, message, now, lesson_id),
                )
                self._event(lesson_id, "halted", {"state": expected.value, "error": message})
                return "halted"
            retry_at = now + delay_for(attempts)
            self.conn.execute(
                "UPDATE lessons SET attempts=?, next_retry_at=?, last_error=?, updated_at=? "
                "WHERE id=?",
                (attempts, retry_at, message, now, lesson_id),
            )
            self._event(
                lesson_id,
                "failed",
                {"state": expected.value, "attempt": attempts, "error": message},
            )
            return "retry"

    # ------------------------------------------------------------------ external transitions

    def set_state(
        self,
        ref: int | str,
        new_state: State,
        *,
        expected: State | None = None,
        reason: str = "",
    ) -> Lesson:
        """Change state from outside the orchestrator (reply handler, requeue, dev tools)."""
        with self.tx():
            row = self._row(ref)
            current = State(row["state"])
            if expected is not None and current != expected:
                raise StateConflict(f"{row['code']}: expected {expected.value}, found {current.value}")
            validate_transition(current, new_state)
            now = self.clock()
            self.conn.execute(
                "UPDATE lessons SET state=?, status='active', attempts=0, next_retry_at=NULL, "
                "last_error=NULL, updated_at=? WHERE id=?",
                (new_state.value, now, row["id"]),
            )
            self._event(
                row["id"],
                "transition",
                {"from": current.value, "to": new_state.value, "reason": reason},
            )
            return self.get_lesson(row["id"])

    def requeue(self, ref: int | str) -> Lesson:
        """Override a rejection: the lesson continues through the pipeline."""
        return self.set_state(ref, State.ACCEPTED, expected=State.REJECTED, reason="requeue")

    def retry(self, ref: int | str) -> Lesson:
        """Give a halted lesson a fresh set of attempts."""
        with self.tx():
            row = self._row(ref)
            if row["status"] != "needs_attention":
                raise StateConflict(f"{row['code']} is not waiting for attention")
            self.conn.execute(
                "UPDATE lessons SET status='active', attempts=0, next_retry_at=NULL, updated_at=? "
                "WHERE id=?",
                (self.clock(), row["id"]),
            )
            self._event(row["id"], "retry", {"state": row["state"]})
            return self.get_lesson(row["id"])

    # ------------------------------------------------------------------ small counters and values

    def quota_reserve(self, key: str, units: int, limit: int) -> bool:
        """Count `units` against `key` unless that would pass `limit`. False means refused."""
        with self.tx():
            row = self.conn.execute("SELECT units FROM quota WHERE day=?", (key,)).fetchone()
            if (row["units"] if row else 0) + units > limit:
                return False
            self.conn.execute(
                "INSERT INTO quota(day, units) VALUES(?, ?) "
                "ON CONFLICT(day) DO UPDATE SET units = units + excluded.units",
                (key, units),
            )
            return True

    def quota_used(self, key: str) -> int:
        row = self.conn.execute("SELECT units FROM quota WHERE day=?", (key,)).fetchone()
        return row["units"] if row else 0

    def meta_get(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def meta_set(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value))

    def meta_delete(self, key: str) -> None:
        self.conn.execute("DELETE FROM meta WHERE key=?", (key,))

    # ------------------------------------------------------------------ replies

    def reply_result(self, message_id: str) -> dict[str, Any] | None:
        """The stored outcome of an applied or questioned reply (None for an ignored or unknown one)."""
        for row in self.conn.execute(
            "SELECT detail FROM events WHERE kind IN ('reply_applied', 'reply_needs_clarification') ORDER BY id DESC"
        ):
            detail = json.loads(row["detail"])
            if detail.get("message_id") == message_id:
                return detail.get("result")
        return None

    def message_seen(self, message_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM messages WHERE direction='in' AND message_id=?", (message_id,)
        ).fetchone()
        return row is not None

    def record_reply(
        self,
        lesson_id: int | None,
        expected: State | None,
        *,
        message_id: str,
        thread_id: str | None,
        subject: str,
        new_state: State | None,
        updates: dict[str, Any],
        data_updates: dict[str, Any],
        event_kind: str,
        detail: dict[str, Any],
    ) -> bool:
        """Mark an incoming email as processed AND apply its effects, in one transaction.

        Returns False (changing nothing) if this Message-ID was processed before, so a reply is
        never applied twice, even if the process dies right after applying it. If the lesson is
        no longer in the state the decision was made in, StateConflict is raised and the message
        is NOT marked processed, so it can be looked at again.
        """
        bad = set(updates) - {"chosen_title", "playlist_id"}
        if bad:
            raise ValueError(f"not updatable from a reply: {sorted(bad)}")
        if new_state is not None and expected is not None:
            validate_transition(expected, new_state)
        with self.tx():
            now = self.clock()
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO messages(lesson_id, direction, message_id, thread_id, subject, "
                "processed, created_at) VALUES(?, 'in', ?, ?, ?, 1, ?)",
                (lesson_id, message_id, thread_id, subject, now),
            )
            if cur.rowcount == 0:
                return False
            if lesson_id is not None and (new_state or updates or data_updates):
                row = self.conn.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
                if expected is not None and (row["state"] != expected.value or row["status"] != "active"):
                    raise StateConflict(f"{row['code']}: expected {expected.value}, found {row['state']}")
                sets, params = ["updated_at=?"], [now]
                if new_state is not None:
                    sets += ["state=?", "attempts=0", "next_retry_at=NULL", "last_error=NULL"]
                    params.append(new_state.value)
                for column, value in updates.items():
                    sets.append(f"{column}=?")
                    params.append(value)
                if data_updates:
                    data = json.loads(row["data"])
                    data.update(data_updates)
                    sets.append("data=?")
                    params.append(json.dumps(data, sort_keys=True))
                params.append(lesson_id)
                self.conn.execute(f"UPDATE lessons SET {', '.join(sets)} WHERE id=?", params)
            self._event(lesson_id, event_kind, detail)
            return True

    # ------------------------------------------------------------------ what the owner chose (learning)

    def record_title_choice(self, key: str, title: str, playlist_id: str, source: str = "approved") -> None:
        """Remember that this title went with this playlist. One row per key: a later choice for the
        same lesson replaces the earlier one."""
        self.conn.execute(
            "INSERT INTO title_history(key, title, playlist_id, source, created_at) VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET title=excluded.title, playlist_id=excluded.playlist_id, "
            "source=excluded.source, created_at=excluded.created_at",
            (key, title, playlist_id, source, self.clock()),
        )

    def title_history(self) -> list[tuple[str, str]]:
        """(title, playlist id) of everything learned so far."""
        return [(r["title"], r["playlist_id"]) for r in self.conn.execute(
            "SELECT title, playlist_id FROM title_history ORDER BY created_at")]

    def title_history_counts(self) -> dict[str, int]:
        return {r["playlist_id"]: r["n"] for r in self.conn.execute(
            "SELECT playlist_id, COUNT(*) AS n FROM title_history GROUP BY playlist_id")}

    def set_lesson_data(self, ref: str | int, data_updates: dict[str, Any], expected: State | None = None) -> None:
        """Merge values into a lesson's data, without changing its state. Raises StateConflict if
        `expected` is given and the lesson is not in that state (and active)."""
        with self.tx():
            lesson = self.get_lesson(ref)
            row = self.conn.execute("SELECT data, state, status FROM lessons WHERE id=?", (lesson.id,)).fetchone()
            if expected is not None and (row["state"] != expected.value or row["status"] != "active"):
                raise StateConflict(f"{lesson.code}: expected {expected.value}, found {row['state']}/{row['status']}")
            data = json.loads(row["data"])
            data.update(data_updates)
            self.conn.execute(
                "UPDATE lessons SET data=?, updated_at=? WHERE id=?",
                (json.dumps(data, sort_keys=True), self.clock(), lesson.id),
            )
            self._event(lesson.id, "data_set", {k: data_updates[k] for k in data_updates})

    # ------------------------------------------------------------------ action log

    def get_action(self, key: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM actions WHERE key=?", (key,)).fetchone()

    def insert_action(self, key: str, kind: str, lesson_id: int | None) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO actions(key, lesson_id, kind, status, started_at) "
            "VALUES(?, ?, ?, 'started', ?)",
            (key, lesson_id, kind, self.clock()),
        )

    def discard_action(self, key: str) -> bool:
        """Forget an unfinished action so it may run again. Only for use after a person has
        checked that the effect did NOT happen. Finished actions are never discarded."""
        cur = self.conn.execute("DELETE FROM actions WHERE key=? AND status='started'", (key,))
        return cur.rowcount > 0

    def finish_action(self, key: str, result: Any) -> None:
        self.conn.execute(
            "UPDATE actions SET status='done', result=?, finished_at=? WHERE key=?",
            (json.dumps(result), self.clock(), key),
        )

    # ------------------------------------------------------------------ events

    def _event(self, lesson_id: int | None, kind: str, detail: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO events(ts, lesson_id, kind, detail) VALUES(?, ?, ?, ?)",
            (self.clock(), lesson_id, kind, json.dumps(detail, sort_keys=True)),
        )

    def event(self, lesson_id: int | None, kind: str, **detail: Any) -> None:
        self._event(lesson_id, kind, detail)
