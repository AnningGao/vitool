"""The work pool: which sources are available, to whom, and in what order.

Nothing is allocated when a project is created or when an account is added. An
inspector asks for a batch of N sources, works through it, and decides whether
to take another. Whatever is left when they stop working goes back to the pool:
on logout, on a server restart, on session expiry, or — the case that covers
closing the tab, quitting the browser and pulling the plug alike — when their
page stops sending its heartbeat. See :func:`release_stale`.

**A source is available to an inspector when** it has not yet reached the
project's inspection target, nobody else holds it, and that inspector has not
already recorded a judgement on it. (Their own past judgement excludes it
because the target counts *distinct* inspectors: the same person twice is not
two inspections.)

**The order is** — and this is the whole policy, in one sort:

1. sources this inspector has **not skipped** before, ahead of ones they have;
2. then **fewest inspections completed**, so with a target of 2 a source at 0
   outranks one at 1 and the campaign fills in evenly rather than finishing a
   few sources while others sit untouched;
3. then campaign rank, which for an ``id_list`` project is the order the list
   was written in — usually a ranking somebody meant.

A skipped source is deprioritised rather than excluded, so a source everyone
skips keeps circulating instead of quietly retiring below its target. When one
does come back round, the page says so.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from typing import Any

from vi.auth import idle_since, quiet_since
from vi.config import ProjectConfig
from vi.eventlog import utc_now

# Guards the read-then-write of allocation. Module level because a project
# is served by one process holding one connection; see allocate().
_ALLOCATION_LOCK = threading.Lock()

__all__ = [
    "Batch",
    "allocate",
    "batch_status",
    "current_batch",
    "release_all",
    "release_idle",
    "release_stale",
    "release_user",
    "sweep",
]


@dataclass(frozen=True)
class Batch:
    """One lease: the sources an inspector currently holds."""

    batch_id: str
    object_ids: tuple[str, ...]
    requested: int

    @property
    def size(self) -> int:
        return len(self.object_ids)

    @property
    def short(self) -> bool:
        """Whether the pool had less to give than was asked for."""
        return self.size < self.requested


# The candidate query. Kept as one statement against the attached index so the
# pool cannot be read in a state where another transaction has half-allocated.
_CANDIDATES = """
SELECT o.id AS object_id,
       o.order_index AS order_index,
       COALESCE(i.n_done, 0) AS n_done,
       (s.object_id IS NOT NULL) AS skipped_by_me
FROM idx.objects AS o
LEFT JOIN inspections  AS i ON i.object_id = o.id
LEFT JOIN assignments  AS a ON a.object_id = o.id
LEFT JOIN results      AS r ON r.object_id = o.id AND r.user_id = :user_id
LEFT JOIN skips        AS s ON s.object_id = o.id AND s.user_id = :user_id
WHERE COALESCE(i.n_done, 0) < :target
  AND a.object_id IS NULL
  AND r.object_id IS NULL
