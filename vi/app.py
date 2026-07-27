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

from vi.api.admin import router as admin_router
from vi.api.objects import router as objects_router
from vi.api.results import router as results_router
from vi.api.session import router as session_router
from vi.config import ProjectConfig, load_project
from vi.plugin import ProjectRuntime
from vi.prefetch import Prefetcher
from vi.ratelimit import RateLimiter
from vi.store import LOCAL_USER, RuntimeStore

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
            f"{runtime.index.path} contains no objects — run `vitool index` for this project"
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


def _report_campaign(store: RuntimeStore, auth_required: bool = True) -> None:
    """Log campaign state at startup, including targets that cannot be reached.

    An ``inspections`` target above the number of accounts can never complete.
    That is legitimate mid-setup, but it should be visible in the log rather
    than discovered later from a counter that never moves.
    """
    progress = store.progress()
    log.info(
        "project %r: %d objects, %d/%d inspections done, %d complete "
        "(target %d per object, %d user(s))",
        store.config.name,
        progress["objects"],
        progress["inspections_done"],
        progress["objects"] * progress["reachable"],
        progress["complete"],
        progress["target"],
        progress["users"],
    )
    if auth_required and progress["users"] == 0:
        log.warning(
            "this project has no accounts: nobody can sign in. "
            "Create one with `vitool adduser <name> --role manager`."
        )
    if progress["target"] > progress["users"]:
        log.warning(
            "assignment.inspections is %d but the project has %d user(s); "
            "no object can reach the target until more are added",
            progress["target"],
            progress["users"],
        )


def create_app(project_dir: str | Path, *, auth_required: bool = False) -> FastAPI:
    """Build the application for one project.

    Args:
        project_dir: Directory holding ``project.toml``, ``loader.py`` and
            ``plotter.py``.
        auth_required: When False every request acts as the implicit ``local``
            account — the ``vitool serve --no-auth`` mode, which the CLI refuses to
            combine with a non-loopback host.

    Returns:
        A configured :class:`fastapi.FastAPI` instance.

    Raises:
        ConfigError: If ``project.toml`` is invalid.
        StartupError: If the project fails its self-check.
    """
    config: ProjectConfig = load_project(project_dir)
    runtime = ProjectRuntime(config)
    validate_project(runtime)

    store = RuntimeStore(config, runtime.index)
    if not auth_required:
        # Only this mode has an implicit account. With auth on, every user is
        # created deliberately by `vitool adduser`.
        store.ensure_user(LOCAL_USER, role="manager")
    _report_campaign(store, auth_required)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        store.close()
        runtime.close()

    app = FastAPI(title=f"vitool — {config.name}", lifespan=lifespan)
    app.state.runtime = runtime
    app.state.store = store
    app.state.auth_required = auth_required
    app.state.local_user = LOCAL_USER
    app.state.prefetcher = Prefetcher(runtime, depth=5)
    app.state.login_limiter = RateLimiter(
        max_attempts=config.auth.login_attempts,
        window_seconds=config.auth.login_window_seconds,
    )
    app.include_router(session_router)
    app.include_router(objects_router)
    app.include_router(results_router)
    app.include_router(admin_router)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/login")
    def login_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "login.html")

    @app.get("/admin")
    def admin_page() -> FileResponse:
        # Served to anyone; every byte of data it shows comes from the
        # manager-only API, which is where the check that matters lives.
        return FileResponse(STATIC_DIR / "admin.html")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        """Liveness, for the installer's smoke test and any uptime monitor.

        Deliberately says nothing else. It is the one route reachable without a
        session, so anything it returned — the project name, how many objects,
        which version — would be public. That the process answers at all is the
        entire signal.
        """
        return {"status": "ok"}

    return app
