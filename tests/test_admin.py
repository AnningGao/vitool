"""The manager's views: results, disagreement, inspector stats, export."""

from __future__ import annotations

import csv
import io

import pytest

from vi.api.admin import _disagreements
from vi.app import create_app

from .conftest import DEFAULT_TOML, ProjectFactory, make_users, signed_in

FIELDS = ["quality", "z_vi"]


@pytest.fixture
def app(make_project: ProjectFactory, demo_fits: object):  # type: ignore[no-untyped-def]
    toml = DEFAULT_TOML.format(name="t", data_path=demo_fits, extra_data="") + (
        "\n[assignment]\ninspections = 2\n"
    )
    config = make_project(toml=toml)
    make_users(config, ("ana", "inspector"), ("ben", "inspector"), ("mgr", "manager"))
    application = create_app(config.root, auth_required=True)
    application.state.test_config = config
    try:
        yield application
    finally:
        application.state.store.close()
        application.state.runtime.close()


def record(client, object_id: str, quality: str, z: float) -> None:  # type: ignore[no-untyped-def]
    client.post(
        "/api/result",
        json={"kind": "submit", "object_id": object_id, "form": {"quality": quality, "z_vi": z}},
    )


# --------------------------------------------------------------------------
# disagreement, as a pure function
# --------------------------------------------------------------------------


def rows(*entries: tuple[str, str, dict]) -> list[dict]:
    return [
        {"object_id": obj, "user": user, "form": form, "ts": "", "event_id": 0}
        for obj, user, form in entries
    ]


def test_agreement_is_not_a_disagreement() -> None:
    same = rows(
        ("a", "ana", {"quality": "good", "z_vi": 2.0}),
        ("a", "ben", {"quality": "good", "z_vi": 2.0}),
    )
    assert _disagreements(same, FIELDS) == []


def test_one_inspection_is_not_a_disagreement() -> None:
    # Nothing to compare against; the object simply is not done yet.
    assert _disagreements(rows(("a", "ana", {"quality": "good", "z_vi": 2.0})), FIELDS) == []


def test_a_differing_field_is_reported_with_both_answers() -> None:
    out = _disagreements(
        rows(
            ("a", "ana", {"quality": "good", "z_vi": 2.0}),
            ("a", "ben", {"quality": "bad", "z_vi": 2.0}),
        ),
        FIELDS,
    )
    assert len(out) == 1
    assert [field["field"] for field in out[0]["fields"]] == ["quality"]
    assert out[0]["fields"][0]["values"] == {"ana": "good", "ben": "bad"}
    assert "spread" not in out[0]["fields"][0], "a category has no spread"


def test_a_numeric_field_reports_how_far_apart() -> None:
    out = _disagreements(
        rows(
            ("a", "ana", {"quality": "good", "z_vi": 2.3558}),
            ("a", "ben", {"quality": "good", "z_vi": 1.8129}),
        ),
        FIELDS,
    )
    field = out[0]["fields"][0]
    # "2.35 vs 2.36" and "2.35 vs 1.81" are different kinds of disagreement and
    # only one of them needs a manager's attention.
    assert field["field"] == "z_vi"
    assert field["spread"] == pytest.approx(0.5429)


def test_a_missing_answer_counts_as_different() -> None:
    out = _disagreements(
        rows(("a", "ana", {"quality": "good"}), ("a", "ben", {"quality": "good", "z_vi": 2.0})),
        FIELDS,
    )
    assert out[0]["fields"][0]["field"] == "z_vi"
    assert out[0]["fields"][0]["values"] == {"ana": None, "ben": 2.0}


# --------------------------------------------------------------------------
# through the API
# --------------------------------------------------------------------------