ORDER BY skipped_by_me ASC, n_done ASC, {tiebreak}
LIMIT :limit
"""


def _tiebreak(order: str) -> str:
    if order == "shuffle":
        # A stable per-user shuffle, done in SQL so it stays inside the one
        # statement: the object id salted with the user id.
        return "substr(o.id || :salt, -6) ASC, o.order_index ASC"
    return "o.order_index ASC"


def available(
    conn: sqlite3.Connection, user_id: int, config: ProjectConfig, limit: int = 1_000_000
) -> list[sqlite3.Row]:
    """Sources this inspector could be given right now, best first."""
    return list(
        conn.execute(
            _CANDIDATES.format(tiebreak=_tiebreak(config.assignment.order)),
            {
                "user_id": user_id,
                "target": config.assignment.inspections,
                "limit": limit,
                "salt": str(user_id),
            },
        )
    )


def pool_size(conn: sqlite3.Connection, user_id: int, config: ProjectConfig) -> int:
    """How many sources are available to this inspector."""
    return len(available(conn, user_id, config))


def allocate(
    conn: sqlite3.Connection, user_id: int, config: ProjectConfig, size: int
) -> Batch:
    """Lease up to ``size`` sources to an inspector, releasing any they still hold.

    Allocation is read-then-write — choose the best candidates, then claim them —
    so two inspectors clicking at the same moment must not both read the same
    free pool. Two things prevent that, and both are needed:

    * a process-wide lock, because every request in this server shares one
      SQLite connection, and ``BEGIN IMMEDIATE`` on a shared connection does not
      separate two threads at all — they land in the *same* transaction;
    * ``BEGIN IMMEDIATE`` on top, which is what separates two *processes*.

    The ``UNIQUE`` constraint on ``assignments.object_id`` is the backstop: if
    both of these were ever wrong, the second insert fails loudly rather than
    quietly handing one source to two people.

    Args:
        conn: The runtime database, with the index attached as ``idx``.
        user_id: Who is asking.
        config: The project, for the inspection target and the tie-break order.
        size: How many they asked for; clamped to ``[batch] max``.

    Returns:
        The :class:`Batch`. ``batch.short`` is True when the pool had less to
        give than was requested, which the caller should say plainly rather than
        let the inspector assume the campaign is finished.
    """
    requested = max(1, min(int(size), config.batch.max))
    batch_id = secrets.token_hex(8)
    now = utc_now()

    with _ALLOCATION_LOCK:
        rows = _claim(conn, user_id, config, requested, batch_id, now)

    return Batch(
        batch_id=batch_id,
        object_ids=tuple(str(row["object_id"]) for row in rows),
        requested=requested,
    )


def _claim(
    conn: sqlite3.Connection,
    user_id: int,
    config: ProjectConfig,
    requested: int,
    batch_id: str,
    now: str,
) -> list[sqlite3.Row]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        # Asking for a new batch abandons whatever is left of the old one, the
        # same as logging out would.
        conn.execute("DELETE FROM assignments WHERE user_id = ?", (user_id,))
        rows = available(conn, user_id, config, limit=requested)
        conn.executemany(
            "INSERT INTO assignments (object_id, user_id, order_index, batch_id, taken_ts) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (str(row["object_id"]), user_id, position, batch_id, now)
                for position, row in enumerate(rows)
            ],
        )
        conn.execute(
            "INSERT INTO cursor (user_id, order_index) VALUES (?, 0) "
            "ON CONFLICT (user_id) DO UPDATE SET order_index = 0",
            (user_id,),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return rows


def current_batch(conn: sqlite3.Connection, user_id: int) -> Batch | None:
    """The lease this inspector holds, or None if they hold nothing."""
    rows = list(
        conn.execute(
            "SELECT object_id, batch_id FROM assignments WHERE user_id = ? ORDER BY order_index",
            (user_id,),
        )
    )
    if not rows:
        return None
    return Batch(
        batch_id=str(rows[0]["batch_id"]),
        object_ids=tuple(str(row["object_id"]) for row in rows),
        requested=len(rows),
    )


def batch_status(conn: sqlite3.Connection, user_id: int) -> list[dict[str, Any]]:
    """Every source in this inspector's batch, with what they have done to it.

    ``status`` is one of ``inspected``, ``skipped`` or ``pending``. A source can
    carry both a judgement and a skip — the tool refuses that now, but records
    made before it did still exist — and in that case the judgement wins, because
    an answer is a stronger statement than a decision not to answer. ``skipped``
    stays in the row so the pane can be honest about it.
    """
    rows = conn.execute(
        "SELECT a.order_index, a.object_id, "
        "       r.ts AS recorded_ts, r.payload_json, "
        "       k.n AS skip_count, k.last_ts AS skipped_ts "
        "FROM assignments AS a "
        "LEFT JOIN results AS r ON r.object_id = a.object_id AND r.user_id = a.user_id "
        "LEFT JOIN skips   AS k ON k.object_id = a.object_id AND k.user_id = a.user_id "
        "WHERE a.user_id = ? ORDER BY a.order_index",
        (user_id,),
    )
    out = []
    for row in rows:
        inspected = row["recorded_ts"] is not None
        skipped = row["skip_count"] is not None
        out.append(
            {
                "order_index": int(row["order_index"]),
                "object_id": str(row["object_id"]),
                "status": "inspected" if inspected else "skipped" if skipped else "pending",
                "skipped": skipped,
                "ts": row["recorded_ts"] or row["skipped_ts"],
                "form": json.loads(row["payload_json"]) if row["payload_json"] else None,
            }
        )
    return out


def batch_progress(conn: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """How far through their current batch an inspector is."""
    row = conn.execute(
        "SELECT COUNT(*) AS total, "
        "       SUM(r.object_id IS NOT NULL) AS answered, "
        "       SUM(k.object_id IS NOT NULL AND r.object_id IS NULL) AS skipped "
        "FROM assignments AS a "
        "LEFT JOIN results AS r ON r.object_id = a.object_id AND r.user_id = a.user_id "
        "LEFT JOIN skips   AS k ON k.object_id = a.object_id AND k.user_id = a.user_id "
        "WHERE a.user_id = ?",
        (user_id,),
    ).fetchone()
    total = int(row["total"] or 0)
    answered = int(row["answered"] or 0)
    skipped = int(row["skipped"] or 0)
    return {
        "total": total,
        "answered": answered,
        "skipped": skipped,
        "remaining": total - answered - skipped,
        "finished": total > 0 and answered + skipped >= total,
    }


# --------------------------------------------------------------------------
# release
# --------------------------------------------------------------------------


def release_user(conn: sqlite3.Connection, user_id: int) -> int:
    """Return everything an inspector holds to the pool. Returns how many."""
    cursor = conn.execute("DELETE FROM assignments WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM cursor WHERE user_id = ?", (user_id,))
    conn.commit()
    return int(cursor.rowcount or 0)


def release_all(conn: sqlite3.Connection) -> int:
    """Clear every lease and session. Run at startup: nobody is logged in yet.

    A server restart is one of the ways a session ends, so its leases go back to
    the pool rather than being stranded behind a session that no longer exists.
    """
    cursor = conn.execute("DELETE FROM assignments")
    conn.execute("DELETE FROM cursor")
    conn.execute("DELETE FROM sessions")
    conn.commit()
    return int(cursor.rowcount or 0)


def release_stale(conn: sqlite3.Connection, grace_seconds: int) -> int:
    """Release leases whose holder has stopped saying they are there.

    An open page sends a heartbeat every few seconds. Closing the tab stops it —
    and so does quitting the browser, closing the laptop, losing the network, or
    the machine dying. A browser cannot reliably announce any of those, and the
    events that try (``pagehide``, ``beforeunload``) also fire on an ordinary
    reload, so acting on them would scatter a batch every time somebody pressed
    F5. Silence is the one signal that means the same thing in every case.

    The session is left alone: the inspector may well come back and is still
    signed in, they simply are not holding work in the meantime. Only
    :func:`release_idle` ends the session itself.

    A user with **no** session row is stale by definition — the ``MAX`` over an
    empty set is NULL, which ``COALESCE`` turns into a timestamp older than any
    cutoff. A user with two live sessions (two browsers) keeps their lease as
    long as *either* is still pinging.

    Args:
        conn: The runtime database.
        grace_seconds: How long silence is tolerated before the lease drops.

    Returns:
        How many sources went back to the pool.
    """
    cutoff = quiet_since(grace_seconds)
    stale = [
        int(row["user_id"])
        for row in conn.execute(
            "SELECT a.user_id AS user_id FROM assignments AS a "
            "LEFT JOIN sessions AS s ON s.user_id = a.user_id "
            "GROUP BY a.user_id HAVING MAX(COALESCE(s.last_seen_ts, '')) < ?",
            (cutoff,),
        )
    ]
    return _release_users(conn, stale)


def sweep(conn: sqlite3.Connection, config: ProjectConfig) -> int:
    """Both reclaim passes, in one call so a caller cannot forget one.

    Called wherever somebody is about to need work — a heartbeat, a sign-in, a
    request for a batch — rather than from a background timer. The moments that
    matter are exactly the moments somebody asks, and this needs no scheduler,
    no second thread and no second connection.
    """
    return release_stale(conn, config.batch.lease_grace_seconds) + release_idle(
        conn, config.batch.idle_minutes
    )


def release_idle(conn: sqlite3.Connection, idle_minutes: int) -> int:
    """End sessions that have gone quiet for a long time, releasing their leases.

    This is the slower, coarser pass: :func:`release_stale` has already taken the
    lease back within seconds, and this eventually ends the session too, so a
    machine left open on the login-adjacent page does not hold a signed-in
    session indefinitely.
    """
    cutoff = idle_since(idle_minutes)
    stale = [
        int(row["user_id"])
        for row in conn.execute("SELECT user_id FROM sessions WHERE last_seen_ts < ?", (cutoff,))
    ]
    if not stale:
        return 0
    conn.executemany("DELETE FROM sessions WHERE user_id = ?", [(uid,) for uid in stale])
    return _release_users(conn, stale)


def _release_users(conn: sqlite3.Connection, user_ids: list[int]) -> int:
    """Drop the leases and cursors of several users at once."""
    if not user_ids:
        conn.commit()
        return 0
    placeholders = ",".join("?" * len(user_ids))
    cursor = conn.execute(
        f"DELETE FROM assignments WHERE user_id IN ({placeholders})", user_ids
    )
    conn.execute(f"DELETE FROM cursor WHERE user_id IN ({placeholders})", user_ids)
    conn.commit()
    return int(cursor.rowcount or 0)
