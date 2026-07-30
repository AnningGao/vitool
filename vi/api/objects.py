"""Object endpoints.

Note what is *not* here: nothing accepts a wavelength, a zoom range, or a line
position.  Zoom and vertical-line dragging are pure view-state operations that
the browser performs on data it already holds.  An endpoint that recomputed a
plot in response to a UI gesture would mean the architecture had been
misunderstood — see ``docs/adr/0001-client-owned-view-state.md``.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from vi.api.deps import current_user
from vi.plugin import ProjectRuntime

# §9: everything but /api/login requires a session. Declaring it on the
# router means a new endpoint is authenticated by default rather than by
# whether its author remembered.
router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])


def _runtime(request: Request) -> ProjectRuntime:
    runtime: ProjectRuntime = request.app.state.runtime
    return runtime


def _plot_options(request: Request) -> dict[str, Any]:
    """The y-scaling policy the browser applies. View state, so it is only a default."""
    plot = _runtime(request).config.plot
    return {
        "clip_outliers": plot.clip_outliers,
        "clip_percentile": plot.clip_percentile,
        "clip_headroom": plot.clip_headroom,
        "clip_window": plot.clip_window,
    }


def _form_definition(request: Request) -> list[dict[str, Any]]:
    runtime = _runtime(request)
    return [
        {
            "name": field.name,
            "type": field.type,
            "label": field.label,
            "options": list(field.options),
            "shortcut": list(field.shortcut),
            "source": field.source,
            "fmt": field.fmt,
            "required": field.required,
        }
        for field in runtime.config.form
    ]


@router.get("/project")
def get_project(request: Request) -> dict[str, Any]:
    """Project name, object count, the form definition and campaign progress."""
    user = current_user(request)
    runtime = _runtime(request)
    runtime_config = request.app.state.store.config
    return {
        "name": runtime.config.name,
        "count": runtime.index.count(),
        "index": runtime.index.meta(),
        "form": _form_definition(request),
        "plot_options": _plot_options(request),
        "progress": request.app.state.store.progress(),
        "user": user.name,
        "role": user.role,
        "batch_defaults": {
            "size": runtime_config.batch.size,
            "max": runtime_config.batch.max,
        },
        "auto_advance": runtime_config.auto_advance,
    }


@router.get("/objects")
def list_objects(
    request: Request,
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=2000),
) -> dict[str, Any]:
    """A window of the whole campaign, for the object picker and admin views.

    This is the index, not anybody's work list: what an inspector is currently
    holding comes from /api/resume and the batch endpoints.
    """
    runtime = _runtime(request)
    total = runtime.index.count()
    rows = []
    for order_index in range(offset, min(offset + limit, total)):
        row = runtime.index.at(order_index)
        rows.append({"id": row.id, "order_index": row.order_index, "meta": row.meta})
    return {"total": total, "offset": offset, "objects": rows}


@router.get("/object/{object_id}")
async def get_object(object_id: str, request: Request) -> dict[str, Any]:
    """Plot metadata plus the form definition for one object.

    A plugin failure is reported as HTTP 200 with an ``error`` member, not as a
    5xx: the browser renders the traceback in place of the plot and the session
    carries on.  A genuinely unknown object is a 404.
    """
    runtime = _runtime(request)
    try:
        row = runtime.index.lookup(object_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    rendered = await runtime.render(object_id)
    body: dict[str, Any] = {
        "id": row.id,
        "order_index": row.order_index,
        "total": runtime.index.count(),
        "meta": row.meta,
        "form": _form_definition(request),
        "error": rendered.error,
        "plot": rendered.meta if rendered.ok else None,
    }
    return body


@router.get("/object/{object_id}/data")
async def get_object_data(object_id: str, request: Request, v: str = Query("")) -> Response:
    """The raw little-endian float32 trace arrays for one object.

    Args:
        v: The ``payload_sha256`` from the metadata response. A mismatch means
            the payload was re-rendered between the two requests and no longer
            matches the offsets the client holds; that is a 409 rather than a
            silently wrong plot.
    """
    runtime = _runtime(request)
    try:
        runtime.index.lookup(object_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    rendered = await runtime.render(object_id)
    if not rendered.ok:
        raise HTTPException(status_code=422, detail="object failed to render")
    digest = str(rendered.meta.get("payload_sha256", ""))
    if v and v != digest:
        raise HTTPException(
            status_code=409,
            detail="payload changed since the metadata was fetched; reload the object",
        )
    return Response(
        content=rendered.payload,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store", "ETag": f'"{digest}"'},
    )
