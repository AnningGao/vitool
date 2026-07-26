"""The work pool: what it offers, in what order, and when it takes it back."""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from vi import assign, batch
from vi.app import create_app
from vi.config import ProjectConfig
from vi.indexing import ObjectIndex
from vi.store import RuntimeStore

from .conftest import DEFAULT_TOML, ProjectFactory, make_users, open_client, signed_in


@pytest.fixture
def store(make_project: ProjectFactory) -> RuntimeStore:
    config = make_project()
    index = ObjectIndex(config.index_path)
    runtime = RuntimeStore(config, index)
    runtime.ensure_user("ana", role="inspector")
    runtime.ensure_user("ben", role="inspector")
    try:
        yield runtime
    finally:
        runtime.close()
        index.close()


@pytest.fixture
def store_needing(make_project: ProjectFactory, demo_fits: object) -> object:
    """Build a store whose project needs ``n`` inspections of every source.

    The per-inspector rules only become observable above a target of 1: with a
    target of 1 a judged source leaves the pool for *everybody*, so a test can
    pass without the per-user exclusion existing at all.
    """
    made: list[tuple[RuntimeStore, ObjectIndex]] = []

    def build(n: int) -> RuntimeStore:
        toml = DEFAULT_TOML.format(name=f"n{n}", data_path=demo_fits, extra_data="") + (
            f"\n[assignment]\ninspections = {n}\n"
        )
        config = make_project(name=f"n{n}", toml=toml)
        index = ObjectIndex(config.index_path)
        runtime = RuntimeStore(config, index)
        runtime.ensure_user("ana", role="inspector")
        runtime.ensure_user("ben", role="inspector")
        made.append((runtime, index))
        return runtime

    try:
        yield build
    finally:
        for runtime, index in made:
            runtime.close()
            index.close()


@pytest.fixture
def two_pass_store(store_needing: object) -> RuntimeStore:
    """A project needing two inspections, so deficit ordering is observable."""
    return store_needing(2)  # type: ignore[operator,no-any-return]


def ids(taken: batch.Batch) -> list[str]:
    return list(taken.object_ids)


# --------------------------------------------------------------------------
# nothing is allocated in advance
# --------------------------------------------------------------------------


def test_a_new_project_allocates_nothing(store: RuntimeStore) -> None:
    assert store.conn.execute("SELECT COUNT(*) AS n FROM assignments").fetchone()["n"] == 0


def test_a_new_account_allocates_nothing(store: RuntimeStore) -> None:
    store.ensure_user("cara", role="inspector")
    assert store.conn.execute("SELECT COUNT(*) AS n FROM assignments").fetchone()["n"] == 0


# --------------------------------------------------------------------------
# ordering
# --------------------------------------------------------------------------


def test_fewest_inspections_first(two_pass_store: RuntimeStore) -> None:
    """A source nobody has done outranks one that is already half inspected."""
    store = two_pass_store
    ana, ben = store.user("ana"), store.user("ben")
    everything = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    first = everything[0]
    store.record_submit(ana, first, {"quality": "good", "z_vi": 1.0})
    batch.release_user(store.conn, ana.id)

    # `first` now has one of its two inspections; everything else has none.
    offered = ids(batch.allocate(store.conn, ben.id, store.config, 6))
    assert offered[-1] == first, f"the half-done source should come last, got {offered}"
    assert set(offered) == set(everything), "it is deprioritised, not excluded"


def test_a_source_this_inspector_skipped_comes_last(store: RuntimeStore) -> None:
    ana = store.user("ana")
    everything = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    skipped = everything[0]
    store.record_skip(ana, skipped, "too noisy")
    batch.release_user(store.conn, ana.id)

    offered = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    # Deprioritised, not excluded: it is still offered, but only after
    # everything else available to her.
    assert offered[-1] == skipped
    assert len(offered) == len(everything)


