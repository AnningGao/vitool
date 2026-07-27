"""What survives a crash.

Phase 2's acceptance was *resume at exactly the right object after a kill*. The
batch-lease model deliberately supersedes that half of it: a restart ends every
session, and ending a session releases its lease, so an unfinished batch is
scattered back to the pool rather than restored. That is the interruption rule
the tool is built to.

What must still be true — and is what these tests assert — is that **no
judgement is ever lost**, whatever way the process dies.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from vi.app import create_app
from vi.db import connect
from vi.store import rebuild_from_log

from .conftest import ProjectFactory, open_client

FORM = {"quality": "good", "z_vi": 2.5}


def recorded_objects(config) -> set[str]:  # type: ignore[no-untyped-def]
    conn = connect(config.store.db)
    try:
        return {row["object_id"] for row in conn.execute("SELECT object_id FROM results")}
    finally:
        conn.close()


def test_records_survive_an_unclean_shutdown(make_project: ProjectFactory) -> None:
    config = make_project()
    app = create_app(config.root)
    with open_client(config) as client:
        held = client.get("/api/me").json()["batch"]["objects"]
        client.post("/api/result", json={"kind": "submit", "object_id": held[0], "form": FORM})
        client.post("/api/result", json={"kind": "skip", "object_id": held[1]})
        client.post(
            "/api/result",
            json={"kind": "submit", "object_id": held[2],
                  "form": {"quality": "bad", "z_vi": 1.0}},
        )
    # Drop every reference to that process's state without touching the files.
    del app

    assert recorded_objects(config) == {held[0], held[2]}

    with TestClient(create_app(config.root)) as client:
        # The lease is gone, by design.
        assert client.get("/api/resume").json()["object_id"] is None
        # ... and so the sources that were never answered are available again,
        # while the two that were answered have left the pool for good.
        client.post("/api/batch", json={"size": 10})
        offered = set(client.get("/api/me").json()["batch"]["objects"])
    assert held[1] in offered, "a skipped source comes back"
    assert not offered & {held[0], held[2]}, "answered sources do not"


def test_a_restart_returns_the_whole_batch_to_the_pool(make_project: ProjectFactory) -> None:
    config = make_project()
    with open_client(config, size=4) as client:
        assert client.get("/api/me").json()["batch"]["size"] == 4

    with TestClient(create_app(config.root)) as client:
        client.post("/api/batch", json={"size": 10})
        # All six are free again: nothing is stranded behind a session that no
        # longer exists.
        assert client.get("/api/me").json()["batch"]["size"] == 6


def test_an_event_written_to_the_log_but_not_the_database_is_recovered(
    make_project: ProjectFactory,
) -> None:
    """Simulate dying between the two writes: the log wins on the next start.

    The crash happens **after an afternoon's work**, not on an empty database,
    and that detail is the test. Recovery drops and recreates `events`, which
    `results.event_id` references; against a populated database that failed
    outright until the foreign-key handling in `rebuild_tables` was fixed. An
    earlier version of this test recorded nothing first, so `results` was empty,
    the constraint never fired, and the recovery path the whole log-is-the-record
    design rests on was never actually exercised.
    """
    config = make_project()
    with open_client(config) as client:
        held = client.get("/api/me").json()["batch"]["objects"]
        client.post("/api/result", json={"kind": "submit", "object_id": held[0], "form": FORM})

    app = create_app(config.root)
    store = app.state.store
    user = store.user("local")

    # Append to the log only — exactly the window between the two writes.
    store.log.append(user.name, "submit", FORM, object_id=held[1])
    store.close()
    app.state.runtime.close()

    with TestClient(create_app(config.root)):
        pass
    assert recorded_objects(config) == {held[0], held[1]}, (
        "the earlier judgement must survive recovery, and the log-only one must arrive"
    )


def test_a_rebuilt_database_holds_the_same_records(
    make_project: ProjectFactory, tmp_path: Path
) -> None:
    config = make_project()
    with open_client(config) as client:
        held = client.get("/api/me").json()["batch"]["objects"]
        client.post("/api/result", json={"kind": "submit", "object_id": held[0], "form": FORM})

    rebuilt = tmp_path / "rebuilt.sqlite"
    rebuild_from_log(config.store.log, rebuilt)
    conn = connect(rebuilt)
    try:
        rows = list(conn.execute("SELECT object_id, payload_json FROM results"))
        # Leases are session state and are not in the log at all, so a rebuild
        # starts with an empty pool of held work — which is correct, because a
        # rebuild happens while the server is down.
        leases = conn.execute("SELECT COUNT(*) AS n FROM assignments").fetchone()["n"]
    finally:
        conn.close()
    assert [row["object_id"] for row in rows] == [held[0]]
    assert "good" in rows[0]["payload_json"]
    assert leases == 0
