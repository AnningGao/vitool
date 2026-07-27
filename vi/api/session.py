"""Logging in and out, and taking a batch of work."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from vi import batch
from vi.api.deps import current_user, get_store
from vi.auth import (
    COOKIE_NAME,
    client_address,
    create_session,
    delete_session,
    is_secure_request,
)
from vi.auth import verify_password as check_password
from vi.ratelimit import RateLimiter

router = APIRouter(prefix="/api")

BODY = Body(...)

# Paid on every failed login so that a wrong password and an unknown account
# take the same time as well as returning the same message.
_FAILURE_DELAY_S = 0.25


def _caller(request: Request) -> str:
    """Who to hold responsible for a sign-in attempt."""
    return client_address(
        request.client.host if request.client else None,
        request.headers.get("x-forwarded-for"),
    )


def _sweep(request: Request) -> int:
    """Reclaim leases from inspectors who have gone quiet.

    Run wherever somebody is about to need work rather than on a timer.

    Skipped entirely under ``--no-auth``: that mode has no sessions at all, so
    every lease would look abandoned and the single local inspector would have
    their batch taken away from under them on their own first heartbeat.
    """
    if not request.app.state.auth_required:
        return 0
    store = get_store(request)
    return batch.sweep(store.conn, store.config)


@router.get("/batch-defaults")
def batch_defaults(request: Request) -> dict[str, Any]:
    """Batch policy for the sign-in form.

    The one endpoint besides ``/api/login`` that needs no session: the login
    page has to know what to pre-fill before anybody has signed in. It exposes
    only the project's name and its batch bounds — nothing about the data or
    who works on it.
    """
    store = get_store(request)
    return {
        "project": store.config.name,
        "size": store.config.batch.size,
        "max": store.config.batch.max,
    }


@router.post("/login")
def login(request: Request, response: Response, body: dict[str, Any] = BODY) -> dict[str, Any]:
    """Verify a password, start a session, and hand out the first batch.

    An unknown account and a wrong password are deliberately indistinguishable:
    same message, same timing. Otherwise the form tells anyone who asks who
    works on this project.
    """
    store = get_store(request)
    name = str(body.get("name", "")).strip()
    password = str(body.get("password", ""))

    # Before anything expensive. A refused attempt must cost a dictionary
    # lookup, not the 64 MiB and 70 ms that verifying a password costs — that
    # asymmetry is what stops the login form being a way to kill the server.
    limiter: RateLimiter = request.app.state.login_limiter
    caller = _caller(request)
    wait = limiter.retry_after(caller)
    if wait > 0:
        raise HTTPException(
            status_code=429,
            detail="too many sign-in attempts; wait a minute and try again",
            headers={"Retry-After": str(max(1, int(wait + 0.5)))},
        )

    if not check_password(password, store.password_hash(name)):
        limiter.record_failure(caller)
        time.sleep(_FAILURE_DELAY_S)
        raise HTTPException(status_code=401, detail="incorrect username or password")
    # Only a completed sign-in clears the count, so a correct password guessed
    # during a block does not lift it: the block is on the *address*, and an
    # attacker holding one is exactly who must not be let through.
    limiter.reset(caller)

    user = store.user(name)
    # Before allocating, not after: sources abandoned by whoever left last
    # should be available to whoever is arriving now.
    _sweep(request)
    token = create_session(store.conn, user.id, days=store.config.auth.session_days)
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="lax",
        secure=is_secure_request(
            request.url.scheme, request.headers.get("x-forwarded-proto")
        ),
        path="/",
        max_age=store.config.auth.session_days * 24 * 3600,
    )

    size = int(body.get("batch_size") or store.config.batch.size)
    taken = batch.allocate(store.conn, user.id, store.config, size)
    return {
        "user": {"name": user.name, "role": user.role},
        "batch": _batch_payload(taken),
    }


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, Any]:
    """End the session and return the unfinished batch to the pool."""
    store = get_store(request)
    token = request.cookies.get(COOKIE_NAME)
    released = 0
    if token:
        user_id = delete_session(store.conn, token)
        if user_id is not None:
            released = batch.release_user(store.conn, user_id)
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"released": released}


@router.post("/ping")
def ping(request: Request) -> dict[str, Any]:
    """The open page saying it is still there, and the reclaim pass it triggers.

    Resolving the session refreshes its ``last_seen_ts`` *before* the sweep runs,
    so a page can never sweep away its own lease no matter how the grace window
    is set.

    Returns:
        ``holding`` — whether this inspector still has a lease. A page that
        believed it had one and is told otherwise was asleep past the grace
        window, and needs to say so rather than let its inspector annotate a
        source that now belongs to somebody else.
    """
    user = current_user(request)
    store = get_store(request)
    released = _sweep(request)
    return {
        "holding": batch.current_batch(store.conn, user.id) is not None,
        "released": released,
    }


@router.get("/me")
def me(request: Request) -> dict[str, Any]:
    """Who this session belongs to, and what they are holding."""
    user = current_user(request)
    store = get_store(request)
    held = batch.current_batch(store.conn, user.id)
    return {
        "name": user.name,
        "role": user.role,
        "batch": _batch_payload(held) if held else None,
        "progress": batch.batch_progress(store.conn, user.id),
        "pool": batch.pool_size(store.conn, user.id, store.config),
        "batch_defaults": {
            "size": store.config.batch.size,
            "max": store.config.batch.max,
        },
    }


@router.get("/batch")
def batch_overview(request: Request) -> dict[str, Any]:
    """Every source in the current batch and what this inspector has done to it.

    The catalog columns come along so the pane can be scanned for the object you
    half-remember, rather than only by identifier.
    """
    user = current_user(request)
    store = get_store(request)
    rows = batch.batch_status(store.conn, user.id)
    for row in rows:
        try:
            row["meta"] = store.index.lookup(row["object_id"]).meta
        except KeyError:  # re-indexed away while leased
            row["meta"] = {}
    return {
        "objects": rows,
        "progress": batch.batch_progress(store.conn, user.id),
        "cursor": store.cursor(user),
    }


@router.post("/batch")
def take_batch(request: Request, body: dict[str, Any] = BODY) -> dict[str, Any]:
    """Take a new batch, abandoning whatever is left of the current one.

    Abandoning is the same act as logging out: the remainder goes back to the
    pool for somebody else. The browser warns before calling this with a batch
    still unfinished.
    """
    user = current_user(request)
    store = get_store(request)
    _sweep(request)
    size = int(body.get("size") or store.config.batch.size)
    taken = batch.allocate(store.conn, user.id, store.config, size)
    return _batch_payload(taken)


def _batch_payload(taken: batch.Batch) -> dict[str, Any]:
    return {
        "id": taken.batch_id,
        "size": taken.size,
        "requested": taken.requested,
        # True when the pool had less to give than was asked for. Worth saying
        # out loud: otherwise a short batch reads as "the campaign is finished".
        "short": taken.short,
        "objects": list(taken.object_ids),
    }
