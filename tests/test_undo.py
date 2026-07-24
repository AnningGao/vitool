"""Undo: an appended withdrawal, never a deletion."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.db import connect
from vi.eventlog import EventLog
from vi.store import rebuild_from_log

from .conftest import ProjectFactory

FORM = {"quality": "good", "z_vi": 2.5}


@pytest.fixture
def client(make_project: ProjectFactory) -> TestClient:
    config = make_project()
    with TestClient(create_app(config.root)) as test_client:
        test_client.config = config  # type: ignore[attr-defined]
        yield test_client


def record(client: TestClient, object_id: str, form: dict | None = None, **extra: object) -> None:
    client.post(
        "/api/result",
        json={"kind": "submit", "object_id": object_id, "form": form or FORM, **extra},
    )


def undo(client: TestClient, object_id: str) -> object:
    return client.post("/api/result", json={"kind": "revert", "object_id": object_id})


def test_undo_clears_the_record_and_the_count(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    record(client, object_id)
    client.get("/api/prev")
    assert client.get("/api/resume").json()["inspections"]["done"] == 1

    body = undo(client, object_id).json()
    assert body["recorded"] is None
    assert body["inspections"]["done"] == 0
    # Undo does not move you: you undid the object in front of you.
    assert body["object_id"] == object_id


def test_undo_keeps_the_judgement_in_the_log(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    record(client, object_id)
    client.get("/api/prev")
    undo(client, object_id)

    conn = connect(client.config.store.db)  # type: ignore[attr-defined]
    try:
        kinds = [row["kind"] for row in conn.execute("SELECT kind FROM events ORDER BY id")]
        submits = list(conn.execute("SELECT * FROM events WHERE kind = 'submit'"))
    finally:
        conn.close()
    assert "submit" in kinds and "revert" in kinds
    assert len(submits) == 1, "the original judgement is still there, unaltered"
    assert "good" in submits[0]["payload_json"]


def test_undoing_a_revision_falls_back_to_the_earlier_answer(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    record(client, object_id, {"quality": "good", "z_vi": 2.5})
    client.get("/api/prev")
    record(client, object_id, {"quality": "bad", "z_vi": 1.0}, revise=True)
    client.get("/api/prev")

    # Withdrawing a correction restores what it corrected, rather than leaving
    # the object unanswered — the inspector withdrew the revision, not the
    # whole judgement.
    body = undo(client, object_id).json()
    assert body["recorded"]["form"] == {"quality": "good", "z_vi": 2.5}
    assert body["inspections"]["done"] == 1

    # A second undo withdraws the original too, and now nothing is recorded.
    body = undo(client, object_id).json()
    assert body["recorded"] is None
    assert body["inspections"]["done"] == 0


def test_undoing_nothing_is_refused(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    response = undo(client, object_id)
    assert response.status_code == 409
    assert "nothing recorded" in response.json()["detail"]


def test_undo_survives_a_rebuild(client: TestClient, tmp_path: Path) -> None:
    ids = [o["id"] for o in client.get("/api/objects?offset=0&limit=3").json()["objects"]]
    record(client, ids[0])
    record(client, ids[1])
    record(client, ids[2])
    client.get("/api/goto/1")
    undo(client, ids[1])

    config = client.config  # type: ignore[attr-defined]
    rebuilt = tmp_path / "rebuilt.sqlite"
    rebuild_from_log(config.store.log, rebuilt)
    conn = connect(rebuilt)
    try:
        recorded = {row["object_id"] for row in conn.execute("SELECT object_id FROM results")}
        counts = {
            row["object_id"]: row["n_done"]
            for row in conn.execute("SELECT * FROM inspections")
        }
    finally:
        conn.close()
    assert recorded == {ids[0], ids[2]}
    assert counts == {ids[0]: 1, ids[2]: 1}


def test_a_revert_names_the_event_it_withdraws(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    record(client, object_id)
    client.get("/api/prev")
    submitted = client.get("/api/resume").json()["recorded"]["event_id"]
    undo(client, object_id)

    with EventLog(client.config.store.log) as log:  # type: ignore[attr-defined]
        reverts = [e for e in log.read() if e.kind == "revert"]
    assert len(reverts) == 1
    # Naming the target is what lets a manager reconstruct exactly what was
    # withdrawn, rather than merely that something was.
    assert reverts[0].payload["event_id"] == submitted
    assert reverts[0].object_id == object_id
