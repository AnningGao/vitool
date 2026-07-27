"""Position within a batch, and campaign-wide progress.

Deciding *which* sources an inspector gets is :mod:`vi.batch`'s job — nothing is
dealt in advance, so there is no static assignment to compute here any more.
What is left is navigation inside the batch somebody currently holds, and the
counting that says how far the campaign has got.

The cursor is ephemeral, like the lease it points into. It survives a browser
reload; it does not survive the session, because the batch does not either.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from vi.config import ProjectConfig
from vi.indexing import ObjectIndex

__all__ = [
    "assignment_size",
    "campaign_progress",
    "clamp_cursor",
    "get_cursor",
    "inspections_done",
    "object_at",
    "position_of",
    "set_cursor",
]


def assignment_size(conn: sqlite3.Connection, user_id: int) -> int:
    """How many sources this inspector currently holds."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM assignments WHERE user_id = ?", (user_id,)
    ).fetchone()
    return int(row["n"])


def object_at(conn: sqlite3.Connection, user_id: int, order_index: int) -> str | None:
    """The source at a position in this inspector's batch, or None if out of range."""
    row = conn.execute(
        "SELECT object_id FROM assignments WHERE user_id = ? AND order_index = ?",
        (user_id, order_index),
    ).fetchone()
    return str(row["object_id"]) if row else None


def position_of(conn: sqlite3.Connection, user_id: int, object_id: str) -> int | None:
    """Where a source sits in this inspector's batch, or None if they lack it.

    The inverse of :func:`object_at`, and the reason "go to object id" needs a
    server round trip at all: positions here are **within a batch**, while the
    identifier an inspector types is a campaign-wide name. Only the assignment
    table knows how to get from one to the other, and only for this user.
    """
    row = conn.execute(
        "SELECT order_index FROM assignments WHERE user_id = ? AND object_id = ?",
        (user_id, object_id),
    ).fetchone()
    return int(row["order_index"]) if row else None


def get_cursor(conn: sqlite3.Connection, user_id: int) -> int:
    """Where this inspector is in their batch; 0 if they have not moved."""
    row = conn.execute("SELECT order_index FROM cursor WHERE user_id = ?", (user_id,)).fetchone()
    return int(row["order_index"]) if row else 0


def clamp_cursor(conn: sqlite3.Connection, user_id: int, order_index: int) -> int:
    """Clamp a position into the current batch.

    The cursor stops at the ends rather than wrapping: reaching the end of a
    batch should offer another batch, not silently send the inspector back to
    the start of work they have just done.
    """
    total = assignment_size(conn, user_id)
    if total == 0:
        return 0
    return max(0, min(order_index, total - 1))


def set_cursor(conn: sqlite3.Connection, user_id: int, order_index: int) -> None:
    """Store a position. Not logged — see :meth:`vi.store.RuntimeStore.record_cursor`."""
    conn.execute(
        "INSERT INTO cursor (user_id, order_index) VALUES (?, ?) "
        "ON CONFLICT (user_id) DO UPDATE SET order_index = excluded.order_index",
        (user_id, order_index),
    )


def inspections_done(conn: sqlite3.Connection, object_id: str) -> int:
    """How many distinct inspectors have recorded a judgement on one source."""
    row = conn.execute(
        "SELECT n_done FROM inspections WHERE object_id = ?", (object_id,)
    ).fetchone()
    return int(row["n_done"]) if row else 0


def campaign_progress(
    conn: sqlite3.Connection, index: ObjectIndex, config: ProjectConfig
) -> dict[str, Any]:
    """Campaign-wide inspection progress.

    ``reachable`` is the target actually achievable with the accounts that
    exist — ``min(inspections, n_users)``. Reporting an unreachable target as
    though it were in prospect would make a single-inspector campaign look
    permanently broken instead of simply single-inspector.
    """
    target = config.assignment.inspections
    n_users = int(conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"])
    row = conn.execute(
        "SELECT COUNT(*) AS objects, COALESCE(SUM(n_done), 0) AS done FROM inspections"
    ).fetchone()
    reachable = min(target, max(n_users, 1))
    complete = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM inspections WHERE n_done >= ?", (reachable,)
        ).fetchone()["n"]
    )
    leased = int(conn.execute("SELECT COUNT(*) AS n FROM assignments").fetchone()["n"])
    return {
        "objects": index.count(),
        "target": target,
        "reachable": reachable,
        "users": n_users,
        "started": int(row["objects"]),
        "inspections_done": int(row["done"]),
        "complete": complete,
        "leased": leased,
    }
