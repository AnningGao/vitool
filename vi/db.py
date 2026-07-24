"""SQLite access for the two databases.

``index.sqlite`` is *derived* state: ``vi index`` can always rebuild it from the
FITS files and the id list, so losing it costs a minute.

``vi.sqlite`` holds annotation results, which are irreplaceable human labour.
It is nonetheless also derived — from ``events.jsonl``, which is the real record
(see :mod:`vi.eventlog`).  That is deliberate: a database can be corrupted by a
bug in this code, whereas an append-only text file that is only ever opened in
``"a"`` mode is very hard to damage.  ``vi rebuild`` reconstructs every table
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
    role          TEXT NOT NULL CHECK (role IN ('inspector', 'manager'))
);

CREATE TABLE IF NOT EXISTS assignments (
    user_id     INTEGER NOT NULL REFERENCES users (id),
    object_id   TEXT NOT NULL,
    order_index INTEGER NOT NULL,
    PRIMARY KEY (user_id, object_id)
);
CREATE INDEX IF NOT EXISTS assignments_order ON assignments (user_id, order_index);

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
        raise FileNotFoundError(f"{db_path} does not exist — run `vi index` first")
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


def open_runtime(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the runtime database and apply its schema.

    Unlike :func:`open_index` this always creates: the runtime store starts
    empty on a project's first run, and an absent file is normal rather than a
    sign that a build step was skipped.

    Args:
        path: Path to ``vi.sqlite``.

    Returns:
        An open connection with the schema in place.
    """
    conn = connect(path, create=True)
    conn.executescript(RUNTIME_SCHEMA)
    conn.commit()
    return conn
