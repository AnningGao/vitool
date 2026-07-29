"""The HTTP surface.

Also, negatively: there is no endpoint that takes a wavelength, a zoom range or
a line position, and :func:`test_no_endpoint_accepts_a_view_state_parameter`
keeps it that way. Adding one would mean the architecture had been lost.
"""

from __future__ import annotations

import hashlib

import numpy as np
import pytest
from fastapi.testclient import TestClient

from .conftest import PANEL_PLOTTER, ProjectFactory, open_client


@pytest.fixture
def client(make_project: ProjectFactory) -> TestClient:
    config = make_project()
    with open_client(config) as test_client:
        yield test_client


def test_project_endpoint_describes_the_campaign(client: TestClient) -> None:
    body = client.get("/api/project").json()
    assert body["name"] == "t"
    assert body["count"] == 6
    assert body["user"] == "local"
    assert body["progress"]["objects"] == 6
    assert [f["name"] for f in body["form"]] == ["quality", "z_vi"]
    assert body["form"][1]["source"] == "vline:lya"
    # y scaling is view state, so the server only supplies the default the
    # browser starts from; the inspector can toggle it without asking.
    assert body["plot_options"] == {
        "clip_outliers": True,
        "clip_percentile": 0.5,
        "clip_headroom": 0.5,
        "clip_window": 5,
    }


def test_objects_endpoint_is_a_stable_window_on_the_index(client: TestClient) -> None:
    page = client.get("/api/objects?offset=0&limit=3").json()
    assert page["total"] == 6
    assert [o["order_index"] for o in page["objects"]] == [0, 1, 2]
    again = client.get("/api/objects?offset=0&limit=3").json()
    assert page == again

    rest = client.get("/api/objects?offset=3&limit=100").json()
    seen = [o["id"] for o in page["objects"]] + [o["id"] for o in rest["objects"]]
    assert len(set(seen)) == 6


def test_object_metadata_and_payload_agree(client: TestClient) -> None:
    first = client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"]
    body = client.get(f"/api/object/{first}").json()
    assert body["error"] is None
    plot = body["plot"]

    response = client.get(f"/api/object/{first}/data?v={plot['payload_sha256']}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    payload = response.content

    assert len(payload) == plot["payload_bytes"]
    assert hashlib.sha256(payload).hexdigest() == plot["payload_sha256"]
    # Every declared block must lie inside the payload, or Float32Array would
    # read past the end in the browser.
    for block in plot["blocks"]:
        assert block["offset"] + block["length"] * 4 <= len(payload)

    flux = plot["panels"][0]["traces"][0]
    x_block = plot["blocks"][flux["x_block"]]
    wave = np.frombuffer(payload, "<f4", count=x_block["length"], offset=x_block["offset"])
    assert np.all(np.diff(wave) > 0)


def test_stale_payload_digest_is_a_conflict_not_wrong_data(client: TestClient) -> None:
    first = client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"]
    response = client.get(f"/api/object/{first}/data?v=deadbeef")
    assert response.status_code == 409


def test_payload_may_be_fetched_without_a_digest(client: TestClient) -> None:
    first = client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"]
    assert client.get(f"/api/object/{first}/data").status_code == 200


def test_unknown_object_is_404(client: TestClient) -> None:
    assert client.get("/api/object/nope").status_code == 404
    assert client.get("/api/object/nope/data").status_code == 404


def test_index_page_and_static_assets_are_served(client: TestClient) -> None:
    assert "<div id=\"plot\">" in client.get("/").text
    for asset in ("app.js", "plot.js", "expr.js", "vendor/uPlot.iife.min.js"):
        assert client.get(f"/static/{asset}").status_code == 200


def test_repeated_requests_are_served_from_cache_unchanged(client: TestClient) -> None:
    first = client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"]
    a = client.get(f"/api/object/{first}").json()
    b = client.get(f"/api/object/{first}").json()
    assert a == b


def test_no_endpoint_accepts_a_view_state_parameter(client: TestClient) -> None:
    forbidden = {"xmin", "xmax", "ymin", "ymax", "zoom", "wavelength", "position", "vline", "x"}
    paths = client.app.openapi()["paths"]
    assert "/api/object/{object_id}" in paths, "route list looks wrong"

    for path, operations in paths.items():
        assert not (set(path.strip("/").split("/")) & forbidden), f"{path} is a view-state path"
        for method, operation in operations.items():
            names = {p["name"] for p in operation.get("parameters", [])}
            assert not (names & forbidden), f"{method.upper()} {path} takes view state: {names}"


# --------------------------------------------------------------------------
# a multipanel project, end to end
# --------------------------------------------------------------------------


@pytest.fixture
def panel_client(make_project: ProjectFactory) -> TestClient:
    config = make_project(name="grid", plotter=PANEL_PLOTTER)
    with open_client(config) as test_client:
        yield test_client


def test_a_multipanel_object_serves_a_grid_and_one_payload(panel_client: TestClient) -> None:
    """The whole chain: loader, plotter, serialization, startup check, HTTP."""
    first = panel_client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"]
    body = panel_client.get(f"/api/object/{first}").json()
    assert body.get("error") is None
    plot = body["plot"]

    assert [(p["row"], p["col"]) for p in plot["panels"]] == [(0, 0), (1, 0)]
    assert [p["ylabel"] for p in plot["panels"]] == ["flux", "sigma"]
    assert [p["height"] for p in plot["panels"]] == [1.0, 0.4]
    # Stacked panels move together in x by default, which is what makes a
    # feature and its uncertainty line up pixel for pixel.
    assert [p["share_x"] for p in plot["panels"]] == [0, 0]

    # The wavelength grid is one block, not one per panel.
    x_blocks = {t["x_block"] for p in plot["panels"] for t in p["traces"]}
    assert len(x_blocks) == 1

    payload = panel_client.get(
        f"/api/object/{first}/data?v={plot['payload_sha256']}"
    ).content
    assert len(payload) == plot["payload_bytes"]
    assert hashlib.sha256(payload).hexdigest() == plot["payload_sha256"]
    for block in plot["blocks"]:
        assert block["offset"] + block["length"] * 4 <= len(payload)


def test_a_group_can_span_panels_without_changing_what_is_recorded(
    panel_client: TestClient,
) -> None:
    """A marker is a number in data space; a panel is only a window onto it.

    The group's lines are drawn in different panels, but the group still carries
    one redshift and the form still binds to it by id — so nothing downstream of
    the plot knows that panels exist.
    """
    first = panel_client.get("/api/objects?offset=0&limit=1").json()["objects"][0]["id"]
    plot = panel_client.get(f"/api/object/{first}").json()["plot"]

    group = plot["groups"][0]
    assert [line["panels"] for line in group["lines"]] == [[0], [1]]
    # One z for both, and the readout that derives it is unchanged.
    assert group["z"] > 0
    assert group["readout"][0]["expr"] == "z"
    # A vline that named no panels is drawn in both.
    assert plot["vlines"][0]["panels"] == [0, 1]

    recorded = panel_client.post(
        "/api/result",
        json={"kind": "submit", "object_id": first, "form": {"quality": "good", "z_vi": 2.5}},
    )
    assert recorded.status_code == 200
    answered = panel_client.get(f"/api/goto-id/{first}").json()
    assert answered["recorded"]["form"] == {"quality": "good", "z_vi": 2.5}
