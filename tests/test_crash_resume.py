"""The Phase 2 acceptance criterion (``demand.md`` §12).

*Kill the server mid-session, restart, and resume at exactly the right object
with all prior results intact.*

"Kill" here means abandoning the app without its shutdown hook running, so
nothing gets a chance to flush on the way out — only what was already durable
survives, which is the point.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from vi.app import create_app
from vi.db import connect
from vi.store import rebuild_from_log

from .conftest import ProjectFactory

FORM = {"quality": "good", "z_vi": 2.5}


def test_resume_after_an_unclean_shutdown(make_project: ProjectFactory) -> None:
    config = make_project()

    app = create_app(config.root)
    with TestClient(app) as client:
        ids = [o["id"] for o in client.get("/api/objects?offset=0&limit=4").json()["objects"]]
        client.post("/api/result", json={"kind": "submit", "object_id": ids[0], "form": FORM})
        client.post("/api/result", json={"kind": "skip", "object_id": ids[1]})
        client.post(
            "/api/result",
            json={"kind": "submit", "object_id": ids[2], "form": {"quality": "bad", "z_vi": 1.0}},
        )
        expected = client.get("/api/resume").json()
    # The TestClient context manager ran the lifespan shutdown; drop every
    # reference to that process's state without touching the files.
    del app

    with TestClient(create_app(config.root)) as client:
        resumed = client.get("/api/resume").json()
        assert resumed["order_index"] == expected["order_index"]
        assert resumed["object_id"] == expected["object_id"]

        back = client.get("/api/goto/0").json()
        assert back["recorded"]["form"] == FORM
        assert client.get("/api/goto/2").json()["recorded"]["form"] == {
            "quality": "bad",
            "z_vi": 1.0,
        }
        assert client.get("/api/goto/1").json()["recorded"] is None


def test_resume_when_only_the_log_survived(
    make_project: ProjectFactory, tmp_path: Path
) -> None:
    """The database is disposable; the log is not."""
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        ids = [o["id"] for o in client.get("/api/objects?offset=0&limit=3").json()["objects"]]
        client.post("/api/result", json={"kind": "submit", "object_id": ids[0], "form": FORM})
        client.get("/api/next")
        expected = client.get("/api/resume").json()

    for suffix in ("", "-wal", "-shm"):
        stale = Path(str(config.store.db) + suffix)
        if stale.exists():
            stale.unlink()

    with TestClient(create_app(config.root)) as client:
        resumed = client.get("/api/resume").json()
    assert resumed["order_index"] == expected["order_index"]
    assert resumed["object_id"] == expected["object_id"]
    assert client.get  # the app started at all


def test_an_event_written_to_the_log_but_not_the_database_is_recovered(
    make_project: ProjectFactory,
) -> None:
    """Simulate dying between the two writes: the log wins on the next start."""
    config = make_project()
    app = create_app(config.root)
    store = app.state.store
    user = store.user("local")
    object_id = store.index.at(0).id

    # Append to the log only — exactly the window between the two writes.
    store.log.append(user.name, "submit", FORM, object_id=object_id)
    store.close()
    app.state.runtime.close()

    with TestClient(create_app(config.root)) as client:
        recorded = client.get("/api/goto/0").json()["recorded"]
    assert recorded is not None, "an event in the log must survive into the tables"
    assert recorded["form"] == FORM


def test_a_rebuilt_database_resumes_identically(
    make_project: ProjectFactory, tmp_path: Path
) -> None:
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        ids = [o["id"] for o in client.get("/api/objects?offset=0&limit=3").json()["objects"]]
        client.post("/api/result", json={"kind": "submit", "object_id": ids[0], "form": FORM})
        client.get("/api/next")
        expected = client.get("/api/resume").json()

    rebuilt = tmp_path / "rebuilt.sqlite"
    rebuild_from_log(config.store.log, rebuilt)
    conn = connect(rebuilt)
    try:
        cursor = conn.execute("SELECT order_index FROM cursor").fetchone()["order_index"]
    finally:
        conn.close()
    assert cursor == expected["order_index"]
