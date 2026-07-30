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


# --------------------------------------------------------------------------
# navigating by object id
# --------------------------------------------------------------------------
#
# The header's "object id" box. Two numbers are easily confused here and both
# are integers: a source's rank in the *campaign*, and its position in *this
# inspector's batch*. The endpoint takes an id precisely so the two never have
# to be converted by the browser, which is where they were once mixed up.


def test_jumping_to_a_held_source_by_id(client: TestClient) -> None:
    held = client.get("/api/me").json()["batch"]["objects"]
    landed = client.get(f"/api/goto-id/{held[3]}").json()
    assert landed["object_id"] == held[3]
    assert landed["order_index"] == 3
    # And the cursor really moved, rather than the answer being computed once.
    assert client.get("/api/resume").json()["object_id"] == held[3]


def test_a_batch_position_is_not_a_campaign_rank(make_project: ProjectFactory) -> None:
    """The bug this endpoint replaces, pinned.

    Ben's batch holds the campaign's *later* sources, so his batch position 0 is
    campaign rank 3. The browser used to look an id up in the campaign listing
    and send that rank as a position, which clamped to the end of his batch —
    landing on a different spectrum and quietly inviting a judgement about it.
    """
    from vi.app import create_app

    from .conftest import make_users, signed_in

    config = make_project()
    make_users(config, ("ana", "inspector"), ("ben", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        with signed_in(app, "ana", "ana", size=3), signed_in(app, "ben", "ben", size=3) as ben:
            campaign = [o["id"] for o in ben.get("/api/objects?offset=0&limit=6").json()["objects"]]
            his = ben.get("/api/me").json()["batch"]["objects"]
            assert his == campaign[3:], "ben holds the later half"

            landed = ben.get(f"/api/goto-id/{his[0]}").json()
            assert landed["object_id"] == his[0]
            assert landed["order_index"] == 0, "his first source, not his last"
            # The old behaviour: campaign rank 3 clamped into a 3-source batch.
            assert landed["object_id"] != his[2]
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_a_source_you_do_not_hold_is_reported_not_ignored(
    make_project: ProjectFactory,
) -> None:
    """A batch is a small part of a campaign, so typing an id you are not
    holding is the ordinary outcome and needs saying."""
    from vi.app import create_app

    from .conftest import make_users, signed_in

    config = make_project()
    make_users(config, ("ana", "inspector"), ("ben", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        with signed_in(app, "ana", "ana", size=3) as ana, signed_in(app, "ben", "ben", size=3):
            campaign = [o["id"] for o in ana.get("/api/objects?offset=0&limit=6").json()["objects"]]
            hers = ana.get("/api/me").json()["batch"]["objects"]
            his = [o for o in campaign if o not in hers]

            refused = ana.get(f"/api/goto-id/{his[0]}")
            assert refused.status_code == 404
            assert "not in your current batch" in refused.json()["detail"]
            # ...and she did not move.
            assert ana.get("/api/resume").json()["object_id"] == hers[0]
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_an_unknown_id_is_a_404(client: TestClient) -> None:
    assert client.get("/api/goto-id/no-such-object").status_code == 404


def test_every_url_the_browser_requests_is_one_the_server_serves() -> None:
    """The two halves are written in different languages and never type-checked
    against each other.

    A client calling an endpoint that does not exist fails only when a user
    happens to take that path — which is how the "object id" box came to be
    broken without anyone noticing. Comparing the sets is cheap and catches a
    rename on either side immediately.
    """
    import re
    from pathlib import Path

    static = Path(__file__).parents[1] / "vi" / "static"
    wanted: set[str] = set()
    for source in sorted(static.glob("*.js")):
        for raw in re.findall(r"['\"`](/api/[^'\"`\s]*)", source.read_text()):
            path = re.sub(r"\$\{[^}]*\}", "{}", raw).split("?")[0].rstrip("/")
            wanted.add(path)

    from vi.api.admin import router as admin_router
    from vi.api.objects import router as objects_router
    from vi.api.results import router as results_router
    from vi.api.session import router as session_router

    served = {
        re.sub(r"\{[^}]*\}", "{}", route.path).rstrip("/")
        for router in (session_router, objects_router, results_router, admin_router)
        for route in router.routes
    }

    assert len(wanted) > 10, f"the scan found almost nothing ({wanted}) — the regex has rotted"
    missing = wanted - served
    assert not missing, f"the browser calls endpoints that do not exist: {sorted(missing)}"


# --------------------------------------------------------------------------
# required fields are enforced where it counts
# --------------------------------------------------------------------------

REQUIRED_TOML = """
name = "req"

[data]
glob = "{data_path}"
table_hdu = 1
id_column = "TARGETID"
meta_columns = ["Z", "SNR"]

[index]
path = "var/index.sqlite"

[form]
auto_advance = true

[[form.fields]]
name = "quality"
type = "radio"
options = ["good", "bad"]
shortcut = ["1", "2"]

[[form.fields]]
name = "z_vi"
type = "number"
source = "vline:lya"
fmt = ".4f"
required = true

[[form.fields]]
name = "note"
type = "text"
"""


@pytest.fixture
def required_client(make_project: ProjectFactory, demo_fits) -> TestClient:  # type: ignore[no-untyped-def]
    config = make_project(name="req", toml=REQUIRED_TOML.format(data_path=demo_fits))
    with open_client(config) as test_client:
        yield test_client


def _first(client: TestClient) -> str:
    return str(client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"])


def test_the_form_definition_carries_required(required_client: TestClient) -> None:
    fields = {f["name"]: f["required"] for f in required_client.get("/api/project").json()["form"]}
    assert fields == {"quality": True, "z_vi": True, "note": False}


def test_the_project_reports_auto_advance(required_client: TestClient) -> None:
    assert required_client.get("/api/project").json()["auto_advance"] is True


def test_a_blank_required_number_is_refused_by_the_server(
    required_client: TestClient,
) -> None:
    """The browser will not submit this; the server must not accept it either.

    Auto-advance decides when to record from exactly this predicate, so the two
    sides have to agree on what "answered" means — otherwise the mode could
    record something the server would have rejected, or refuse one it accepts.
    """
    response = required_client.post(
        "/api/result",
        json={
            "kind": "submit",
            "object_id": _first(required_client),
            "form": {"quality": "good", "z_vi": None, "note": ""},
        },
    )
    assert response.status_code == 422
    assert "z_vi" in response.json()["detail"]
    assert "note" not in response.json()["detail"]


def test_zero_is_an_answer_not_a_blank(required_client: TestClient) -> None:
    """A redshift of zero is a measurement. Refusing it would lose real work."""
    response = required_client.post(
        "/api/result",
        json={
            "kind": "submit",
            "object_id": _first(required_client),
            "form": {"quality": "good", "z_vi": 0, "note": ""},
        },
    )
    assert response.status_code == 200


def test_an_unanswered_radio_is_still_refused(client: TestClient) -> None:
    """This was already true before `required` existed; it stays true."""
    object_id = _first(client)
    response = client.post(
        "/api/result",
        json={"kind": "submit", "object_id": object_id, "form": {"quality": None, "z_vi": 1.0}},
    )
    assert response.status_code == 422
