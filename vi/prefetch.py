"""Rendering the objects an inspector is about to reach.

The prefetch buffer is a **pure cache**. It holds no state of record, it is
never consulted to decide what to show, and dropping it changes nothing the
system knows — the event log and the cursor are the only sources of truth
(``demand.md`` §8). That is what makes a refill racing a backward navigation
harmless: the worst outcome is wasted work.

The jobs go onto the same single plugin worker thread as everything else, so
prefetch introduces no concurrency of its own (``docs/adr/0002``). A prefetch
queued behind a user's own request cannot delay it for long: each job is a few
milliseconds, and the results land in the runtime's existing payload LRU.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from vi import assign
from vi.plugin import ProjectRuntime

__all__ = ["Prefetcher"]

log = logging.getLogger("vi.prefetch")


class Prefetcher:
    """Warms the payload cache ahead of a user's cursor."""

    def __init__(self, runtime: ProjectRuntime, depth: int = 5) -> None:
        self.runtime = runtime
        self.depth = depth
        self._inflight: set[str] = set()

    def schedule(self, conn: sqlite3.Connection, user_id: int, order_index: int) -> list[str]:
        """Queue renders for the next ``depth`` objects after ``order_index``.

        Returns the object ids queued, for tests and logging. Never raises: a
        prefetch failure is invisible to the inspector by design, since the
        object will simply be rendered again when they arrive at it.
        """
        queued: list[str] = []
        for step in range(1, self.depth + 1):
            object_id = assign.object_at(conn, user_id, order_index + step)
            if object_id is None:
                break
            if object_id in self._inflight:
                continue
            self._inflight.add(object_id)
            queued.append(object_id)
            future = self.runtime.submit(object_id)
            future.add_done_callback(self._make_done_callback(object_id))
        return queued

    def _make_done_callback(self, object_id: str) -> Callable[[Future[Any]], None]:
        def done(_future: Future[Any]) -> None:
            self._inflight.discard(object_id)

        return done
