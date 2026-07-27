"""The login rate limiter: its counting, and its two jobs at the API level.

The limiter exists to make password guessing slow and to stop a stranger
spending the server's memory on argon2. The second job is the subtle one — it
only works if the refusal happens *before* any hashing — so it is tested by
observing that no verification was attempted, not by timing anything.

The clock is injected throughout. A test that sleeps out a sixty-second window
is a test nobody runs.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.auth import client_address
from vi.ratelimit import RateLimiter

from .conftest import DEFAULT_TOML, ProjectFactory, make_users

# --------------------------------------------------------------------------
# counting
# --------------------------------------------------------------------------


def test_failures_are_tolerated_up_to_the_limit() -> None:
    limiter = RateLimiter(max_attempts=3, window_seconds=60)
    for i in range(3):
        assert limiter.retry_after("a", now=i) == 0, "still under the limit"
        limiter.record_failure("a", now=i)
    assert limiter.retry_after("a", now=3) > 0, "the fourth attempt is refused"


def test_the_block_lifts_as_the_window_slides() -> None:
    limiter = RateLimiter(max_attempts=3, window_seconds=60)
    for i in range(3):
        limiter.record_failure("a", now=i)

    # Blocked until the oldest of the three falls out of the window, which is
    # 60s after *it* happened, not 60s after the last one.
    assert limiter.retry_after("a", now=10) == pytest.approx(50)
    assert limiter.retry_after("a", now=59) == pytest.approx(1)
    assert limiter.retry_after("a", now=61) == 0


def test_old_failures_stop_counting() -> None:
    """Five wrong passwords a week apart is somebody forgetting, not an attack."""
    limiter = RateLimiter(max_attempts=3, window_seconds=60)
    for minute in range(10):
        assert limiter.retry_after("a", now=minute * 120) == 0
        limiter.record_failure("a", now=minute * 120)


def test_success_forgives() -> None:
    limiter = RateLimiter(max_attempts=3, window_seconds=60)
    for i in range(3):
        limiter.record_failure("a", now=i)
    assert limiter.retry_after("a", now=3) > 0
    limiter.reset("a")
    assert limiter.retry_after("a", now=3) == 0


def test_one_client_cannot_lock_out_another() -> None:
    limiter = RateLimiter(max_attempts=2, window_seconds=60)
    for i in range(5):
        limiter.record_failure("attacker", now=i)
    assert limiter.retry_after("attacker", now=5) > 0
    assert limiter.retry_after("innocent", now=5) == 0


def test_the_table_does_not_grow_without_bound() -> None:
    """The limiter's own memory must not become the attack.

    One entry per source address, with the attacker choosing how many addresses
    to use, is a slow leak dressed up as a defence.
    """
    limiter = RateLimiter(max_attempts=3, window_seconds=60)
    for i in range(5000):
        limiter.record_failure(f"host-{i}", now=i)
    # Everything older than the window is gone; only recent keys are held.
    assert len(limiter._failures) < 2000, len(limiter._failures)
    assert limiter.retry_after("host-4999", now=5000) == 0


# --------------------------------------------------------------------------
# which client an attempt is charged to
# --------------------------------------------------------------------------


def test_the_peer_is_used_when_there_is_no_proxy() -> None:
    assert client_address("203.0.113.9", None) == "203.0.113.9"


def test_a_proxy_header_names_the_real_client() -> None:
    """Behind Caddy every request comes from 127.0.0.1. Limiting on that would
    treat the whole internet as one client and lock everyone out at once."""
    assert client_address("127.0.0.1", "203.0.113.9") == "203.0.113.9"


def test_a_forged_hop_cannot_hide_the_real_client() -> None:
    """A proxy appends the peer it saw, so anything the client invented sits to
    the left of the single entry the proxy vouches for. Taking the last is what
    stops an attacker choosing a fresh identity for every guess."""
    assert client_address("127.0.0.1", "1.2.3.4, 5.6.7.8, 203.0.113.9") == "203.0.113.9"


def test_the_header_is_ignored_from_a_stranger() -> None:
    """Only our own proxy speaks for the client. A request arriving directly
    from elsewhere can claim anything, and believing it would make the limiter
    trivially bypassable."""
    assert client_address("203.0.113.9", "10.0.0.1") == "203.0.113.9"


def test_there_is_always_a_key() -> None:
    assert client_address(None, None) == "unknown"


# --------------------------------------------------------------------------
# at the API
# --------------------------------------------------------------------------


TOML = DEFAULT_TOML + "\n[auth]\nlogin_attempts = 3\nlogin_window_seconds = 60\n"


@pytest.fixture
def app(make_project: ProjectFactory, demo_fits: object):  # type: ignore[no-untyped-def]
    config = make_project(toml=TOML.format(name="t", data_path=demo_fits, extra_data=""))
    make_users(config, ("ana", "inspector"))
    application = create_app(config.root, auth_required=True)
    try:
        yield application
    finally:
        application.state.store.close()
        application.state.runtime.close()


def attempt(client: TestClient, password: str, ip: str = "203.0.113.9") -> Any:
    return client.post(
        "/api/login",
        json={"name": "ana", "password": password, "batch_size": 2},
        headers={"x-forwarded-for": ip},
    )


def rewind(app: Any, seconds: float) -> None:
    """Backdate every recorded failure, as though time had passed."""
    limiter: RateLimiter = app.state.login_limiter
    for times in limiter._failures.values():
        for i, moment in enumerate(times):
            times[i] = moment - seconds


def test_guessing_is_refused_after_a_few_tries(app) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(app)
    for _ in range(3):
        assert attempt(client, "wrong").status_code == 401
    blocked = attempt(client, "wrong")
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_a_block_costs_the_server_nothing(app, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The point of checking the limiter first.

    Verifying a password needs 64 MiB and about 70 ms — deliberately, so that a
    stolen hash is expensive to crack. If a refused attempt still paid that,
    the login form would remain a way to exhaust the machine's memory no matter
    how strict the limit was.
    """
    client = TestClient(app)
    for _ in range(3):
        attempt(client, "wrong")

    import vi.api.session as session_module

    calls = []
    real = session_module.check_password
    monkeypatch.setattr(
        session_module, "check_password", lambda *a: calls.append(a) or real(*a)
    )

    assert attempt(client, "wrong").status_code == 429
    assert calls == [], "a blocked attempt must not reach the password hasher"


