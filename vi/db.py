"""SQLite access for the two databases.

``index.sqlite`` is *derived* state: ``vitool index`` can always rebuild it from the
FITS files and the id list, so losing it costs a minute.

``vi.sqlite`` holds annotation results, which are irreplaceable human labour.
It is nonetheless also derived — from ``events.jsonl``, which is the real record
(see :mod:`vi.eventlog`).  That is deliberate: a database can be corrupted by a
bug in this code, whereas an append-only text file that is only ever opened in
``"a"`` mode is very hard to damage.  ``vitool rebuild`` reconstructs every table
here from that log alone.

The ``events`` table is append-only, enforced by triggers rather than by
convention, because the cost of being wrong is somebody's afternoon.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = [
    "INDEX_SCHEMA",
    "RUNTIME_SCHEMA",
    "connect",
    "open_index",
    "open_runtime",
]

INDEX_SCHEMA = """
CREATE TABLE IF NOT EXISTS objects (
    id           TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    hdu          INTEGER NOT NULL,
    row          INTEGER NOT NULL,
    order_index  INTEGER NOT NULL UNIQUE,
    meta_json    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS objects_order ON objects (order_index);

CREATE TABLE IF NOT EXISTS index_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


RUNTIME_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL DEFAULT '',
    role          TEXT NOT NULL CHECK (role IN ('inspector', 'manager')),
    active        INTEGER NOT NULL DEFAULT 1
);

-- The lease table. Nothing is dealt when a project is created or an account is
-- added: a row appears here only when an inspector asks for a batch, and every
-- row of theirs disappears when their session ends. `object_id` is the primary
-- key on its own, which is what makes "leased to somebody else" enforceable
-- rather than merely intended.
CREATE TABLE IF NOT EXISTS assignments (
    object_id   TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users (id),
    order_index INTEGER NOT NULL,
    batch_id    TEXT NOT NULL,
    taken_ts    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS assignments_order ON assignments (user_id, order_index);

-- Sessions are secrets and are disposable, so they are never written to the
-- event log. Tokens are stored hashed: reading this table hands out nothing.
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users (id),
    created_ts   TEXT NOT NULL,
    last_seen_ts TEXT NOT NULL,
    expires_ts   TEXT NOT NULL
);

-- Materialized from `skip` events, like `results`. Drives both the pool's
-- ordering and the "you skipped this before" notice.
CREATE TABLE IF NOT EXISTS skips (
    user_id   INTEGER NOT NULL REFERENCES users (id),
    object_id TEXT NOT NULL,
    n         INTEGER NOT NULL,
    last_ts   TEXT NOT NULL,
    PRIMARY KEY (user_id, object_id)
);
CREATE INDEX IF NOT EXISTS skips_object ON skips (object_id);

-- Append-only. The triggers below are the guarantee; the rest of the code is
-- merely well behaved.
CREATE TABLE IF NOT EXISTS events (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL,
    object_id    TEXT,
    ts           TEXT NOT NULL,
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_object ON events (user_id, object_id);

CREATE TRIGGER IF NOT EXISTS events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only: UPDATE is not allowed');
END;

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events is append-only: DELETE is not allowed');
END;

-- Materialized from events; safe to drop and rebuild at any time.
CREATE TABLE IF NOT EXISTS results (
    user_id      INTEGER NOT NULL REFERENCES users (id),
    object_id    TEXT NOT NULL,
    event_id     INTEGER NOT NULL REFERENCES events (id),
    ts           TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (user_id, object_id)
);
CREATE INDEX IF NOT EXISTS results_object ON results (object_id);

CREATE TABLE IF NOT EXISTS cursor (
    user_id     INTEGER PRIMARY KEY REFERENCES users (id),
    order_index INTEGER NOT NULL
);

-- How many distinct inspectors have recorded a judgement on each object.
-- Also materialized: it is a count over `results` and never a source of truth.
CREATE TABLE IF NOT EXISTS inspections (
    object_id TEXT PRIMARY KEY,
    n_done    INTEGER NOT NULL
);
"""


def connect(path: str | Path, *, create: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection in WAL mode with row access by column name.

    Args:
        path: Database file.
        create: Create the parent directory and the file if missing. When
            ``False``, a missing file is an error rather than an empty database
            silently created by SQLite.

    Returns:
        An open connection.

    Raises:
        FileNotFoundError: If the file does not exist and ``create`` is False.
    """
    db_path = Path(path)
    if not create and not db_path.is_file():
        raise FileNotFoundError(f"{db_path} does not exist — run `vitool index` first")
    if create:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def open_index(path: str | Path, *, create: bool = False) -> Iterator[sqlite3.Connection]:
    """Context manager wrapping :func:`connect`, applying the index schema."""
    conn = connect(path, create=create)
    try:
        if create:
            conn.executescript(INDEX_SCHEMA)
            conn.commit()
        yield conn
    finally:
        conn.close()


def open_runtime(path: str | Path, index_path: str | Path | None = None) -> sqlite3.Connection:
    """Open (creating if needed) the runtime database and apply its schema.

    Unlike :func:`open_index` this always creates: the runtime store starts
    empty on a project's first run, and an absent file is normal rather than a
    sign that a build step was skipped.

    Args:
        path: Path to ``vi.sqlite``.
        index_path: When given, ``index.sqlite`` is attached read-only as
            ``idx``. Allocating a batch then joins the object list against
            results, skips and leases in one statement, instead of pulling the
            campaign into Python to filter it.

    Returns:
        An open connection with the schema in place.
    """
    conn = connect(path, create=True)
    conn.executescript(RUNTIME_SCHEMA)
    if index_path is not None:
        conn.execute("ATTACH DATABASE ? AS idx", (f"file:{index_path}?mode=ro",))
    conn.commit()
    return conn
