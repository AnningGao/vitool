"""A sliding-window failure counter, used to slow down password guessing.

The login form is the one place a stranger can spend the server's effort without
an account, and it is expensive on purpose: argon2 is configured to take about
70 ms and 64 MiB per attempt, which is what makes a stolen password hash costly
to crack. Left unbounded that same cost is a weapon — enough simultaneous
attempts and the machine runs out of memory — and the door is open to unlimited
guessing besides.

So the counter here is doing two jobs at once:

* **Guess prevention.** Five wrong passwords from one address buys a minute of
  refusal, which turns an unlimited guessing rate into about five a minute.
* **Denial-of-service prevention.** A refusal is decided *before* any hashing
  happens, so a blocked attempt costs a dictionary lookup rather than 64 MiB.
  This half only works if the caller checks first; see :mod:`vi.api.session`.

Deliberately keyed on the client address alone, not on the account name. Locking
an *account* after N failures sounds stricter and is worse: anyone who knows an
inspector's name could lock them out at will, which trades a hard attack for an
easy one. Bounding the rate per source, and choosing passwords that survive a
few guesses a minute, is the better pair.

State is in memory, so a restart forgives everybody. That is acceptable: a
restart is rare, operator-initiated, and already disruptive enough to notice.
"""

from __future__ import annotations

import threading
import time
from collections import deque

__all__ = ["RateLimiter"]


class RateLimiter:
    """Counts recent failures per key and reports how long a key is refused.

    Thread-safe: FastAPI runs synchronous endpoints in a thread pool, so several
    login attempts really do arrive at once — which is the case this exists for.
    """

    def __init__(self, max_attempts: int, window_seconds: float) -> None:
        """
        Args:
            max_attempts: Failures tolerated inside the window before refusing.
            window_seconds: How long a failure is remembered.
        """
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str, now: float | None = None) -> float:
        """Seconds until this key may try again; ``0`` if it may try now.

        Args:
            key: Usually a client address.
            now: Injectable clock, so tests need not sleep out a window.
        """
        moment = time.monotonic() if now is None else now
        with self._lock:
            recent = self._recent(key, moment)
            if len(recent) < self.max_attempts:
                return 0.0
            # The window slides, so the block lifts when the oldest failure
            # still counted falls out of it — not a fixed period from the last.
            return max(0.0, self.window_seconds - (moment - recent[0]))

    def record_failure(self, key: str, now: float | None = None) -> None:
        """Note one failed attempt."""
        moment = time.monotonic() if now is None else now
        with self._lock:
            self._recent(key, moment).append(moment)
            self._evict(moment)

    def reset(self, key: str) -> None:
        """Forget a key's failures. Called when it finally succeeds."""
        with self._lock:
            self._failures.pop(key, None)

    def _recent(self, key: str, now: float) -> deque[float]:
        """This key's failures still inside the window, pruned in place."""
        recent = self._failures.setdefault(key, deque())
        cutoff = now - self.window_seconds
        while recent and recent[0] <= cutoff:
            recent.popleft()
        return recent

    def _evict(self, now: float) -> None:
        """Drop keys with nothing left in the window.

        Without this the dictionary is itself an attack: one entry per source
        address, and an attacker chooses how many addresses to use. Called on
        the write path only, and only once the table is big enough to be worth
        walking.
        """
        if len(self._failures) < 1024:
            return
        cutoff = now - self.window_seconds
        for key in [k for k, times in self._failures.items() if not times or times[-1] <= cutoff]:
            del self._failures[key]
