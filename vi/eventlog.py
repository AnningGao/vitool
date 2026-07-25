"""The append-only event log, and rebuilding every table from it.

Annotation results are irreplaceable human labour; everything else in this
system is disposable.  That asymmetry is the reason for this module.

**The JSONL file is the record.**  ``vi.sqlite`` is a convenience for querying
it.  Every event is appended to ``events.jsonl`` and flushed *before* it reaches
SQLite, so the failure modes are ordered the way we want them:

* die between the two writes → the line is in the log, replay re-applies it;
* die before the log write → the event simply never happened;
* corrupt the database → ``vi rebuild`` reconstructs it from the log.

Reversing that order would allow the opposite: SQLite holding a judgement that
the log cannot reproduce, which is the one state from which real work is lost.

Events are never edited. A correction is a new ``submit``; an undo is a
``revert`` naming the event it supersedes. The original line stays forever, so
"this object was answered, then unanswered, at these times" remains answerable.

**More than one process may append.**  ``vi adduser`` is expected to run against
a live server, so every append takes an exclusive ``flock`` for its duration and,
under that lock, notices if the file grew since this process last wrote and
re-reads the tail to pick the next id up from there.  Interleaved lines and
colliding ids are the one corruption this format cannot survive, so the lock is
held around the id choice and the write together, never around one alone.
"""

from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

__all__ = [
    "DURABLE_KINDS",
    "EVENT_KINDS",
    "Event",
    "EventLog",
    "LogError",
    "record_skip",
    "replay",
    "utc_now",
]

# `user_add` and `user_passwd` predate or change an account, so they carry it.
# The other three are the record of what inspectors decided.
#
# There is deliberately no `cursor` kind. Phase 2 logged cursor moves so a
# restart could resume exactly; under the batch-lease model a restart releases
# leases, so a position inside a batch that no longer exists is meaningless.
# The cursor survives a browser reload via the `cursor` table, which is
# ephemeral state like the lease itself.
EVENT_KINDS = ("user_add", "user_passwd", "submit", "skip", "revert")

# Every kind is a fact worth an fsync now that position is not logged.
DURABLE_KINDS = EVENT_KINDS


class LogError(RuntimeError):
    """Raised when the event log cannot be read or is internally inconsistent."""