def test_a_skip_by_someone_else_does_not_deprioritise_it(store: RuntimeStore) -> None:
    ana, ben = store.user("ana"), store.user("ben")
    everything = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    store.record_skip(ana, everything[0], "")
    batch.release_user(store.conn, ana.id)

    # ben has never seen it, so for him it is an ordinary source.
    assert ids(batch.allocate(store.conn, ben.id, store.config, 6))[0] == everything[0]


def test_campaign_rank_breaks_remaining_ties(store: RuntimeStore) -> None:
    ana = store.user("ana")
    offered = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    index_order = [store.index.at(i).id for i in range(store.index.count())]
    assert offered == index_order


# --------------------------------------------------------------------------
# exclusions
# --------------------------------------------------------------------------


def test_a_source_at_target_leaves_the_pool(store: RuntimeStore) -> None:
    ana, ben = store.user("ana"), store.user("ben")
    taken = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    store.record_submit(ana, taken[0], {"quality": "good", "z_vi": 1.0})
    batch.release_user(store.conn, ana.id)
    # inspections target is 1 by default, so one judgement retires it.
    assert taken[0] not in ids(batch.allocate(store.conn, ben.id, store.config, 6))


@pytest.mark.parametrize("target", [1, 2, 3, 5])
def test_an_inspector_is_never_offered_their_own_judgement_twice(
    store_needing: object, target: int
) -> None:
    """One source, one inspector, at most once — whatever the target is set to.

    This is what makes ``[assignment] inspections = n`` mean *n distinct
    people*. The target is parametrized because at 1 the property holds for the
    wrong reason: a judged source has reached its target and leaves the pool for
    everybody, so the per-inspector exclusion is never asked to do anything. It
    is only above 1 that the source stays in circulation for others while having
    to stay out of its own inspector's way.
    """
    store = store_needing(target)  # type: ignore[operator]
    ana, ben = store.user("ana"), store.user("ben")
    taken = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    judged = taken[0]
    store.record_submit(ana, judged, {"quality": "good", "z_vi": 1.0})
    batch.release_user(store.conn, ana.id)

    assert judged not in ids(batch.allocate(store.conn, ana.id, store.config, 6))
    batch.release_user(store.conn, ana.id)
    # ...while for anyone else it is simply a source that still needs doing.
    offered_to_ben = ids(batch.allocate(store.conn, ben.id, store.config, 6))
    assert (judged in offered_to_ben) is (target > 1)


def test_her_own_judgement_is_withheld_even_when_she_has_nothing_else_to_do(
    two_pass_store: RuntimeStore,
) -> None:
    """A skip defers a source; a judgement removes it.

    The difference matters exactly when the pool runs dry, which is where a
    merely-deprioritised source would resurface. Ana has judged all six once,
    every one of them is still an inspection short of the target of two, and the
    correct answer is nonetheless that she has no work left.
    """
    store = two_pass_store
    ana, ben = store.user("ana"), store.user("ben")
    everything = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    for object_id in everything:
        store.record_submit(ana, object_id, {"quality": "good", "z_vi": 1.0})
    batch.release_user(store.conn, ana.id)

    assert batch.pool_size(store.conn, ana.id, store.config) == 0
    assert batch.allocate(store.conn, ana.id, store.config, 6).size == 0
    # The campaign is half done, not finished: all six are still ben's to do.
    assert batch.pool_size(store.conn, ben.id, store.config) == len(everything)


def test_a_batch_never_contains_the_same_source_twice(two_pass_store: RuntimeStore) -> None:
    # The candidate query joins four tables; a join that fanned out would hand
    # somebody the same spectrum twice in one sitting.
    taken = ids(batch.allocate(two_pass_store.conn, two_pass_store.user("ana").id,
                               two_pass_store.config, 6))
    assert len(taken) == len(set(taken))