def test_the_right_password_does_not_lift_a_block(app) -> None:  # type: ignore[no-untyped-def]
    """The block is on the address, and an attacker holding it is exactly who
    must not be let through for finally guessing correctly."""
    client = TestClient(app)
    for _ in range(3):
        attempt(client, "wrong")
    assert attempt(client, "ana").status_code == 429


def test_the_block_expires(app) -> None:  # type: ignore[no-untyped-def]
    client = TestClient(app)
    for _ in range(3):
        attempt(client, "wrong")
    assert attempt(client, "ana").status_code == 429

    rewind(app, 61)
    assert attempt(client, "ana").status_code == 200


def test_signing_in_clears_the_count(app) -> None:  # type: ignore[no-untyped-def]
    """Two typos then success must not leave someone one mistake from a lockout."""
    client = TestClient(app)
    attempt(client, "wrong")
    attempt(client, "wrong")
    assert attempt(client, "ana").status_code == 200

    client.post("/api/logout")
    for _ in range(3):
        assert attempt(client, "wrong").status_code == 401, "the count restarted"


def test_one_inspector_guessing_does_not_lock_out_the_others(app) -> None:  # type: ignore[no-untyped-def]
    """Rate limiting must not become a way to deny service to colleagues.

    This is why the count is kept per address and not per account name: anyone
    who knew an inspector's name could otherwise lock them out at will.
    """
    client = TestClient(app)
    for _ in range(4):
        attempt(client, "wrong", ip="198.51.100.1")
    assert attempt(client, "wrong", ip="198.51.100.1").status_code == 429
    assert attempt(client, "ana", ip="203.0.113.9").status_code == 200


def test_the_limit_says_nothing_about_the_account(app) -> None:  # type: ignore[no-untyped-def]
    """Account enumeration must not creep back in through the new path: a
    blocked unknown user and a blocked real one look identical."""
    client = TestClient(app)
    for _ in range(3):
        attempt(client, "wrong")
    real = attempt(client, "wrong")
    ghost = client.post(
        "/api/login",
        json={"name": "nobody", "password": "x", "batch_size": 2},
        headers={"x-forwarded-for": "203.0.113.9"},
    )
    assert real.status_code == ghost.status_code == 429
    assert real.json() == ghost.json()
