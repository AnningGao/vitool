"""Who inspects what, in what order, and where each of them has got to.

Assignment is **derived**, never recorded: given the index, the project config
and the user list, the same assignment comes out every time.  That is what makes
it safe for ``vi rebuild`` to ignore assignments in the log and recompute them,
so a log replayed against a re-indexed campaign picks up the new objects instead
of resurrecting the old set.

The cursor is the opposite — it is a fact about a person, so it lives in the
event log and is only *materialized* here.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from functools import partial
from typing import Any

from vi.config import ProjectConfig
from vi.indexing import ObjectIndex

__all__ = ["Assignment", "assign_objects", "campaign_progress", "ensure_assignments"]


@dataclass(frozen=True)
class Assignment:
    """One user's ordered work list."""

    user_id: int
    user_name: str
    object_ids: tuple[str, ...]


def _sort_key(object_id: str, user_name: str) -> str:
    """Stable per-user pseudo-random order (§8): the same user always sees the same sequence."""
    return hashlib.sha256(f"{object_id}\x00{user_name}".encode()).hexdigest()


def assign_objects(
    object_ids: list[str],
    users: list[tuple[int, str]],
    *,
    inspections: int,
    order: str,
) -> list[Assignment]:
    """Distribute objects over users so each object gets ``inspections`` inspectors.

    Objects are dealt round-robin from a rotating offset, so with ``inspections``
    smaller than the user count the load stays even and no user gets a
    contiguous block of the ranking. When there are fewer users than
    ``inspections``, every user gets every object — the campaign cannot reach
    its target, and the per-object counts will say so rather than pretending.

    Args:
        object_ids: Every indexed object, in index (campaign) order.
        users: ``(id, name)`` pairs, in a stable order.
        inspections: How many distinct inspectors each object needs.
        order: ``"index"`` to keep campaign order, ``"shuffle"`` for a stable
            per-user hash order.

    Returns:
        One :class:`Assignment` per user, in the order given.
    """
    if not users:
        return []

    per_object = min(inspections, len(users))
    buckets: dict[int, list[str]] = {user_id: [] for user_id, _ in users}
    for rank, object_id in enumerate(object_ids):
        for offset in range(per_object):
            user_id = users[(rank + offset) % len(users)][0]
            buckets[user_id].append(object_id)

    assignments = []
    for user_id, user_name in users:
        ids = buckets[user_id]
        if order == "shuffle":
            ids = sorted(ids, key=partial(_sort_key, user_name=user_name))
        assignments.append(Assignment(user_id=user_id, user_name=user_name, object_ids=tuple(ids)))
    return assignments


def ensure_assignments(
    conn: sqlite3.Connection, index: ObjectIndex, config: ProjectConfig
) -> dict[int, int]:
    """Recompute and store the assignment table.

    Idempotent: it is safe (and cheap at campaign sizes) to call on every
    startup, which is what keeps assignments in step with a re-indexed project.

    Args:
        conn: The runtime database.
        index: The object index, read in campaign order.
        config: The project, for ``[assignment]``.

    Returns:
        ``{user_id: number of objects assigned}``.
    """
    users = [
        (int(row["id"]), str(row["name"]))
        for row in conn.execute("SELECT id, name FROM users ORDER BY id")
    ]
    object_ids = [index.at(i).id for i in range(index.count())]
    assignments = assign_objects(
        object_ids,
        users,
        inspections=config.assignment.inspections,
        order=config.assignment.order,
    )

    conn.execute("DELETE FROM assignments")
    conn.executemany(
        "INSERT INTO assignments (user_id, object_id, order_index) VALUES (?, ?, ?)",
        [
            (assignment.user_id, object_id, position)
            for assignment in assignments
            for position, object_id in enumerate(assignment.object_ids)
        ],
    )
    conn.commit()
    return {a.user_id: len(a.object_ids) for a in assignments}


# --------------------------------------------------------------------------
# cursor
# --------------------------------------------------------------------------


def assignment_size(conn: sqlite3.Connection, user_id: int) -> int:
    """How many objects this user has been assigned."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM assignments WHERE user_id = ?", (user_id,)
    ).fetchone()
    return int(row["n"])


def object_at(conn: sqlite3.Connection, user_id: int, order_index: int) -> str | None:
    """The object at a position in a user's list, or None if out of range."""
    row = conn.execute(
        "SELECT object_id FROM assignments WHERE user_id = ? AND order_index = ?",
        (user_id, order_index),
    ).fetchone()
    return str(row["object_id"]) if row else None


def get_cursor(conn: sqlite3.Connection, user_id: int) -> int:
    """The user's resume position; 0 if they have never navigated."""
    row = conn.execute(
        "SELECT order_index FROM cursor WHERE user_id = ?", (user_id,)
    ).fetchone()
    return int(row["order_index"]) if row else 0


def clamp_cursor(conn: sqlite3.Connection, user_id: int, order_index: int) -> int:
    """Clamp a position into the user's assignment range.

    The cursor stops at the ends rather than wrapping: an inspector who reaches
    the end of a campaign should be told so, not silently returned to the start
    to redo work they have already done.
    """
    total = assignment_size(conn, user_id)
    if total == 0:
        return 0
    return max(0, min(order_index, total - 1))


def set_cursor(conn: sqlite3.Connection, user_id: int, order_index: int) -> None:
    """Materialize a cursor position. The event log is what makes it durable."""
    conn.execute(
        "INSERT INTO cursor (user_id, order_index) VALUES (?, ?) "
        "ON CONFLICT (user_id) DO UPDATE SET order_index = excluded.order_index",
        (user_id, order_index),
    )


# --------------------------------------------------------------------------
# progress
# --------------------------------------------------------------------------


def inspections_done(conn: sqlite3.Connection, object_id: str) -> int:
    """How many distinct inspectors have recorded a judgement on one object."""
    row = conn.execute(
        "SELECT n_done FROM inspections WHERE object_id = ?", (object_id,)
    ).fetchone()
    return int(row["n_done"]) if row else 0


def campaign_progress(
    conn: sqlite3.Connection, index: ObjectIndex, config: ProjectConfig
) -> dict[str, Any]:
    """Campaign-wide inspection progress.

    ``reachable`` is the target actually achievable with the users that exist —
    ``min(inspections, n_users)``. Reporting the unreachable target as though it
    were in prospect would make a single-inspector campaign look permanently
    broken instead of simply single-inspector.
    """
    target = config.assignment.inspections
    n_users = int(conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"])
    total_objects = index.count()
    row = conn.execute(
        "SELECT COUNT(*) AS objects, COALESCE(SUM(n_done), 0) AS done FROM inspections"
    ).fetchone()
    complete = int(
        conn.execute(
            "SELECT COUNT(*) AS n FROM inspections WHERE n_done >= ?",
            (min(target, max(n_users, 1)),),
        ).fetchone()["n"]
    )
    return {
        "objects": total_objects,
        "target": target,
        "reachable": min(target, max(n_users, 1)),
        "users": n_users,
        "started": int(row["objects"]),
        "inspections_done": int(row["done"]),
        "complete": complete,
    }