def test_one_inspector_revising_is_still_one_inspection(two_pass_store: RuntimeStore) -> None:
    """Changing your mind is not a second opinion.

    Without this, an inspector could satisfy a target of two on their own by
    submitting twice, and the campaign would report a source as doubly checked
    when one person had looked at it.
    """
    store = two_pass_store
    ana = store.user("ana")
    taken = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    store.record_submit(ana, taken[0], {"quality": "good", "z_vi": 1.0})
    store.record_submit(ana, taken[0], {"quality": "bad", "z_vi": 2.0})
    batch.release_user(store.conn, ana.id)

    assert assign.inspections_done(store.conn, taken[0]) == 1
    assert taken[0] in ids(batch.allocate(store.conn, store.user("ben").id, store.config, 6))


def test_a_leased_source_is_invisible_to_everyone_else(store: RuntimeStore) -> None:
    ana, ben = store.user("ana"), store.user("ben")
    hers = set(ids(batch.allocate(store.conn, ana.id, store.config, 3)))
    his = set(ids(batch.allocate(store.conn, ben.id, store.config, 3)))
    assert not hers & his


def test_reverting_puts_a_source_back_in_the_pool(store: RuntimeStore) -> None:
    ana, ben = store.user("ana"), store.user("ben")
    taken = ids(batch.allocate(store.conn, ana.id, store.config, 6))
    store.record_submit(ana, taken[0], {"quality": "good", "z_vi": 1.0})
    store.record_revert(ana, taken[0])
    batch.release_user(store.conn, ana.id)
    # The count fell back below target, so it needs doing again.
    assert taken[0] in ids(batch.allocate(store.conn, ben.id, store.config, 6))


# --------------------------------------------------------------------------
# size
# --------------------------------------------------------------------------


def test_a_batch_is_the_size_asked_for(store: RuntimeStore) -> None:
    assert batch.allocate(store.conn, store.user("ana").id, store.config, 3).size == 3


def test_asking_for_more_than_exists_gives_what_exists(store: RuntimeStore) -> None:
    taken = batch.allocate(store.conn, store.user("ana").id, store.config, 999)
    assert taken.size == store.index.count()
    # `short` is what the UI turns into "that is all that is available", rather
    # than letting a small batch read as "the campaign is finished".
    assert taken.short is True
    assert taken.requested > taken.size


def test_the_configured_maximum_bounds_one_lease(
    make_project: ProjectFactory, demo_fits: object
) -> None:
    toml = DEFAULT_TOML.format(name="t", data_path=demo_fits, extra_data="") + (
        "\n[batch]\nsize = 2\nmax = 3\n"
    )
    config = make_project(toml=toml)
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    try:
        store.ensure_user("ana", role="inspector")
        assert batch.allocate(store.conn, store.user("ana").id, config, 100).size == 3
    finally:
        store.close()
        index.close()


def test_taking_a_new_batch_abandons_the_old_one(store: RuntimeStore) -> None:
    ana = store.user("ana")
    first = set(ids(batch.allocate(store.conn, ana.id, store.config, 4)))
    second = ids(batch.allocate(store.conn, ana.id, store.config, 2))
    held = {
        row["object_id"]
        for row in store.conn.execute(
            "SELECT object_id FROM assignments WHERE user_id = ?", (ana.id,)
        )
    }
    assert held == set(second), "only the new batch is held"
    assert len(held) == 2, "the rest of the first batch was let go"
    assert first - held, "and those went back to the pool"
    # Allocation is deterministic, so the new batch is the front of the old one.
    assert set(second) <= first


# --------------------------------------------------------------------------
# release
# --------------------------------------------------------------------------


def test_release_returns_unanswered_sources_only(store: RuntimeStore) -> None:
    ana, ben = store.user("ana"), store.user("ben")
    taken = ids(batch.allocate(store.conn, ana.id, store.config, 4))
    store.record_submit(ana, taken[0], {"quality": "good", "z_vi": 1.0})
    batch.release_user(store.conn, ana.id)

    offered = ids(batch.allocate(store.conn, ben.id, store.config, 6))
    assert taken[0] not in offered, "an answered source stays out of the pool"
    for object_id in taken[1:]:
        assert object_id in offered, "unanswered sources come back"


