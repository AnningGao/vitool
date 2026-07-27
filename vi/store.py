"""The annotation record: the event log, its materialized tables, and the writes.

Every state-changing operation in the system goes through one of the ``record_``
methods here, and each of them does the same two things in the same order:
append to the log, then apply to SQLite.  Nothing else writes to either.  That
single funnel is what makes ``vi rebuild`` trustworthy — there is no path by
which the database can come to hold something the log does not.

Writes are serialized by one lock. Phase 2 has a single inspector, but the log's
id sequence and the append order have to agree, and Phase 3 adds real
concurrency; a lock now costs nothing and removes the question.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vi import assign, batch
from vi.config import ProjectConfig
from vi.db import open_runtime
from vi.eventlog import Event, EventLog, LogError, record_skip, replay
from vi.indexing import ObjectIndex

__all__ = [
    "LOCAL_USER",
    "RecordError",
    "ResultRecord",
    "RuntimeStore",
    "User",
    "rebuild_from_log",
    "write_log_from_db",
]

# Phase 2 has no login. One implicit account owns everything, and Phase 3's real
# accounts arrive alongside it without a schema change. It is a manager because
# in a single-user instance the inspector *is* the project manager, and the
# admin views of Phase 3 must stay reachable by the account holding the data.
LOCAL_USER = "local"


class RecordError(RuntimeError):
    """Raised when an operation would put something invalid into the record."""


@dataclass(frozen=True)
class User:
    id: int
    name: str
    role: str


@dataclass(frozen=True)
class ResultRecord:
    """One materialized annotation."""

    object_id: str
    event_id: int
    ts: str
    payload: dict[str, Any]


class RuntimeStore:
    """Owns ``events.jsonl`` and ``vi.sqlite`` for one project."""

    def __init__(self, config: ProjectConfig, index: ObjectIndex) -> None:
        self.config = config
        self.index = index
        self.log = EventLog(config.store.log)
        self.conn = open_runtime(config.store.db, config.index_path)
        self._lock = threading.Lock()

        self._recover()
        # A restart ends every session, and ending a session releases its lease.
        # Nothing is dealt here: the pool hands work out only when asked.
        batch.release_all(self.conn)

    # -- startup ----------------------------------------------------------

    def _recover(self) -> None:
        """Reconcile the database with the log, which always wins.

        Normally this is a no-op. It matters after a crash between the log
        append and the SQLite write, and after a database that was lost or
        restored from an older backup: in both cases the log holds events the
        tables do not, and replaying is how they come back.
        """
        events = list(self.log.read())
        if not events:
            return
        last_in_db = self.conn.execute("SELECT MAX(id) AS id FROM events").fetchone()["id"]
        if last_in_db is not None and int(last_in_db) == events[-1].id:
            return
        rebuild_tables(self.conn, events)

    # -- users ------------------------------------------------------------

    def _append(
        self,
        user_name: str,
        user_id: int,
        kind: str,
        payload: dict[str, Any],
        object_id: str | None = None,
    ) -> int:
        """Append to the log, then mirror into ``events``. The only write path.

        Both halves live here so they cannot drift: an event that reaches the
        log but not the table would make the live database disagree with its own
        rebuild, which is the one inconsistency this design exists to prevent.
        Callers hold ``self._lock`` and own the commit.
        """
        event = self.log.append(user_name, kind, payload, object_id=object_id)
        self.conn.execute(
            "INSERT INTO events (id, user_id, object_id, ts, kind, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                event.id,
                user_id,
                object_id,
                event.ts,
                kind,
                json.dumps(payload, separators=(",", ":")),
            ),
        )
        return event.id

    def ensure_user(self, name: str, *, role: str = "inspector", password_hash: str = "") -> User:
        """Return the named user, creating them (and logging it) if absent."""
        row = self.conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
        if row is not None:
            return User(id=int(row["id"]), name=str(row["name"]), role=str(row["role"]))
        with self._lock:
            cursor = self.conn.execute(
                "INSERT INTO users (name, password_hash, role) VALUES (?, ?, ?)",
                (name, password_hash, role),
            )
            user_id = int(cursor.lastrowid or 0)
            self._append(
                name,
                user_id,
                "user_add",
                {"name": name, "role": role, "password_hash": password_hash},
            )
            self.conn.commit()
        return self.user(name)

    def set_password(self, name: str, password_hash: str) -> None:
        """Change an account's password, logging the new hash.

        The hash is in the log because ``vi rebuild`` reconstructs `users` from
        it; without this event a rebuild would restore the *previous* password.
        """
        user = self.user(name)
        with self._lock:
            self._append(user.name, user.id, "user_passwd", {"password_hash": password_hash})
            self.conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user.id)
            )
            self.conn.commit()

    def users(self) -> list[User]:
        return [
            User(id=int(r["id"]), name=str(r["name"]), role=str(r["role"]))
            for r in self.conn.execute("SELECT * FROM users ORDER BY id")
        ]

    def user_by_id(self, user_id: int) -> User:
        row = self.conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise RecordError(f"no such user id {user_id}")
        return User(id=int(row["id"]), name=str(row["name"]), role=str(row["role"]))

    def password_hash(self, name: str) -> str:
        row = self.conn.execute(
            "SELECT password_hash FROM users WHERE name = ?", (name,)
        ).fetchone()
        return str(row["password_hash"]) if row else ""

    def user(self, name: str) -> User:
        row = self.conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise RecordError(f"no such user {name!r}")
        return User(id=int(row["id"]), name=str(row["name"]), role=str(row["role"]))

    # -- reading ----------------------------------------------------------

    def result(self, user: User, object_id: str) -> ResultRecord | None:
        """This user's current answer for an object, or None."""
        row = self.conn.execute(
            "SELECT * FROM results WHERE user_id = ? AND object_id = ?",
            (user.id, object_id),
        ).fetchone()
        if row is None:
            return None
        return ResultRecord(
            object_id=object_id,
            event_id=int(row["event_id"]),
            ts=str(row["ts"]),
            payload=json.loads(row["payload_json"]),
        )

    def skipped_before(self, user: User, object_id: str) -> dict[str, Any] | None:
        """When and why this inspector last declined this source, if they did.

        A skipped source is deprioritised rather than excluded, so it can come
        back round once everything else available to them is exhausted. When it
        does, they are told — being shown something you deliberately passed on,
        with no indication that you had, invites an accidental answer.
        """
        row = self.conn.execute(
            "SELECT n, last_ts FROM skips WHERE user_id = ? AND object_id = ?",
            (user.id, object_id),
        ).fetchone()
        if row is None:
            return None
        reason = self.conn.execute(
            "SELECT payload_json FROM events "
            "WHERE user_id = ? AND object_id = ? AND kind = 'skip' ORDER BY id DESC LIMIT 1",
            (user.id, object_id),
        ).fetchone()
        return {
            "n": int(row["n"]),
            "ts": str(row["last_ts"]),
            "reason": json.loads(reason["payload_json"]).get("reason", "") if reason else "",
        }

    def position(self, user: User, order_index: int) -> dict[str, Any]:
        """Everything the client needs to describe a place in the current batch."""
        total = assign.assignment_size(self.conn, user.id)
        object_id = assign.object_at(self.conn, user.id, order_index)
        record = self.result(user, object_id) if object_id else None
        return {
            "order_index": order_index,
            "total": total,
            "object_id": object_id,
            "at_start": order_index <= 0,
            "at_end": order_index >= total - 1,
            "recorded": None
            if record is None
            else {"ts": record.ts, "event_id": record.event_id, "form": record.payload},
            "skipped_before": self.skipped_before(user, object_id) if object_id else None,
            "inspections": {
                "done": assign.inspections_done(self.conn, object_id) if object_id else 0,
                "target": self.config.assignment.inspections,
            },
            "batch": batch.batch_progress(self.conn, user.id),
            "pool": batch.pool_size(self.conn, user.id, self.config),
        }

    def progress(self) -> dict[str, Any]:
        return assign.campaign_progress(self.conn, self.index, self.config)

    # -- writing ----------------------------------------------------------

    def record_cursor(self, user: User, order_index: int) -> int:
        """Move the cursor within the current batch.

        Deliberately *not* logged. Phase 2 logged cursor moves so a restart
        could resume exactly; a restart now releases the batch the position
        refers to, so logging it would preserve a pointer into something that no
        longer exists. The table alone is enough to survive a browser reload,
        which is the only interruption the position outlives.
        """
        position = assign.clamp_cursor(self.conn, user.id, order_index)
        assign.set_cursor(self.conn, user.id, position)
        self.conn.commit()
        return position

    def cursor(self, user: User) -> int:
        return assign.clamp_cursor(self.conn, user.id, assign.get_cursor(self.conn, user.id))

    def record_submit(self, user: User, object_id: str, form: dict[str, Any]) -> int:
        """Append a judgement and materialize it. Returns the new event id."""
        self.require_assigned(user, object_id)
        with self._lock:
            event_id = self._append(user.name, user.id, "submit", form, object_id=object_id)
            row = self.conn.execute(
                "SELECT ts FROM events WHERE id = ?", (event_id,)
            ).fetchone()
            self.conn.execute(
                "INSERT INTO results (user_id, object_id, event_id, ts, payload_json) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id, object_id) DO UPDATE SET "
                "event_id = excluded.event_id, ts = excluded.ts, "
                "payload_json = excluded.payload_json",
                (
                    user.id,
                    object_id,
                    event_id,
                    row["ts"],
                    json.dumps(form, separators=(",", ":")),
                ),
            )
            self._recount(object_id)
            self.conn.commit()
        return event_id

    def record_skip(self, user: User, object_id: str, reason: str = "") -> int:
        """Append a deliberate skip. Skips are not judgements and do not count."""
        self.require_assigned(user, object_id)
        with self._lock:
            event_id = self._append(
                user.name, user.id, "skip", {"reason": reason}, object_id=object_id
            )
            row = self.conn.execute("SELECT ts FROM events WHERE id = ?", (event_id,)).fetchone()
            record_skip(self.conn, user.id, object_id, str(row["ts"]))
            self.conn.commit()
        return event_id

    def record_revert_for(self, actor: User, owner: User, object_id: str) -> int:
        """Withdraw ``owner``'s record, on ``actor``'s authority.

        The appended event names the *actor*, so the log answers "who undid
        this"; replay restores the *owner's* previous answer, because the
        judgement being withdrawn was always theirs. A manager reverting an
        inspector's record therefore needs no special case in the durability
        rules — only this entry point.
        """
        record = self.result(owner, object_id)
        if record is None:
            raise RecordError(f"nothing recorded by {owner.name} for object {object_id} to undo")
        with self._lock:
            event_id = self._append(
                actor.name, actor.id, "revert", {"event_id": record.event_id},
                object_id=object_id,
            )
            self._restore_previous(owner, object_id, record.event_id)
            self._recount(object_id)
            self.conn.commit()
        return event_id

    def record_revert(self, user: User, object_id: str) -> int:
        """Undo this user's current answer for an object.

        The judgement is not deleted — it stays in ``events`` forever and a
        ``revert`` is appended naming it. If the record had been revised, the
        earlier answer is restored rather than the object being left blank: the
        inspector is withdrawing the correction, not the whole judgement.

        Raises:
            RecordError: If there is nothing recorded to undo.
        """
        record = self.result(user, object_id)
        if record is None:
            raise RecordError(f"nothing recorded for object {object_id} to undo")
        with self._lock:
            event_id = self._append(
                user.name,
                user.id,
                "revert",
                {"event_id": record.event_id},
                object_id=object_id,
            )
            self._restore_previous(user, object_id, record.event_id)
            self._recount(object_id)
            self.conn.commit()
        return event_id

    # -- helpers ----------------------------------------------------------

    def require_assigned(self, user: User, object_id: str) -> None:
        """Raise unless this object is on this user's work list."""
        row = self.conn.execute(
            "SELECT 1 FROM assignments WHERE user_id = ? AND object_id = ?",
            (user.id, object_id),
        ).fetchone()
        if row is None:
            raise RecordError(f"object {object_id} is not assigned to {user.name}")

    def _restore_previous(self, user: User, object_id: str, reverted_event: int) -> None:
        """Fall back to this user's most recent earlier, non-reverted submit."""
        reverted = {
            int(json.loads(row["payload_json"])["event_id"])
            for row in self.conn.execute(
                "SELECT payload_json FROM events "
                "WHERE user_id = ? AND object_id = ? AND kind = 'revert'",
                (user.id, object_id),
            )
        }
        reverted.add(reverted_event)
        for row in self.conn.execute(
            "SELECT id, ts, payload_json FROM events "
            "WHERE user_id = ? AND object_id = ? AND kind = 'submit' AND id < ? "
            "ORDER BY id DESC",
            (user.id, object_id, reverted_event),
        ):
            if int(row["id"]) in reverted:
                continue
            self.conn.execute(
                "INSERT INTO results (user_id, object_id, event_id, ts, payload_json) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id, object_id) DO UPDATE SET "
                "event_id = excluded.event_id, ts = excluded.ts, "
                "payload_json = excluded.payload_json",
                (user.id, object_id, int(row["id"]), row["ts"], row["payload_json"]),
            )
            return
        self.conn.execute(
            "DELETE FROM results WHERE user_id = ? AND object_id = ?", (user.id, object_id)
        )

    def _recount(self, object_id: str) -> None:
        """Recompute one object's inspection count from ``results``.

        Always a recount, never an increment: a counter maintained by arithmetic
        can drift from the events it counts, and a wrong progress number is
        worse than none.
        """
        row = self.conn.execute(
            "SELECT COUNT(DISTINCT user_id) AS n FROM results WHERE object_id = ?",
            (object_id,),
        ).fetchone()
        n_done = int(row["n"])
        if n_done:
            self.conn.execute(
                "INSERT INTO inspections (object_id, n_done) VALUES (?, ?) "
                "ON CONFLICT (object_id) DO UPDATE SET n_done = excluded.n_done",
                (object_id, n_done),
            )
        else:
            self.conn.execute("DELETE FROM inspections WHERE object_id = ?", (object_id,))

    def close(self) -> None:
        self.log.close()
        self.conn.close()


