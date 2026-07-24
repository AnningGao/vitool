"""SQLite access for the object index.

Phase 1 has exactly one database, ``index.sqlite``, and it is *derived* state:
``vi index`` can always rebuild it from the FITS files and the id list.  The
runtime database that holds irreplaceable human judgements (``vi.sqlite`` and
its append-only JSONL companion) arrives in Phase 2 and gets much stronger
guarantees; nothing here should be taken as the pattern for it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

__all__ = ["INDEX_SCHEMA", "connect", "open_index"]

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
