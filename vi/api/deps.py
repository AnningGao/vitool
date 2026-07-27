"""Resolving a request to the person making it.

Every endpoint but ``/api/login`` goes through :func:`current_user`. There is
one escape hatch — ``vitool serve --no-auth``, which acts as the implicit ``local``
account for local single-user work and refuses to bind to anything but a
loopback address (see :func:`vi.cli`).
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from vi.auth import COOKIE_NAME, lookup_session
from vi.store import RecordError, RuntimeStore, User

__all__ = ["current_manager", "current_user", "get_store"]


def get_store(request: Request) -> RuntimeStore:
    store: RuntimeStore = request.app.state.store
    return store


def current_user(request: Request) -> User:
    """The logged-in user, or 401.

    Raises:
        HTTPException: 401 when there is no valid session.
    """
    store = get_store(request)
    if not request.app.state.auth_required:
        return store.user(request.app.state.local_user)

    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=401, detail="not signed in")
    session = lookup_session(store.conn, token)
    if session is None:
        raise HTTPException(status_code=401, detail="session expired")
    try:
        return store.user_by_id(session.user_id)
    except RecordError as exc:  # the account was removed under a live session
        raise HTTPException(status_code=401, detail=str(exc)) from exc


def current_manager(request: Request) -> User:
    """The logged-in user, who must be a manager.

    Raises:
        HTTPException: 401 when not signed in, 403 when signed in as an
            inspector. The two are kept distinct because they need different
            responses from the browser: log in, versus you cannot do this.
    """
    user = current_user(request)
    if user.role != "manager":
        raise HTTPException(status_code=403, detail="this view is for managers")
    return user