def test_a_restart_releases_every_lease(make_project: ProjectFactory) -> None:
    config: ProjectConfig = make_project()
    with open_client(config, size=3) as client:
        assert client.get("/api/resume").json()["object_id"] is not None
    # A restart is one of the ways a session ends, so its leases go with it.
    with TestClient(create_app(config.root)) as client:
        assert client.get("/api/resume").json()["object_id"] is None
        assert client.get("/api/me").json()["pool"] == 6


def test_an_idle_session_loses_its_lease(store: RuntimeStore) -> None:
    from vi.auth import create_session

    ana = store.user("ana")
    create_session(store.conn, ana.id, days=7)
    batch.allocate(store.conn, ana.id, store.config, 3)
    assert batch.release_idle(store.conn, idle_minutes=120) == 0, "a fresh session is not idle"

    # Age the session rather than waiting for one: an inspector who closed their
    # laptop must not keep sources out of circulation.
    store.conn.execute("UPDATE sessions SET last_seen_ts = '2020-01-01T00:00:00'")
    store.conn.commit()
    assert batch.release_idle(store.conn, idle_minutes=120) == 3
    assert batch.current_batch(store.conn, ana.id) is None


# --------------------------------------------------------------------------
# the heartbeat: closing a tab
# --------------------------------------------------------------------------
#
# A browser cannot be trusted to say goodbye — `pagehide` fires on a reload as
# readily as on a close, and nothing fires at all when the machine dies. So the
# lease follows silence instead: the open page says it is there, and stopping
# is what ends the lease. These tests age `last_seen_ts` rather than sleeping.


def quiet_for(store: RuntimeStore, seconds: int) -> None:
    """Backdate every session, as though nobody had pinged for that long."""
    from vi.auth import quiet_since

    store.conn.execute("UPDATE sessions SET last_seen_ts = ?", (quiet_since(seconds),))
    store.conn.commit()


def test_a_lease_survives_while_the_page_is_still_pinging(store: RuntimeStore) -> None:
    from vi.auth import create_session

    ana = store.user("ana")
    create_session(store.conn, ana.id, days=7)
    batch.allocate(store.conn, ana.id, store.config, 3)

    quiet_for(store, 30)  # one ping ago, at a 20s interval
    assert batch.release_stale(store.conn, grace_seconds=90) == 0
    assert batch.current_batch(store.conn, ana.id) is not None


def test_a_lease_is_released_once_the_pings_stop(store: RuntimeStore) -> None:
    from vi.auth import create_session

    ana = store.user("ana")
    create_session(store.conn, ana.id, days=7)
    batch.allocate(store.conn, ana.id, store.config, 3)

    quiet_for(store, 300)  # the tab has been closed for five minutes
    assert batch.release_stale(store.conn, grace_seconds=90) == 3
    assert batch.current_batch(store.conn, ana.id) is None
    # The session itself is untouched: she may well come back, and is still
    # signed in when she does. Only `release_idle` ends a session.
    assert store.conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 1


def test_a_second_open_browser_keeps_the_lease(store: RuntimeStore) -> None:
    """Two tabs, one closed. Staleness is per person, not per session."""
    from vi.auth import create_session

    ana = store.user("ana")
    create_session(store.conn, ana.id, days=7)
    batch.allocate(store.conn, ana.id, store.config, 3)
    quiet_for(store, 300)
    create_session(store.conn, ana.id, days=7)  # the other browser, still open

    assert batch.release_stale(store.conn, grace_seconds=90) == 0
    assert batch.current_batch(store.conn, ana.id) is not None