def rebuild_tables(conn: sqlite3.Connection, events: Any) -> int:
    """Replay a log into a connection whose ``events`` table must be discardable.

    ``events`` is append-only and its triggers refuse ``DELETE``, so rebuilding
    means dropping the table and letting the schema recreate it. That is only
    ever done here, against a database that is by definition already suspect.

    Foreign keys are suspended for the duration. ``results.event_id`` references
    ``events(id)``, so with enforcement on, the ``DROP`` below fails on any
    database that already holds a judgement — which is every database worth
    recovering. Suspending is safe rather than merely convenient: :func:`replay`
    repopulates ``results`` and ``events`` from the same log, so the two are
    consistent again before enforcement returns.
    """
    from vi.db import RUNTIME_SCHEMA

    # PRAGMA foreign_keys is a no-op inside a transaction, so close any open one.
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("DROP TRIGGER IF EXISTS events_no_update")
        conn.execute("DROP TRIGGER IF EXISTS events_no_delete")
        conn.execute("DROP TABLE IF EXISTS events")
        conn.commit()

        conn.executescript(RUNTIME_SCHEMA)
        count = replay(conn, events)
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys=ON")
    return count


def write_log_from_db(db_path: str | Path, log_path: str | Path) -> int:
    """Reconstruct ``events.jsonl`` from a database's ``events`` table.

    The inverse of :func:`rebuild_from_log`, and it exists for exactly one
    situation: a restore in which the database is **ahead of** the log.

    Litestream replicates ``vi.sqlite`` continuously while the log is copied on a
    timer, so after a disaster the restored database can hold judgements the
    restored log does not. That state is not merely untidy — it is destructive.
    :meth:`RuntimeStore._recover` treats the log as authoritative and rebuilds
    every table from it whenever the two disagree, so simply starting the server
    would discard the newer events for good. Running this first makes the log
    the longer of the two, and recovery then has nothing to undo.

    Args:
        db_path: A ``vi.sqlite`` to read. Opened read-only; never modified.
        log_path: Where to write. Replaced if it exists.

    Returns:
        The number of events written.

    Raises:
        LogError: If the database is missing or has no ``events`` table.
    """
    source = Path(db_path)
    if not source.is_file():
        raise LogError(f"{source} does not exist")

    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        try:
            rows = list(
                conn.execute(
                    # The log records a user's *name* and the table their row id,
                    # so this join is what makes the output identical to what was
                    # originally appended rather than merely equivalent.
                    "SELECT e.id, e.ts, u.name AS user, e.object_id, e.kind, e.payload_json "
                    "FROM events AS e JOIN users AS u ON u.id = e.user_id ORDER BY e.id"
                )
            )
        except sqlite3.OperationalError as exc:
            raise LogError(f"{source} does not look like a vitool database: {exc}") from exc

        target = Path(log_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as handle:
            for row in rows:
                event = Event(
                    id=int(row["id"]),
                    user=str(row["user"]),
                    object_id=None if row["object_id"] is None else str(row["object_id"]),
                    ts=str(row["ts"]),
                    kind=str(row["kind"]),
                    payload=json.loads(row["payload_json"]),
                )
                handle.write(event.to_json() + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        conn.close()
    return len(rows)


def rebuild_from_log(log_path: str | Path, db_path: str | Path) -> int:
    """Rebuild a runtime database from a JSONL log alone.

    This is ``vi rebuild``, and the proof that the log really is the record.

    Args:
        log_path: The ``events.jsonl`` to replay.
        db_path: The database to write. Replaced if it exists.

    Returns:
        The number of events replayed.

    Raises:
        LogError: If the log is unreadable or references users it never created.
    """
    source = Path(log_path)
    if not source.is_file():
        raise LogError(f"{source} does not exist")
    target = Path(db_path)
    for suffix in ("", "-wal", "-shm"):
        stale = Path(str(target) + suffix)
        if stale.exists():
            stale.unlink()

    with EventLog(source) as log:
        events = list(log.read())
    conn = open_runtime(target)
    try:
        return rebuild_tables(conn, events)
    finally:
        conn.close()
