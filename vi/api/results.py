"""Navigation and the annotation record.

Every form value is validated here against the project's own form definition
before it reaches the log. The browser already checks the same things, but a
client bug or a hand-made request must not be able to put an unvalidated string
into a permanent record — the browser is a convenience, not a gatekeeper.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from vi import assign
from vi.api.deps import current_user, get_store
from vi.config import FormField
from vi.plugin import ProjectRuntime
from vi.prefetch import Prefetcher
from vi.store import RecordError, User

router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])

# A module-level singleton rather than a call in the parameter default: FastAPI
# needs the marker object to treat the parameter as the whole request body.
BODY = Body(...)


_store = get_store
_user = current_user


def _prefetch(request: Request, user: User, order_index: int) -> None:
    prefetcher: Prefetcher = request.app.state.prefetcher
    prefetcher.schedule(request.app.state.store.conn, user.id, order_index)


def _position(request: Request, user: User, order_index: int) -> dict[str, Any]:
    store = _store(request)
    payload = store.position(user, order_index)
    _prefetch(request, user, order_index)
    return payload


# --------------------------------------------------------------------------
# navigation
# --------------------------------------------------------------------------


@router.get("/resume")
def resume(request: Request) -> dict[str, Any]:
    """Where this user left off, and what is there."""
    user = _user(request)
    store = _store(request)
    return _position(request, user, store.cursor(user))


@router.get("/next")
def next_object(request: Request) -> dict[str, Any]:
    """Advance the cursor by one and return the new position."""
    return _step(request, +1)


@router.get("/prev")
def prev_object(request: Request) -> dict[str, Any]:
    """Rewind the cursor by one and return the new position."""
    return _step(request, -1)


@router.get("/goto/{order_index}")
def goto(order_index: int, request: Request) -> dict[str, Any]:
    """Jump the cursor to a position, clamped to the assignment."""
    user = _user(request)
    store = _store(request)
    return _position(request, user, store.record_cursor(user, order_index))


@router.get("/goto-id/{object_id}")
def goto_id(object_id: str, request: Request) -> dict[str, Any]:
    """Jump to a source by the identifier an inspector typed.

    Separate from :func:`goto` because the two take different things that both
    look like numbers. A position is an offset **into this inspector's batch**;
    an object id is a campaign-wide name. Passing one where the other is
    expected lands somewhere plausible and wrong, which is precisely the bug
    this endpoint replaces.

    Raises:
        HTTPException: 404 if this inspector is not holding that source — the
            ordinary case, since a batch is a small part of a campaign, and
            worth saying rather than silently doing nothing.
    """
    user = _user(request)
    store = _store(request)
    position = assign.position_of(store.conn, user.id, object_id)
    if position is None:
        raise HTTPException(
            status_code=404,
            detail=f"{object_id} is not in your current batch",
        )
    return _position(request, user, store.record_cursor(user, position))


def _step(request: Request, delta: int) -> dict[str, Any]:
    user = _user(request)
    store = _store(request)
    return _position(request, user, store.record_cursor(user, store.cursor(user) + delta))


# --------------------------------------------------------------------------
# the record
# --------------------------------------------------------------------------


def _is_blank(value: Any) -> bool:
    """Whether a coerced value counts as unanswered.

    ``0`` and ``False`` are answers, not absences — a redshift of zero is a
    measurement and an unticked box is a decision — so only ``None`` and empty
    text qualify. A radio never reaches this: :func:`_coerce` already refuses
    anything that is not one of its options, and ``None`` is not.
    """
    return value is None or (isinstance(value, str) and not value.strip())


def _coerce(field: FormField, value: Any) -> Any:
    """Validate one submitted value against its field definition."""
    where = f"field {field.name!r}"
    if field.type == "radio":
        if value not in field.options:
            raise HTTPException(
                status_code=422,
                detail=f"{where}: {value!r} is not one of {', '.join(field.options)}",
            )
        return value
    if field.type == "number":
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail=f"{where}: {value!r} is not a number"
            ) from exc
    if field.type == "checkbox":
        if not isinstance(value, bool):
            raise HTTPException(status_code=422, detail=f"{where}: expected true or false")
        return value
    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail=f"{where}: expected text")
    return value


def _validate_form(request: Request, submitted: dict[str, Any]) -> dict[str, Any]:
    fields = {field.name: field for field in _store(request).config.form}
    unknown = set(submitted) - set(fields)
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"unknown form field(s): {', '.join(sorted(unknown))}",
        )
    missing = [name for name in fields if name not in submitted]
    if missing:
        raise HTTPException(
            status_code=422, detail=f"missing form field(s): {', '.join(missing)}"
        )
    values = {name: _coerce(fields[name], submitted[name]) for name in fields}

    # A key being present is not the same as it being answered: a radio nobody
    # chose arrives as null. The browser refuses to submit those, but the browser
    # is a convenience and not the gatekeeper — the record is what has to be
    # trustworthy, and this is the same predicate auto-advance waits on.
    unanswered = [
        name for name, field in fields.items() if field.required and _is_blank(values[name])
    ]
    if unanswered:
        raise HTTPException(
            status_code=422, detail=f"unanswered required field(s): {', '.join(unanswered)}"
        )
    return values


@router.post("/result")
async def post_result(request: Request, body: dict[str, Any] = BODY) -> dict[str, Any]:
    """Record a judgement, a skip, or an undo, then report the new position.

    ``kind``:

    * ``submit`` — a judgement. Advances the cursor.
    * ``skip`` — deliberately no judgement. Advances the cursor; does not count
      towards the object's inspections.
    * ``revert`` — undo this user's own record. Does *not* move the cursor: you
      undid the object in front of you, and that is where you should stay.

    A ``submit`` for an object this user has already recorded is refused with
    **409** unless ``revise`` is true, so a re-submission is always a deliberate
    act rather than a double-tap.
    """
    user = _user(request)
    store = _store(request)
    runtime: ProjectRuntime = request.app.state.runtime

    kind = str(body.get("kind", "submit"))
    if kind not in ("submit", "skip", "revert"):
        raise HTTPException(status_code=422, detail=f"unknown kind {kind!r}")

    object_id = body.get("object_id")
    if not isinstance(object_id, str) or not object_id:
        raise HTTPException(status_code=422, detail="object_id is required")

    try:
        # Checked before anything else: an object that is not on this user's
        # list can never be recorded, so rendering it would be wasted work and
        # the error would describe the wrong problem.
        store.require_assigned(user, object_id)

        if kind == "revert":
            store.record_revert(user, object_id)
            return _position(request, user, store.cursor(user))

        if kind == "skip":
            # A skip says "I am not answering this", which cannot be true of a
            # source this inspector has already answered. The page hides the
            # button in that case; this is the guard that makes it impossible
            # rather than merely unlikely, because a stale page or a hand-made
            # request would otherwise put a contradictory event in the log.
            if store.result(user, object_id) is not None:
                raise HTTPException(
                    status_code=409,
                    detail="this object is already recorded; undo it first if you "
                    "meant to withdraw the answer",
                )
            store.record_skip(user, object_id, str(body.get("reason", "")))
        else:
            existing = store.result(user, object_id)
            if existing is not None and not body.get("revise"):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "message": "this object is already recorded; resubmit with revise",
                        "recorded": {
                            "ts": existing.ts,
                            "event_id": existing.event_id,
                            "form": existing.payload,
                        },
                    },
                )
            rendered = await runtime.render(object_id)
            if not rendered.ok:
                # §11: a plugin failure must never advance the cursor, and an
                # object nobody could see must never acquire a judgement.
                raise HTTPException(
                    status_code=422,
                    detail="this object failed to render; it cannot be annotated",
                )
            store.record_submit(user, object_id, _validate_form(request, body.get("form", {})))
    except RecordError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return _position(request, user, store.record_cursor(user, store.cursor(user) + 1))