def test_a_lease_with_no_session_behind_it_is_released(store: RuntimeStore) -> None:
    # Not reachable through the API — but a lease whose session vanished is
    # exactly the stranded state this sweep exists to clear, and `MAX` over no
    # rows is NULL, which has to compare as "long ago" rather than as "never".
    ana = store.user("ana")
    batch.allocate(store.conn, ana.id, store.config, 3)
    assert batch.release_stale(store.conn, grace_seconds=90) == 3


def test_going_quiet_returns_the_unanswered_sources_only(store: RuntimeStore) -> None:
    from vi.auth import create_session

    ana, ben = store.user("ana"), store.user("ben")
    create_session(store.conn, ana.id, days=7)
    taken = ids(batch.allocate(store.conn, ana.id, store.config, 4))
    store.record_submit(ana, taken[0], {"quality": "good", "z_vi": 1.0})

    quiet_for(store, 300)
    assert batch.release_stale(store.conn, grace_seconds=90) == 4

    offered = ids(batch.allocate(store.conn, ben.id, store.config, 6))
    assert taken[0] not in offered, "her answer stands; the source is done"
    for object_id in taken[1:]:
        assert object_id in offered, "what she had not got to is anyone's again"


def test_the_sweep_runs_both_passes(store: RuntimeStore) -> None:
    """`sweep` exists so a caller cannot wire up one pass and forget the other."""
    from vi.auth import create_session

    ana = store.user("ana")
    create_session(store.conn, ana.id, days=7)
    batch.allocate(store.conn, ana.id, store.config, 3)

    # Quiet for hours: past the lease grace *and* past the session idle limit,
    # so both passes have something to do and each one's effect is visible.
    quiet_for(store, 3 * 3600)
    assert batch.sweep(store.conn, store.config) == 3
    assert batch.current_batch(store.conn, ana.id) is None, "release_stale did not run"
    assert (
        store.conn.execute("SELECT COUNT(*) AS n FROM sessions").fetchone()["n"] == 0
    ), "release_idle did not run"


# --------------------------------------------------------------------------
# concurrency
# --------------------------------------------------------------------------


def test_simultaneous_requests_never_share_a_source(make_project: ProjectFactory) -> None:
    """Two inspectors clicking at once must not be handed the same work.

    The allocation is one ``BEGIN IMMEDIATE`` transaction precisely so this
    cannot happen; without it both would read the same free pool and both would
    insert.
    """
    config = make_project()
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    try:
        users = []
        for name in ("ana", "ben", "cara"):
            store.ensure_user(name, role="inspector")
            users.append(store.user(name).id)

        taken: dict[int, list[str]] = {}
        barrier = threading.Barrier(len(users))

        def grab(user_id: int) -> None:
            barrier.wait()
            taken[user_id] = ids(batch.allocate(store.conn, user_id, config, 2))

        threads = [threading.Thread(target=grab, args=(uid,)) for uid in users]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        everything = [object_id for batch_ids in taken.values() for object_id in batch_ids]
        assert len(everything) == len(set(everything)), f"overlap: {everything}"
        assert len(everything) == 6
    finally:
        store.close()
        index.close()


# --------------------------------------------------------------------------
# through the API
# --------------------------------------------------------------------------


def test_navigation_stays_inside_the_batch(make_project: ProjectFactory) -> None:
    config = make_project()
    with open_client(config, size=3) as client:
        assert client.get("/api/resume").json()["total"] == 3
        seen = [client.get("/api/resume").json()["object_id"]]
        while not client.get("/api/resume").json()["at_end"]:
            seen.append(client.get("/api/next").json()["object_id"])
        assert len(seen) == len(set(seen)) == 3


def test_finishing_a_batch_is_reported(make_project: ProjectFactory) -> None:
    config = make_project()
    with open_client(config, size=2) as client:
        first = client.get("/api/resume").json()
        assert first["batch"]["finished"] is False
        client.post(
            "/api/result",
            json={"kind": "submit", "object_id": first["object_id"],
                  "form": {"quality": "good", "z_vi": 1.0}},
        )
        second = client.get("/api/resume").json()
        client.post(
            "/api/result",
            json={"kind": "skip", "object_id": second["object_id"]},
        )
        done = client.get("/api/resume").json()
        assert done["batch"] == {
            "total": 2, "answered": 1, "skipped": 1, "remaining": 0, "finished": True
        }
        assert done["pool"] == 4, "the rest of the campaign is still there to take"


