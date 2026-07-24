"""Error isolation.

User-authored loaders and plotters contain bugs. A bug must cost the inspector
one object, rendered as a traceback they can send to whoever wrote the plugin —
never the server, and (from Phase 2) never their place in the queue.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vi.app import StartupError, create_app
from vi.plugin import PluginError, ProjectRuntime

from .conftest import GOOD_LOADER, GOOD_PLOTTER, ProjectFactory

RAISING_LOADER = """
def load(object_id, ctx):
    raise ValueError("no data for " + str(object_id))
"""

RAISING_PLOTTER = """
def plot(data):
    raise KeyError("wavelength")
"""

WRONG_RETURN_PLOTTER = """
def plot(data):
    return {"traces": []}
"""

# Fails on the second object only, so the startup check passes and the failure
# has to be survived at request time.
LATE_FAILURE_PLOTTER = (
    GOOD_PLOTTER.replace(
        "def plot(data):",
        'def plot(data):\n    if not str(data["id"]).endswith("0"):\n'
        '        raise RuntimeError("boom on " + str(data["id"]))',
    )
)


def _rendered_error(config, object_id):  # type: ignore[no-untyped-def]
    runtime = ProjectRuntime(config)
    try:
        return runtime.render_blocking(object_id), runtime.index.at(0).id
    finally:
        runtime.close()


@pytest.mark.parametrize(
    ("loader", "plotter", "stage", "exc_type"),
    [
        (RAISING_LOADER, GOOD_PLOTTER, "load", "ValueError"),
        (GOOD_LOADER, RAISING_PLOTTER, "plot", "KeyError"),
        (GOOD_LOADER, WRONG_RETURN_PLOTTER, "plot", "TypeError"),
    ],
)
def test_plugin_exception_becomes_an_error_payload(
    make_project: ProjectFactory, loader: str, plotter: str, stage: str, exc_type: str
) -> None:
    config = make_project(loader=loader, plotter=plotter)
    runtime = ProjectRuntime(config)
    try:
        rendered = runtime.render_blocking(runtime.index.at(0).id)
    finally:
        runtime.close()

    assert not rendered.ok
    assert rendered.error is not None
    assert rendered.error["stage"] == stage
    assert rendered.error["type"] == exc_type
    assert "Traceback (most recent call last)" in rendered.error["traceback"]
    assert rendered.payload == b""


def test_startup_refuses_to_serve_a_project_that_fails_on_its_first_object(
    make_project: ProjectFactory,
) -> None:
    config = make_project(plotter=RAISING_PLOTTER)
    with pytest.raises(StartupError, match="failed on its first object"):
        create_app(config.root)


def test_a_missing_entry_point_is_named(make_project: ProjectFactory) -> None:
    config = make_project(plotter="def draw(data):\n    return None\n")
    with pytest.raises(PluginError, match="does not define a callable plot"):
        ProjectRuntime(config)


def test_a_plugin_that_fails_to_import_is_named(make_project: ProjectFactory) -> None:
    config = make_project(loader="import nonexistent_module_xyz\n")
    with pytest.raises(PluginError, match="raised while being imported"):
        ProjectRuntime(config)


def test_one_bad_object_does_not_stop_the_others(make_project: ProjectFactory) -> None:
    config = make_project(plotter=LATE_FAILURE_PLOTTER)
    with TestClient(create_app(config.root)) as client:
        page = client.get("/api/objects?offset=0&limit=100").json()
        ids = [o["id"] for o in page["objects"]]

        bodies = [client.get(f"/api/object/{object_id}").json() for object_id in ids]
        failed = [b for b in bodies if b["error"]]
        served = [b for b in bodies if not b["error"]]

        assert failed, "the fixture is supposed to break some objects"
        assert served, "the fixture is supposed to leave some objects working"
        # A plugin failure is a 200 with an error payload, so the page can render
        # the traceback in place of the plot instead of showing a browser error.
        for object_id in ids:
            assert client.get(f"/api/object/{object_id}").status_code == 200

        # Every object is still presented exactly once whatever order it is asked
        # for in: nothing is dropped and nothing is silently skipped.
        assert len({b["id"] for b in bodies}) == len(ids)
        assert sorted(b["order_index"] for b in bodies) == list(range(len(ids)))