def test_results_are_filterable(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=2) as ana, signed_in(app, "ben", "ben", size=2) as ben:
        hers = ana.get("/api/me").json()["batch"]["objects"]
        his = ben.get("/api/me").json()["batch"]["objects"]
        record(ana, hers[0], "good", 2.0)
        record(ben, his[0], "bad", 1.0)

    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        assert len(mgr.get("/api/admin/results").json()["results"]) == 2
        by_user = mgr.get("/api/admin/results?user=ana").json()["results"]
        assert [row["user"] for row in by_user] == ["ana"]
        by_object = mgr.get(f"/api/admin/results?object_id={his[0]}").json()["results"]
        assert [row["user"] for row in by_object] == ["ben"]
        assert set(mgr.get("/api/admin/results").json()["users"]) == {"ana", "ben", "mgr"}


def test_the_agreement_view_finds_a_real_disagreement(app) -> None:  # type: ignore[no-untyped-def]
    # Two passes: ana records one, releases it, then ben gets the same source
    # because it still needs a second inspection.
    with signed_in(app, "ana", "ana", size=1) as ana:
        shared = ana.get("/api/me").json()["batch"]["objects"][0]
        record(ana, shared, "good", 2.3558)
    with signed_in(app, "ben", "ben", size=6) as ben:
        assert shared in ben.get("/api/me").json()["batch"]["objects"]
        record(ben, shared, "bad", 1.8129)

    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        body = mgr.get("/api/admin/agreement").json()
    assert body["compared"] == 1
    assert body["disagreeing"] == 1
    fields = {field["field"] for field in body["disagreements"][0]["fields"]}
    assert fields == {"quality", "z_vi"}


def test_repeatedly_skipped_sources_are_surfaced(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=1) as ana:
        shared = ana.get("/api/me").json()["batch"]["objects"][0]
        ana.post("/api/result", json={"kind": "skip", "object_id": shared, "reason": "noisy"})
    with signed_in(app, "ben", "ben", size=6) as ben:
        ben.post("/api/result", json={"kind": "skip", "object_id": shared, "reason": "artefact"})

    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        skipped = mgr.get("/api/admin/agreement").json()["repeatedly_skipped"]
    # A source everyone passes on usually says something about the source.
    assert skipped and skipped[0]["object_id"] == shared
    assert skipped[0]["inspectors"] == 2


def test_inspector_stats(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=3) as ana:
        held = ana.get("/api/me").json()["batch"]["objects"]
        record(ana, held[0], "good", 2.0)
        ana.post("/api/result", json={"kind": "skip", "object_id": held[1]})

        with signed_in(app, "mgr", "mgr", size=1) as mgr:
            body = mgr.get("/api/admin/inspectors").json()
            stats = {row["name"]: row for row in body["inspectors"]}
    assert stats["ana"]["recorded"] == 1
    assert stats["ana"]["skipped"] == 1
    assert stats["ana"]["holding"] == 3, "the whole batch is still leased to her"
    assert stats["ana"]["signed_in"] is True
    assert stats["ben"]["recorded"] == 0
    assert stats["ben"]["signed_in"] is False


def test_csv_export_carries_the_catalog_columns(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=2) as ana:
        held = ana.get("/api/me").json()["batch"]["objects"]
        record(ana, held[0], "good", 2.3558)

    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        response = mgr.get("/api/admin/export?format=csv")
    assert response.status_code == 200
    assert "text/csv" in response.headers["content-type"]

    table = list(csv.DictReader(io.StringIO(response.text)))
    assert len(table) == 1
    row = table[0]
    assert row["user"] == "ana"
    assert row["object_id"] == held[0]
    assert row["quality"] == "good"
    assert float(row["z_vi"]) == pytest.approx(2.3558)
    # Without the catalog columns the export cannot be joined back to the survey.
    assert row["Z"] and row["SNR"]


def test_an_unknown_export_format_is_refused(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        assert mgr.get("/api/admin/export?format=xlsx").status_code == 422


def test_reverting_a_record_that_is_not_there(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        held = mgr.get("/api/me").json()["batch"]["objects"][0]
        response = mgr.post("/api/admin/revert", json={"user": "ana", "object_id": held})
    assert response.status_code == 409
    assert "nothing recorded" in response.json()["detail"]