def test_the_skipped_before_notice_appears_when_it_comes_round(
    make_project: ProjectFactory,
) -> None:
    config = make_project()
    with open_client(config, size=6) as client:
        held = client.get("/api/me").json()["batch"]["objects"]
        first = held[0]
        client.post("/api/result", json={"kind": "skip", "object_id": first, "reason": "noisy"})
        # Answer everything else, so the one she skipped is all that is left.
        for object_id in held[1:]:
            client.post(
                "/api/result",
                json={"kind": "submit", "object_id": object_id,
                      "form": {"quality": "good", "z_vi": 1.0}},
            )
        client.post("/api/batch", json={"size": 6})
        back = client.get("/api/resume").json()
        assert back["object_id"] == first
        assert back["skipped_before"]["reason"] == "noisy"
        assert back["skipped_before"]["n"] == 1


def test_the_batch_overview_reports_each_source_state(make_project: ProjectFactory) -> None:
    """The pane behind the `batch view` button: where you are in what you hold."""
    config = make_project()
    with open_client(config, size=4) as client:
        held = client.get("/api/me").json()["batch"]["objects"]
        client.post(
            "/api/result",
            json={"kind": "submit", "object_id": held[0],
                  "form": {"quality": "good", "z_vi": 2.0}},
        )
        client.post("/api/result", json={"kind": "skip", "object_id": held[1], "reason": "noisy"})

        body = client.get("/api/batch").json()
        rows = {row["object_id"]: row for row in body["objects"]}

    assert [row["order_index"] for row in body["objects"]] == [0, 1, 2, 3]
    assert rows[held[0]]["status"] == "inspected"
    assert rows[held[0]]["form"] == {"quality": "good", "z_vi": 2.0}
    assert rows[held[1]]["status"] == "skipped"
    assert rows[held[2]]["status"] == "pending"
    assert rows[held[3]]["status"] == "pending"
    # Catalog columns come along so the pane can be scanned by what the source
    # is, not only by its identifier.
    assert set(rows[held[0]]["meta"]) == {"Z", "SNR"}
    assert body["progress"]["answered"] == 1
    assert body["progress"]["skipped"] == 1


def test_the_overview_shows_a_judgement_over_a_stale_skip(store: RuntimeStore) -> None:
    """Records made before skipping an answered source was refused still exist.

    An answer is a stronger statement than a decision not to answer, so it wins
    the status — but the skip stays visible in the row rather than being quietly
    dropped.
    """
    ana = store.user("ana")
    held = ids(batch.allocate(store.conn, ana.id, store.config, 2))
    store.record_skip(ana, held[0], "changed my mind")
    store.record_submit(ana, held[0], {"quality": "good", "z_vi": 2.0})

    row = next(r for r in batch.batch_status(store.conn, ana.id) if r["object_id"] == held[0])
    assert row["status"] == "inspected"
    assert row["skipped"] is True


def test_the_overview_of_an_empty_batch(make_project: ProjectFactory) -> None:
    config = make_project()
    with TestClient(create_app(config.root)) as client:
        body = client.get("/api/batch").json()
    assert body["objects"] == []
    assert body["progress"]["total"] == 0


def test_two_inspectors_get_disjoint_batches_over_http(make_project: ProjectFactory) -> None:
    config = make_project()
    make_users(config, ("ana", "inspector"), ("ben", "inspector"))
    app = create_app(config.root, auth_required=True)
    with signed_in(app, "ana", "ana", size=3) as ana, signed_in(app, "ben", "ben", size=3) as ben:
        hers = {o["id"] for o in [{"id": i} for i in ana.get("/api/me").json()["batch"]["objects"]]}
        his = {o["id"] for o in [{"id": i} for i in ben.get("/api/me").json()["batch"]["objects"]]}
        assert len(hers) == len(his) == 3
        assert not hers & his


