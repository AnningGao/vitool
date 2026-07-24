"""Assignment, cursor and prefetch consistency (``demand.md`` §8)."""

from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vi import assign
from vi.app import create_app
from vi.assign import assign_objects
from vi.db import connect
from vi.prefetch import Prefetcher
from vi.store import rebuild_from_log

from .conftest import DEFAULT_TOML, ProjectFactory

USERS = [(1, "ana"), (2, "ben"), (3, "cara"), (4, "dee")]
OBJECTS = [f"obj{i:02d}" for i in range(12)]


@pytest.mark.parametrize("inspections", [1, 2, 3, 4])
def test_every_object_gets_the_requested_number_of_inspectors(inspections: int) -> None:
    assignments = assign_objects(OBJECTS, USERS, inspections=inspections, order="index")
    per_object: dict[str, int] = dict.fromkeys(OBJECTS, 0)
    for assignment in assignments:
        for object_id in assignment.object_ids:
            per_object[object_id] += 1
    assert set(per_object.values()) == {inspections}


def test_more_inspections_than_users_gives_everyone_everything() -> None:
    # The target cannot be met; the honest response is for each of the users
    # that exist to see every object, and for the counts to show the shortfall.
    assignments = assign_objects(OBJECTS, USERS[:2], inspections=5, order="index")
    assert all(set(a.object_ids) == set(OBJECTS) for a in assignments)