@dataclass(frozen=True)
class Event:
    """One line of the log.

    Attributes:
        id: Monotonic, assigned on append, 1-based.
        user: The user's *name*, not their row id — names survive a rebuild that
            renumbers rows, ids do not.
        object_id: The object judged, or None for ``user_add`` and ``cursor``.
        ts: UTC ISO-8601 timestamp with milliseconds.
        kind: One of :data:`EVENT_KINDS`.
        payload: Kind-specific body.
    """

    id: int
    user: str
    object_id: str | None
    ts: str
    kind: str
    payload: dict[str, Any]

    def to_json(self) -> str:
        """Render as one JSONL line, with stable key order for diffable logs."""
        record: dict[str, Any] = {
            "id": self.id,
            "ts": self.ts,
            "user": self.user,
            "kind": self.kind,
        }
        if self.object_id is not None:
            record["object"] = self.object_id
        record["payload"] = self.payload
        return json.dumps(record, separators=(",", ":"), sort_keys=False)

    @classmethod
    def from_json(cls, line: str) -> Event:
        """Parse one JSONL line.

        Raises:
            LogError: If the line is not an event record.
        """
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise LogError(f"malformed JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise LogError("event line is not an object")
        missing = {"id", "ts", "user", "kind", "payload"} - set(record)
        if missing:
            raise LogError(f"event is missing {', '.join(sorted(missing))}")
        if record["kind"] not in EVENT_KINDS:
            raise LogError(f"unknown event kind {record['kind']!r}")
        return cls(
            id=int(record["id"]),
            user=str(record["user"]),
            object_id=record.get("object"),
            ts=str(record["ts"]),
            kind=str(record["kind"]),
            payload=dict(record["payload"]),
        )


def utc_now() -> str:
    """Current time as a UTC ISO-8601 string with milliseconds."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EventLog:
    """Append-only JSONL file holding every event.

    The handle is opened once in append mode and kept, so an append is one
    ``write`` plus (for judgements) one ``fsync``. Appends are serialized by a
    lock: interleaved partial lines would be the one corruption this format
    cannot survive.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._handle = self.path.open("a", encoding="utf-8")
        self._next_id = self._scan_last_id() + 1
        self._seen_size = self._size()

    def _size(self) -> int:
        try:
            return self.path.stat().st_size
        except FileNotFoundError:  # pragma: no cover - the file is created on open
            return 0

    def _scan_last_id(self) -> int:
        last = 0
        for event in self.read():
            last = max(last, event.id)
        return last

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Hold an exclusive advisory lock on the log for the duration of a write.

        ``flock`` is per open file description and is released if the process
        dies, so a crash cannot leave the log permanently locked.
        """
        fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)

    def read(self) -> Iterator[Event]:
        """Yield every event in the file, oldest first.

        A truncated final line — the signature of a crash mid-write — is
        skipped rather than fatal: the event it would have described never
        completed, so nothing is lost by ignoring it. A malformed line anywhere
        *else* is an error, because that means real damage.

        Raises:
            LogError: On a malformed line that is not the last one.
        """
        if not self.path.is_file():
            return
        with self.path.open(encoding="utf-8") as handle:
            lines = handle.readlines()
        for number, line in enumerate(lines, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                yield Event.from_json(text)
            except LogError as exc:
                if number == len(lines) and not line.endswith("\n"):
                    return
                raise LogError(f"{self.path}:{number}: {exc}") from exc

    def append(
        self,
        user: str,
        kind: str,
        payload: dict[str, Any],
        object_id: str | None = None,
    ) -> Event:
        """Append one event and return it, with its assigned id.

        Args:
            user: The acting user's name.
            kind: One of :data:`EVENT_KINDS`.
            payload: Kind-specific body; must be JSON-serializable.
            object_id: The object judged, where the kind has one.

        Returns:
            The appended :class:`Event`.

        Raises:
            LogError: If ``kind`` is not recognised.
        """
        if kind not in EVENT_KINDS:
            raise LogError(f"unknown event kind {kind!r}; expected one of {', '.join(EVENT_KINDS)}")
        with self._lock, self._exclusive():
            # Another process (`vi adduser` against a live server) may have
            # appended since our last write. Choosing an id without checking
            # would silently duplicate one, so the check happens under the same
            # lock that guards the write.
            if self._size() != self._seen_size:
                self._next_id = self._scan_last_id() + 1
            event = Event(
                id=self._next_id,
                user=user,
                object_id=object_id,
                ts=utc_now(),
                kind=kind,
                payload=payload,
            )
            self._next_id += 1
            self._handle.write(event.to_json() + "\n")
            self._handle.flush()
            if kind in DURABLE_KINDS:
                os.fsync(self._handle.fileno())
            self._seen_size = self._size()
        return event

    def close(self) -> None:
        with self._lock:
            self._handle.close()

    def __enter__(self) -> EventLog:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


# --------------------------------------------------------------------------
# replay
# --------------------------------------------------------------------------


def replay(conn: sqlite3.Connection, events: Iterator[Event] | list[Event]) -> int:
    """Rebuild ``users``, ``events``, ``results``, ``cursor`` and ``inspections``.

    This is the whole of ``vi rebuild``, and the reason the log is allowed to be
    the record: given the lines, every table here is a pure function of them.

    ``assignments`` is deliberately *not* rebuilt here — it is derived from the
    index and the project config by :mod:`vi.assign`, not from history, so
    replaying an old log against a re-indexed campaign picks up the new objects.

    Args:
        conn: A connection whose schema is already applied. Its tables are
            emptied first; the caller owns the transaction boundary.
        events: The events, oldest first.

    Returns:
        The number of events replayed.

    Raises:
        LogError: If an event references a user or event that the log never
            created — meaning the log is not self-contained, which would defeat
            the point of it.
    """
    conn.execute("DELETE FROM results")
    conn.execute("DELETE FROM skips")
    conn.execute("DELETE FROM cursor")
    conn.execute("DELETE FROM inspections")
    conn.execute("DELETE FROM assignments")
    conn.execute("DELETE FROM users")
    # events is append-only, so it cannot be cleared by DELETE. Rebuilding into
    # a fresh database is the supported path; refuse to half-rebuild into a
    # populated one rather than silently duplicating history.
    existing = conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"]
    if existing:
        raise LogError(
            f"refusing to replay into a database that already holds {existing} events; "
            "rebuild into a fresh file"
        )

    user_ids: dict[str, int] = {}
    # event id -> (user, object) for resolving what a revert supersedes
    submitted: dict[int, tuple[str, str]] = {}
    reverted: set[int] = set()
    count = 0

    for event in events:
        count += 1
        if event.kind == "user_add":
            name = str(event.payload.get("name", event.user))
            conn.execute(
                "INSERT OR IGNORE INTO users (name, password_hash, role) VALUES (?, ?, ?)",
                (
                    name,
                    str(event.payload.get("password_hash", "")),
                    str(event.payload.get("role", "inspector")),
                ),
            )
            row = conn.execute("SELECT id FROM users WHERE name = ?", (name,)).fetchone()
            user_ids[name] = int(row["id"])

        if event.user not in user_ids and event.kind != "user_add":
            raise LogError(
                f"event {event.id} ({event.kind}) is by unknown user {event.user!r}; "
                "the log must create every user it references"
            )
        user_id = user_ids[event.user]

        conn.execute(
            "INSERT INTO events (id, user_id, object_id, ts, kind, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                event.id,
                user_id,
                event.object_id,
                event.ts,
                event.kind,
                json.dumps(event.payload, separators=(",", ":")),
            ),
        )

        if event.kind == "user_passwd":
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (str(event.payload.get("password_hash", "")), user_id),
            )
        elif event.kind == "submit":
            assert event.object_id is not None
            submitted[event.id] = (event.user, event.object_id)
            _set_result(conn, user_id, event.object_id, event.id, event.ts, event.payload)
        elif event.kind == "skip":
            assert event.object_id is not None
            record_skip(conn, user_id, event.object_id, event.ts)
        elif event.kind == "revert":
            target = int(event.payload.get("event_id", 0))
            if target not in submitted:
                raise LogError(
                    f"event {event.id} reverts {target}, which is not a submit in this log"
                )
            reverted.add(target)
            _restore_previous(conn, user_ids, submitted, reverted, target)

    _recount_inspections(conn)
    return count


def _set_result(
    conn: sqlite3.Connection,
    user_id: int,
    object_id: str,
    event_id: int,
    ts: str,
    payload: dict[str, Any],
) -> None:
    conn.execute(
        "INSERT INTO results (user_id, object_id, event_id, ts, payload_json) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (user_id, object_id) DO UPDATE SET "
        "event_id = excluded.event_id, ts = excluded.ts, payload_json = excluded.payload_json",
        (user_id, object_id, event_id, ts, json.dumps(payload, separators=(",", ":"))),
    )


def _restore_previous(
    conn: sqlite3.Connection,
    user_ids: dict[str, int],
    submitted: dict[int, tuple[str, str]],
    reverted: set[int],
    target: int,
) -> None:
    """After reverting event ``target``, fall back to that user's previous answer.

    Undoing a *revision* should leave the earlier answer standing, not nothing:
    the inspector is withdrawing the correction, not the whole judgement.
    """
    user, object_id = submitted[target]
    user_id = user_ids[user]
    candidates = [
        event_id
        for event_id, (owner, obj) in submitted.items()
        if owner == user and obj == object_id and event_id < target and event_id not in reverted
    ]
    if not candidates:
        conn.execute(
            "DELETE FROM results WHERE user_id = ? AND object_id = ?", (user_id, object_id)
        )
        return
    previous = max(candidates)
    row = conn.execute("SELECT ts, payload_json FROM events WHERE id = ?", (previous,)).fetchone()
    conn.execute(
        "INSERT INTO results (user_id, object_id, event_id, ts, payload_json) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (user_id, object_id) DO UPDATE SET "
        "event_id = excluded.event_id, ts = excluded.ts, payload_json = excluded.payload_json",
        (user_id, object_id, previous, row["ts"], row["payload_json"]),
    )


def record_skip(conn: sqlite3.Connection, user_id: int, object_id: str, ts: str) -> None:
    """Note that this user declined this object.

    A skip is not a judgement and never counts towards an object's inspections,
    but it does change what the pool offers *this* inspector: a source they have
    already declined drops behind everything else available to them.
    """
    conn.execute(
        "INSERT INTO skips (user_id, object_id, n, last_ts) VALUES (?, ?, 1, ?) "
        "ON CONFLICT (user_id, object_id) DO UPDATE SET n = n + 1, last_ts = excluded.last_ts",
        (user_id, object_id, ts),
    )


def _recount_inspections(conn: sqlite3.Connection) -> None:
    """Recompute the per-object inspection counts from ``results``.

    A count is never incremented in place; it is always this query. An
    incremental counter and the events it counts can drift apart, and a drifted
    progress number is worse than none.
    """
    conn.execute("DELETE FROM inspections")
    conn.execute(
        "INSERT INTO inspections (object_id, n_done) "
        "SELECT object_id, COUNT(DISTINCT user_id) FROM results GROUP BY object_id"
    )
