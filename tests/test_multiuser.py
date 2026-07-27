"""The Phase 3 acceptance criterion (``docs/explanation/original-spec.md`` §12).

*Two browsers, two users, simultaneous annotation, no interference; manager can
see and revert either user's records.*
"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.db import connect
from vi.store import rebuild_from_log

from .conftest import DEFAULT_TOML, ProjectFactory, make_users, signed_in


@pytest.fixture
def project(make_project: ProjectFactory, demo_fits: object):  # type: ignore[no-untyped-def]
    """A campaign needing two inspections, with two inspectors and a manager."""
    toml = DEFAULT_TOML.format(name="t", data_path=demo_fits, extra_data="") + (
        "\n[assignment]\ninspections = 2\n"
    )
    config = make_project(toml=toml)
    make_users(config, ("ana", "inspector"), ("ben", "inspector"), ("mgr", "manager"))
    return config


@pytest.fixture
def app(project):  # type: ignore[no-untyped-def]
    """One application per test, closed once at the end.

    Shared by every signed-in client in the test, because they are all meant to
    be talking to the same running server.
    """
    application = create_app(project.root, auth_required=True)
    try:
        yield application
    finally:
        application.state.store.close()
        application.state.runtime.close()


def answer(client: TestClient, object_id: str, quality: str, z: float) -> int:
    return client.post(
        "/api/result",
        json={"kind": "submit", "object_id": object_id, "form": {"quality": quality, "z_vi": z}},
    ).status_code


def test_two_inspectors_work_at_once_without_interference(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=3) as ana, signed_in(app, "ben", "ben", size=3) as ben:
        hers = ana.get("/api/me").json()["batch"]["objects"]
        his = ben.get("/api/me").json()["batch"]["objects"]
        assert not set(hers) & set(his), "the two batches must be disjoint"

        # Interleave their work, the way two people actually would.
        for a_id, b_id in zip(hers, his, strict=True):
            assert answer(ana, a_id, "good", 2.0) == 200
            assert answer(ben, b_id, "bad", 1.0) == 200

        # Each sees only their own answers and their own position.
        for client, own, other in ((ana, hers, his), (ben, his, hers)):
            for object_id in own:
                position = client.get(f"/api/goto/{own.index(object_id)}").json()
                assert position["recorded"] is not None
            assert client.get("/api/me").json()["progress"]["answered"] == 3
            assert not set(client.get("/api/me").json()["batch"]["objects"]) & set(other)


def test_neither_can_touch_the_others_work(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=3) as ana, signed_in(app, "ben", "ben", size=3) as ben:
        his = ben.get("/api/me").json()["batch"]["objects"]
        # ana holds no lease on ben's sources, so she cannot record against them.
        assert answer(ana, his[0], "good", 2.0) == 409


def test_simultaneous_submissions_are_all_recorded(app, project) -> None:  # type: ignore[no-untyped-def]
    """Both inspectors pressing record at the same instant must both land.

    Three each, not four: a source is leased to one person at a time even when
    the target is two inspections, so with six sources the two batches split
    them rather than overlapping. The second inspection comes on a later pass,
    once the first lease has ended.
    """
    with signed_in(app, "ana", "ana", size=3) as ana, signed_in(app, "ben", "ben", size=3) as ben:
        hers = ana.get("/api/me").json()["batch"]["objects"]
        his = ben.get("/api/me").json()["batch"]["objects"]
        barrier = threading.Barrier(2)
        codes: dict[str, list[int]] = {"ana": [], "ben": []}

        def work(client: TestClient, objects: list[str], who: str) -> None:
            barrier.wait()
            for object_id in objects:
                codes[who].append(answer(client, object_id, "good", 2.0))

        threads = [
            threading.Thread(target=work, args=(ana, hers, "ana")),
            threading.Thread(target=work, args=(ben, his, "ben")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert codes["ana"] == [200] * 3
        assert codes["ben"] == [200] * 3

    store = connect(project.store.db)
    try:
        recorded = store.execute("SELECT COUNT(*) AS n FROM results").fetchone()["n"]
    finally:
        store.close()
    assert recorded == 6, "every judgement survived the concurrency"


def test_a_manager_sees_and_reverts_either_inspectors_record(app) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=2) as ana, signed_in(app, "ben", "ben", size=2) as ben:
        hers = ana.get("/api/me").json()["batch"]["objects"]
        his = ben.get("/api/me").json()["batch"]["objects"]
        answer(ana, hers[0], "good", 2.0)
        answer(ben, his[0], "bad", 1.0)

        with signed_in(app, "mgr", "mgr", size=1) as mgr:
            body = mgr.get("/api/admin/results").json()
            assert {row["user"] for row in body["results"]} == {"ana", "ben"}

            for owner, object_id in (("ana", hers[0]), ("ben", his[0])):
                response = mgr.post(
                    "/api/admin/revert", json={"user": owner, "object_id": object_id}
                )
                assert response.status_code == 200

            assert mgr.get("/api/admin/results").json()["results"] == []


def test_a_managers_revert_is_attributed_to_the_manager(app, project) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=2) as ana:
        object_id = ana.get("/api/me").json()["batch"]["objects"][0]
        answer(ana, object_id, "good", 2.0)
    with signed_in(app, "mgr", "mgr", size=1) as mgr:
        mgr.post("/api/admin/revert", json={"user": "ana", "object_id": object_id})

    store = connect(project.store.db)
    try:
        rows = [
            (row["kind"], row["name"])
            for row in store.execute(
                "SELECT e.kind, u.name FROM events e JOIN users u ON u.id = e.user_id "
                "WHERE e.object_id = ? ORDER BY e.id",
                (object_id,),
            )
        ]
    finally:
        store.close()
    # The log answers both "whose judgement was it" and "who withdrew it".
    assert ("submit", "ana") in rows
    assert ("revert", "mgr") in rows


def test_the_whole_multi_user_session_rebuilds_from_the_log(
    app, project, tmp_path
) -> None:  # type: ignore[no-untyped-def]
    with signed_in(app, "ana", "ana", size=2) as ana, signed_in(app, "ben", "ben", size=2) as ben:
        answer(ana, ana.get("/api/me").json()["batch"]["objects"][0], "good", 2.0)
        answer(ben, ben.get("/api/me").json()["batch"]["objects"][0], "bad", 1.0)

    rebuilt = tmp_path / "rebuilt.sqlite"
    rebuild_from_log(project.store.log, rebuilt)
    live, copy = connect(project.store.db), connect(rebuilt)
    try:
        for table in ("users", "events", "results", "skips", "inspections"):
            a = sorted(tuple(row) for row in live.execute(f"SELECT * FROM {table}"))
            b = sorted(tuple(row) for row in copy.execute(f"SELECT * FROM {table}"))
            assert a == b, f"{table} differs after rebuild"
        # Accounts and their password hashes come back too, or nobody could sign
        # in to a restored deployment.
        names = {row["name"] for row in copy.execute("SELECT name FROM users")}
        assert names == {"ana", "ben", "mgr"}
        assert all(
            row["password_hash"] for row in copy.execute("SELECT password_hash FROM users")
        )
    finally:
        live.close()
        copy.close()
