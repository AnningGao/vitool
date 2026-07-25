"""Recording, revising, skipping and undoing."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from vi.db import connect

from .conftest import GOOD_LOADER, GOOD_PLOTTER, ProjectFactory, open_client

GOOD_FORM = {"quality": "good", "z_vi": 2.5}


@pytest.fixture
def client(make_project: ProjectFactory) -> TestClient:
    config = make_project()
    with open_client(config) as test_client:
        test_client.config = config  # type: ignore[attr-defined]
        yield test_client


def submit(client: TestClient, object_id: str, **overrides: object) -> object:
    body = {"kind": "submit", "object_id": object_id, "form": dict(GOOD_FORM), **overrides}
    return client.post("/api/result", json=body)


def test_submitting_records_and_advances(client: TestClient) -> None:
    start = client.get("/api/resume").json()
    body = submit(client, start["object_id"]).json()
    assert body["order_index"] == start["order_index"] + 1

    back = client.get("/api/prev").json()
    assert back["recorded"]["form"] == GOOD_FORM
    assert back["inspections"] == {"done": 1, "target": 1}


def test_a_second_submit_needs_an_explicit_revision(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    submit(client, object_id)
    client.get("/api/prev")

    refused = submit(client, object_id)
    assert refused.status_code == 409
    assert refused.json()["detail"]["recorded"]["form"] == GOOD_FORM

    revised = submit(client, object_id, form={"quality": "bad", "z_vi": 1.0}, revise=True)
    assert revised.status_code == 200
    client.get("/api/prev")
    assert client.get("/api/resume").json()["recorded"]["form"] == {"quality": "bad", "z_vi": 1.0}


def test_a_revision_supersedes_without_erasing(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    submit(client, object_id)
    client.get("/api/prev")
    submit(client, object_id, form={"quality": "bad", "z_vi": 1.0}, revise=True)

    conn = connect(client.config.store.db)  # type: ignore[attr-defined]
    try:
        submits = [
            row["payload_json"]
            for row in conn.execute(
                "SELECT payload_json FROM events WHERE kind = 'submit' ORDER BY id"
            )
        ]
        results = list(conn.execute("SELECT * FROM results"))
    finally:
        conn.close()
    assert len(submits) == 2, "both answers stay in the log"
    assert len(results) == 1, "only the latest is the current answer"
    assert "bad" in results[0]["payload_json"]


def test_skipping_advances_but_does_not_count(client: TestClient) -> None:
    start = client.get("/api/resume").json()
    body = client.post(
        "/api/result", json={"kind": "skip", "object_id": start["object_id"], "reason": "noisy"}
    ).json()
    assert body["order_index"] == start["order_index"] + 1

    back = client.get("/api/prev").json()
    assert back["recorded"] is None
    assert back["inspections"]["done"] == 0


def test_an_answered_object_cannot_then_be_skipped(client: TestClient) -> None:
    """A skip means "I am not answering this" — it cannot follow an answer.

    The page hides the button once a record exists, but the refusal lives here:
    a stale page or a hand-made request must not be able to write an event that
    contradicts the judgement sitting next to it.
    """
    object_id = client.get("/api/resume").json()["object_id"]
    submit(client, object_id)
    client.get("/api/prev")

    response = client.post("/api/result", json={"kind": "skip", "object_id": object_id})
    assert response.status_code == 409
    assert "undo it first" in response.json()["detail"]

    position = client.get("/api/resume").json()
    assert position["recorded"]["form"] == GOOD_FORM, "the answer is untouched"
    assert position["skipped_before"] is None, "and no skip was recorded"

    # Undoing first is the honest way to withdraw, and then a skip is fine.
    client.post("/api/result", json={"kind": "revert", "object_id": object_id})
    assert (
        client.post("/api/result", json={"kind": "skip", "object_id": object_id}).status_code
        == 200
    )


@pytest.mark.parametrize(
    ("form", "message"),
    [
        ({"quality": "excellent", "z_vi": 1.0}, "not one of"),
        ({"quality": "good", "z_vi": "abc"}, "not a number"),
        ({"quality": "good"}, "missing form field"),
        ({"quality": "good", "z_vi": 1.0, "extra": 1}, "unknown form field"),
    ],
)
def test_invalid_form_values_are_refused(client: TestClient, form: dict, message: str) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    response = client.post(
        "/api/result", json={"kind": "submit", "object_id": object_id, "form": form}
    )
    assert response.status_code == 422
    assert message in response.json()["detail"]
    # Nothing reached the record, and the cursor did not move.
    assert client.get("/api/resume").json()["recorded"] is None
    assert client.get("/api/resume").json()["object_id"] == object_id


def test_an_empty_number_is_null_not_zero(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    submit(client, object_id, form={"quality": "good", "z_vi": ""})
    client.get("/api/prev")
    # "not measured" and "measured as zero" are different answers.
    assert client.get("/api/resume").json()["recorded"]["form"]["z_vi"] is None


def test_an_unknown_kind_is_refused(client: TestClient) -> None:
    object_id = client.get("/api/resume").json()["object_id"]
    response = client.post("/api/result", json={"kind": "delete", "object_id": object_id})
    assert response.status_code == 422


def test_an_object_that_fails_to_render_cannot_be_annotated(
    make_project: ProjectFactory,
) -> None:
    """§11: a plugin failure must not advance the cursor or acquire a judgement."""
    plotter = GOOD_PLOTTER.replace(
        "def plot(data):",
        'def plot(data):\n    if not str(data["id"]).endswith("0"):\n'
        '        raise RuntimeError("boom")',
    )
    config = make_project(loader=GOOD_LOADER, plotter=plotter)
    with open_client(config) as client:
        broken = client.get("/api/goto/1").json()
        assert client.get(f"/api/object/{broken['object_id']}").json()["error"]

        response = submit(client, broken["object_id"])
        assert response.status_code == 422
        assert client.get("/api/resume").json()["order_index"] == 1
        assert client.get("/api/resume").json()["recorded"] is None


def test_an_object_outside_the_assignment_is_refused(client: TestClient) -> None:
    response = submit(client, "not-an-object")
    assert response.status_code == 409
    assert "not assigned" in response.json()["detail"]


def test_progress_counts_only_judgements(client: TestClient) -> None:
    ids = [o["id"] for o in client.get("/api/objects?offset=0&limit=3").json()["objects"]]
    submit(client, ids[0])
    client.post("/api/result", json={"kind": "skip", "object_id": ids[1]})
    submit(client, ids[2])

    progress = client.get("/api/project").json()["progress"]
    assert progress["inspections_done"] == 2
    assert progress["complete"] == 2
    assert progress["target"] == 1
    assert progress["users"] == 1