# --------------------------------------------------------------------------
# the heartbeat, over HTTP
# --------------------------------------------------------------------------


def age_sessions(app: object, seconds: int) -> None:
    """Backdate every session of a running app: nobody has pinged for a while."""
    from vi.auth import quiet_since

    conn = app.state.store.conn  # type: ignore[attr-defined]
    conn.execute("UPDATE sessions SET last_seen_ts = ?", (quiet_since(seconds),))
    conn.commit()


def test_a_ping_can_never_sweep_away_its_own_lease(make_project: ProjectFactory) -> None:
    """The ordering inside /api/ping, which is the difference between a
    heartbeat and a footgun: resolving the session refreshes ``last_seen_ts``
    before the sweep reads it. Ana has been silent for an hour here, and her own
    ping is what makes her present again — so it must not also be what evicts
    her."""
    config = make_project()
    make_users(config, ("ana", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        with signed_in(app, "ana", "ana", size=3) as ana:
            age_sessions(app, 3600)
            body = ana.post("/api/ping").json()
            assert body["holding"] is True
            assert body["released"] == 0
            assert len(ana.get("/api/me").json()["batch"]["objects"]) == 3
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_a_ping_reclaims_the_batch_of_someone_who_closed_their_tab(
    make_project: ProjectFactory,
) -> None:
    """The whole point: ana closes her tab, ben carries on, and her sources
    become his to do without anybody restarting anything."""
    config = make_project()
    make_users(config, ("ana", "inspector"), ("ben", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        with signed_in(app, "ana", "ana", size=3) as ana, \
             signed_in(app, "ben", "ben", size=1) as ben:
            hers = ana.get("/api/me").json()["batch"]["objects"]
            assert ben.get("/api/me").json()["pool"] == 2, "hers are not available yet"

            # Ana's tab is gone: no logout, no request, just silence.
            age_sessions(app, 3600)
            ben.post("/api/ping")

            assert ben.get("/api/me").json()["pool"] == 5
            # And she is told, rather than left annotating somebody else's work.
            assert ana.post("/api/ping").json()["holding"] is False
            assert ana.get("/api/resume").json()["object_id"] is None
            assert set(hers) <= set(
                ben.post("/api/batch", json={"size": 6}).json()["objects"]
            )
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_taking_a_batch_reclaims_before_it_allocates(make_project: ProjectFactory) -> None:
    """Asking for work is the other moment the pool should be swept: otherwise
    an inspector is told the campaign is empty while a departed colleague's
    lease sits there."""
    config = make_project()
    make_users(config, ("ana", "inspector"), ("ben", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        with signed_in(app, "ana", "ana", size=6) as ana, \
             signed_in(app, "ben", "ben", size=6) as ben:
            assert ben.get("/api/me").json()["batch"] is None, "ana holds all six"
            ana.get("/api/me")  # ana is the one who has been signed in longest
            age_sessions(app, 3600)
            assert ben.post("/api/batch", json={"size": 6}).json()["size"] == 6
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_a_ping_needs_a_session(make_project: ProjectFactory) -> None:
    config = make_project()
    make_users(config, ("ana", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        assert TestClient(app).post("/api/ping").status_code == 401
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_the_local_account_is_never_swept(make_project: ProjectFactory) -> None:
    """``--no-auth`` has no sessions at all, so every lease looks abandoned.

    Without the guard in `_sweep`, a single local inspector's own first
    heartbeat would take their batch away from them.
    """
    config = make_project()
    with open_client(config, size=3) as client:
        assert client.post("/api/ping").json() == {"holding": True, "released": 0}
        assert client.get("/api/resume").json()["object_id"] is not None
