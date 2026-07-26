"""Passwords, sessions and the cookie.

The tool is reachable from the public internet, and the thing behind it is
irreplaceable human labour, so a few properties are worth being deliberate
about:

* Passwords are hashed with argon2 and never stored or logged in the clear.
  A password *hash* does go into the event log, because otherwise ``vi rebuild``
  would silently lose every account.
* Session tokens are random and stored **hashed**. Reading ``vi.sqlite`` — from
  a backup, a stray copy, a support dump — hands out no live sessions.
* Sessions are never written to the event log. They are secrets, and they are
  disposable: a restart clears them, which is the same event that releases
  everyone's leases.
* A wrong password and an unknown account are indistinguishable, in both message
  and timing. Otherwise the login form enumerates who works on the project.
"""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

if TYPE_CHECKING:
    from vi.store import User

__all__ = [
    "COOKIE_NAME",
    "AuthError",
    "Session",
    "create_session",
    "delete_session",
    "effective_scheme",
    "hash_password",
    "is_loopback",
    "is_secure_request",
    "lookup_session",
    "quiet_since",
    "verify_password",
]

COOKIE_NAME = "vi_session"

_hasher = PasswordHasher()

# Verified against a throwaway hash when the account does not exist, so a
# missing user costs the same time as a wrong password.
_DUMMY_HASH = _hasher.hash("not-a-real-password")


class AuthError(RuntimeError):
    """Raised when a credential or session is not acceptable."""


@dataclass(frozen=True)
class Session:
    """A live session, as resolved from a cookie."""

    user_id: int
    token_hash: str
    expires_ts: str


def hash_password(password: str) -> str:
    """Hash a password with argon2.

    Args:
        password: The plain-text password. Never stored or logged.

    Returns:
        The encoded hash, safe to put in the event log.

    Raises:
        AuthError: If the password is empty.
    """
    if not password:
        raise AuthError("password must not be empty")
    return _hasher.hash(password)


def verify_password(password: str, encoded: str) -> bool:
    """Check a password against a stored hash.

    An account with an empty hash — the implicit ``local`` account of a
    ``--no-auth`` project — can never be logged into. That is deliberate: an
    account nobody set a password for should not be reachable over the network.

    Args:
        password: What was typed.
        encoded: The stored hash, or ``""`` for an account with no password.

    Returns:
        Whether they match. Always does the same work either way.
    """
    try:
        _hasher.verify(encoded or _DUMMY_HASH, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    return bool(encoded)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int, *, days: int) -> str:
    """Start a session and return the token to put in the cookie.

    Only the hash is stored, so this is the one and only moment the token
    exists in a readable form.
    """
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, created_ts, last_seen_ts, expires_ts) "
        "VALUES (?, ?, ?, ?, ?)",
        (
            _token_hash(token),
            user_id,
            now.isoformat(timespec="seconds"),
            now.isoformat(timespec="seconds"),
            (now + timedelta(days=days)).isoformat(timespec="seconds"),
        ),
    )
    conn.commit()
    return token


def lookup_session(conn: sqlite3.Connection, token: str) -> Session | None:
    """Resolve a cookie value to a live session, refreshing its last-seen time.

    An expired session is deleted rather than merely ignored, so the table does
    not accumulate and so the idle sweep sees an accurate picture of who is
    actually working.

    Returns:
        The :class:`Session`, or None if the token is unknown or expired.
    """
    row = conn.execute(
        "SELECT * FROM sessions WHERE token_hash = ?", (_token_hash(token),)
    ).fetchone()
    if row is None:
        return None
    now = datetime.now(UTC)
    if row["expires_ts"] <= now.isoformat(timespec="seconds"):
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
        conn.commit()
        return None
    conn.execute(
        "UPDATE sessions SET last_seen_ts = ? WHERE token_hash = ?",
        (now.isoformat(timespec="seconds"), row["token_hash"]),
    )
    conn.commit()
    return Session(
        user_id=int(row["user_id"]),
        token_hash=str(row["token_hash"]),
        expires_ts=str(row["expires_ts"]),
    )


def delete_session(conn: sqlite3.Connection, token: str) -> int | None:
    """End one session. Returns the user it belonged to, if any."""
    row = conn.execute(
        "SELECT user_id FROM sessions WHERE token_hash = ?", (_token_hash(token),)
    ).fetchone()
    if row is None:
        return None
    conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))
    conn.commit()
    return int(row["user_id"])


def quiet_since(seconds: int) -> str:
    """The timestamp ``seconds`` ago, in the format ``sessions`` stores.

    Both staleness checks compare against ``last_seen_ts`` as a string, which is
    only sound because every timestamp written here is UTC at second resolution:
    same length, same offset, so lexicographic order is chronological order.
    """
    return (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


def idle_since(minutes: int) -> str:
    """The cutoff timestamp for sessions that have gone quiet."""
    return quiet_since(minutes * 60)


def effective_scheme(scheme: str, forwarded_proto: str | None) -> str:
    """The scheme the *browser* used, which behind a proxy is not the one we saw.

    Phase 4 puts Caddy in front and terminates TLS there, so the application
    sees plain HTTP while the browser is on HTTPS. ``X-Forwarded-Proto`` is how
    the proxy says so.
    """
    if forwarded_proto:
        return forwarded_proto.split(",")[0].strip().lower()
    return scheme


def is_secure_request(scheme: str, forwarded_proto: str | None = None) -> bool:
    """Whether the session cookie should carry the ``Secure`` flag.

    Exactly "is the browser on HTTPS". Setting ``Secure`` on a plaintext
    connection does not make it safer — the browser simply discards the cookie,
    and login fails with no visible reason. A plaintext deployment is a
    misconfiguration to fix at the proxy, not something to express by breaking
    the session.
    """
    return effective_scheme(scheme, forwarded_proto) == "https"


def is_loopback(host: str) -> bool:
    """Whether a host header names this machine. Used to bound ``--no-auth``."""
    hostname = host.split(":")[0]
    if hostname in ("localhost", "testserver", ""):
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def require_manager(user: User) -> None:
    """Raise unless this user may see or change other people's records.

    Args:
        user: The acting user.

    Raises:
        AuthError: If they are not a manager.
    """
    if user.role != "manager":
        raise AuthError("this action requires the manager role")