def test_the_load_is_spread_evenly() -> None:
    assignments = assign_objects(OBJECTS, USERS, inspections=2, order="index")
    sizes = {len(a.object_ids) for a in assignments}
    assert sizes == {len(OBJECTS) * 2 // len(USERS)}


def test_index_order_preserves_the_campaign_ranking() -> None:
    assignments = assign_objects(OBJECTS, USERS[:1], inspections=1, order="index")
    # An id_list is usually rank-ordered; shuffling it by default would throw
    # that away silently.
    assert list(assignments[0].object_ids) == OBJECTS


def test_shuffle_is_stable_per_user_and_differs_between_users() -> None:
    first = assign_objects(OBJECTS, USERS, inspections=4, order="shuffle")
    again = assign_objects(OBJECTS, USERS, inspections=4, order="shuffle")
    assert [a.object_ids for a in first] == [a.object_ids for a in again]
    assert first[0].object_ids != first[1].object_ids
    assert set(first[0].object_ids) == set(first[1].object_ids)


def test_assignment_is_deterministic_across_restarts(make_project: ProjectFactory) -> None:
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        first = [client.get(f"/api/goto/{i}").json()["object_id"] for i in range(6)]
    with TestClient(create_app(config.root)) as client:
        second = [client.get(f"/api/goto/{i}").json()["object_id"] for i in range(6)]
    assert first == second


# --------------------------------------------------------------------------
# navigation
# --------------------------------------------------------------------------


def test_interleaved_navigation_presents_exactly_the_assignment_set(
    make_project: ProjectFactory,
) -> None:
    """§8: forward, backward and skips interleaved must not drop or double-show.

    The prefetcher is running throughout, which is the point: a refill racing a
    backward navigation must not be able to change what is presented, because
    the cache holds no state of record.
    """
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        total = client.get("/api/resume").json()["total"]
        assigned = {client.get(f"/api/goto/{i}").json()["object_id"] for i in range(total)}
        client.get("/api/goto/0")

        seen: list[str] = [client.get("/api/resume").json()["object_id"]]
        moves = [1, 1, -1, 1, 1, 1, -1, -1, 1, 1, 1, 1, -1, 1, 1]
        for step in moves:
            body = client.get("/api/next" if step > 0 else "/api/prev").json()
            seen.append(body["object_id"])
            if step > 0 and body["order_index"] % 2 == 0:
                client.post(
                    "/api/result",
                    json={"kind": "skip", "object_id": body["object_id"]},
                )
                seen.append(client.get("/api/resume").json()["object_id"])

        assert set(seen) <= assigned
        assert None not in seen
        # Walking the whole list end to end still yields each object exactly once.
        client.get("/api/goto/0")
        walk = [client.get("/api/resume").json()["object_id"]]
        while not client.get("/api/resume").json()["at_end"]:
            walk.append(client.get("/api/next").json()["object_id"])
        assert len(walk) == len(set(walk)) == total
        assert set(walk) == assigned


def test_the_cursor_clamps_rather_than_wrapping(make_project: ProjectFactory) -> None:
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        total = client.get("/api/resume").json()["total"]
        client.get(f"/api/goto/{total - 1}")
        end = client.get("/api/next").json()
        assert end["order_index"] == total - 1
        assert end["at_end"] is True

        client.get("/api/goto/0")
        start = client.get("/api/prev").json()
        assert start["order_index"] == 0
        assert start["at_start"] is True


def test_resume_returns_the_last_position(make_project: ProjectFactory) -> None:
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        client.get("/api/next")
        client.get("/api/next")
        expected = client.get("/api/resume").json()
    with TestClient(create_app(config.root)) as client:
        assert client.get("/api/resume").json()["order_index"] == expected["order_index"]
        assert client.get("/api/resume").json()["object_id"] == expected["object_id"]


def test_prefetch_warms_the_cache_without_being_consulted(
    make_project: ProjectFactory,
) -> None:
    config = make_project()
    app = create_app(config.root)
    runtime = app.state.runtime
    with TestClient(app) as client:
        conn = app.state.store.conn
        ahead = client.get("/api/goto/0").json()["object_id"]
        # The plugin worker is a single FIFO thread, so waiting on any job means
        # every job queued before it — the prefetch — has already run.
        runtime.render_blocking(ahead)

        nxt = assign.object_at(conn, app.state.store.user("local").id, 1)
        assert runtime.is_cached(nxt), "the object ahead of the cursor should be warm"

        # ... and the cache is nonetheless a pure cache: dropping it changes
        # nothing that navigation reports.
        before = client.get("/api/goto/1").json()
        runtime.clear_cache()
        after = client.get("/api/goto/1").json()
        assert before == after


class _NeverFinishes:
    """A runtime whose renders stay pending until the test releases them.

    Real renders take a couple of milliseconds, so "still in flight" is not
    something a test can observe by racing it. Holding the futures open makes
    the deduplication deterministic instead of occasionally true.
    """

    def __init__(self) -> None:
        self.futures: list[Future[object]] = []

    def submit(self, object_id: str) -> Future[object]:
        future: Future[object] = Future()
        self.futures.append(future)
        return future

    def finish(self) -> None:
        for future in self.futures:
            future.set_result(None)
        self.futures.clear()


def test_prefetch_does_not_queue_an_object_twice(make_project: ProjectFactory) -> None:
    config = make_project()
    app = create_app(config.root)
    with TestClient(app):
        conn = app.state.store.conn
        user_id = app.state.store.user("local").id
        runtime = _NeverFinishes()
        prefetcher = Prefetcher(runtime, depth=3)

        first = prefetcher.schedule(conn, user_id, 0)
        assert len(first) == 3
        # Re-scheduling while those renders are in flight must not queue them
        # again: the work is already happening, and a single worker thread means
        # duplicates would delay the object the inspector is waiting for.
        assert prefetcher.schedule(conn, user_id, 0) == []

        runtime.finish()
        assert prefetcher.schedule(conn, user_id, 0) == first, "requeuable once drained"


def test_prefetch_stops_at_the_end_of_the_list(make_project: ProjectFactory) -> None:
    config = make_project()
    app = create_app(config.root)
    with TestClient(app):
        conn = app.state.store.conn
        user_id = app.state.store.user("local").id
        total = int(conn.execute("SELECT COUNT(*) AS n FROM assignments").fetchone()["n"])
        assert app.state.prefetcher.schedule(conn, user_id, total - 1) == []


def test_reindexing_extends_the_assignment_without_losing_results(
    make_project: ProjectFactory, demo_fits: Path, tmp_path: Path
) -> None:
    """Assignment is derived, so a re-indexed campaign picks up new objects."""
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        first = client.get("/api/resume").json()["object_id"]
        client.post(
            "/api/result",
            json={"kind": "submit", "object_id": first, "form": {"quality": "good", "z_vi": 2.0}},
        )
        total_before = client.get("/api/resume").json()["total"]

    # Restrict the campaign to three objects and rebuild the index.
    listing = config.root / "targets.txt"
    from vi.config import load_project
    from vi.demodata import demo_id_list
    from vi.indexing import build_index

    listing.write_text("\n".join(demo_id_list(demo_fits)[:3]) + "\n")
    (config.root / "project.toml").write_text(
        DEFAULT_TOML.format(
            name=config.name, data_path=demo_fits, extra_data='id_list = "targets.txt"'
        )
    )
    build_index(load_project(config.root))

    with TestClient(create_app(config.root)) as client:
        assert client.get("/api/resume").json()["total"] == 3 < total_before
        conn = connect(config.store.db)
        try:
            kept = [row["object_id"] for row in conn.execute("SELECT object_id FROM results")]
        finally:
            conn.close()
    assert kept == [first], "results outlive a re-index; only the work list changes"

    # And the log still rebuilds cleanly against the new campaign.
    assert rebuild_from_log(config.store.log, tmp_path / "rebuilt.sqlite") > 0
