"""FastAPI assembly and the startup self-check.

The startup check imports both plugins and renders one real object before the
server accepts a connection.  A project whose ``plotter.py`` has a typo in a
readout expression should fail here, loudly, and not on the hundredth object of
somebody's afternoon.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from vi.api.objects import router as objects_router
from vi.config import ProjectConfig, load_project
from vi.plugin import ProjectRuntime

__all__ = ["StartupError", "create_app", "validate_project"]

log = logging.getLogger("vi.app")

STATIC_DIR = Path(__file__).parent / "static"


class StartupError(RuntimeError):
    """Raised when a project fails its startup self-check."""


def validate_project(runtime: ProjectRuntime) -> None:
    """Render the first indexed object and check every form binding.

    Rendering exercises the whole chain: ``load()``, ``plot()``, the
    ``PlotSpec`` invariants, every ``Readout.expr``, and every ``fmt`` — all of
    which :func:`vi.spec.serialize_plotspec` validates.

    Args:
        runtime: A freshly constructed runtime.

    Raises:
        StartupError: If the index is empty, the first object fails to render,
            or a form field binds to a vertical line that does not exist.
    """
    if runtime.index.count() == 0:
        raise StartupError(
            f"{runtime.index.path} contains no objects — run `vi index` for this project"
        )

    first = runtime.index.at(0)
    rendered = runtime.render_blocking(first.id)
    if not rendered.ok:
        assert rendered.error is not None
        raise StartupError(
            f"project {runtime.config.name!r} failed on its first object ({first.id}) "
            f"during {rendered.error['stage']}():\n\n{rendered.error['traceback']}"
        )

    markers = {
        "vline": {v["id"]: v for v in rendered.meta["vlines"]},
        "group": {g["id"]: g for g in rendered.meta["groups"]},
    }
    for field in runtime.config.form:
        if field.source is None:
            continue
        kind, marker_id = field.source.split(":", 1)
        marker = markers[kind].get(marker_id)
        if marker is None:
            available = ", ".join(markers[kind]) or "none"
            raise StartupError(
                f"form field {field.name!r} binds to source {field.source!r}, but the plot "
                f"has no such {kind} (it has: {available})"
            )
        if not any(readout["expr"] for readout in marker["readout"]):
            raise StartupError(
                f"form field {field.name!r} binds to {kind} {marker_id!r}, which has no readout "
                "with an expr= to derive the value from"
            )
    log.info(
        "project %r validated: %d objects, first object %s renders in %d bytes",
        runtime.config.name,
        runtime.index.count(),
        first.id,
        len(rendered.payload),
    )


def create_app(project_dir: str | Path) -> FastAPI:
    """Build the application for one project.

    Args:
        project_dir: Directory holding ``project.toml``, ``loader.py`` and
            ``plotter.py``.

    Returns:
        A configured :class:`fastapi.FastAPI` instance.

    Raises:
        ConfigError: If ``project.toml`` is invalid.
        StartupError: If the project fails its self-check.
    """
    config: ProjectConfig = load_project(project_dir)
    runtime = ProjectRuntime(config)
    validate_project(runtime)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        runtime.close()

    app = FastAPI(title=f"vitool — {config.name}", lifespan=lifespan)
    app.state.runtime = runtime
    app.include_router(objects_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app
