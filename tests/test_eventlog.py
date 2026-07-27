"""The event log and the rebuild that justifies calling it the record.

The specification (``docs/explanation/original-spec.md`` §7.3) requires that if
``vi.sqlite`` is lost, the whole state can be reconstructed from
``events.jsonl`` alone. These tests are that requirement.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.config import ProjectConfig
from vi.db import connect
from vi.eventlog import EventLog, LogError
from vi.store import RuntimeStore, rebuild_from_log

from .conftest import ProjectFactory, open_client

# `cursor` and `assignments` are session state, not derived from the log:
# a rebuild happens while the server is down, when nobody holds anything.
MATERIALIZED = ("users", "events", "results", "skips", "inspections")


def dump(conn: sqlite3.Connection, table: str) -> list[tuple[object, ...]]:
    return sorted(tuple(row) for row in conn.execute(f"SELECT * FROM {table}"))


def annotate(client: TestClient, n: int = 4) -> list[str]:
    """Do a realistic session: submits, a skip, a backward step, a revision, an undo."""
    ids = [o["id"] for o in client.get(f"/api/objects?offset=0&limit={n}").json()["objects"]]
    client.post(
        "/api/result",
        json={"kind": "submit", "object_id": ids[0], "form": {"quality": "good", "z_vi": 2.5}},
    )
    client.post("/api/result", json={"kind": "skip", "object_id": ids[1], "reason": "noisy"})
    client.post(
        "/api/result",
        json={"kind": "submit", "object_id": ids[2], "form": {"quality": "bad", "z_vi": 1.25}},
    )
    client.get("/api/prev")
    client.post(
        "/api/result",
        json={
            "kind": "submit",
            "object_id": ids[2],
            "form": {"quality": "uncertain", "z_vi": 1.3},
            "revise": True,
        },
    )
    client.post("/api/result", json={"kind": "revert", "object_id": ids[0]})
    return ids


def test_rebuild_from_the_log_alone_reproduces_every_table(
    make_project: ProjectFactory, tmp_path: Path
) -> None:
    config = make_project()
    with open_client(config) as client:
        annotate(client)

    rebuilt_path = tmp_path / "rebuilt.sqlite"
    count = rebuild_from_log(config.store.log, rebuilt_path)
    assert count > 0

    live = connect(config.store.db)
    rebuilt = connect(rebuilt_path)
    try:
        for table in MATERIALIZED:
            assert dump(live, table) == dump(rebuilt, table), f"{table} differs after rebuild"
        assert dump(live, "events"), "the session should have produced events"
    finally:
        live.close()
        rebuilt.close()


def test_losing_the_database_entirely_loses_nothing(
    make_project: ProjectFactory, tmp_path: Path
) -> None:
    config = make_project()
    with open_client(config) as client:
        ids = annotate(client)
        before = client.get("/api/resume").json()

    for suffix in ("", "-wal", "-shm"):
        stale = Path(str(config.store.db) + suffix)
        if stale.exists():
            stale.unlink()

    # The store rebuilds itself from the log on the next start. What has to
    # survive is the *record*. The batch does not: a restart ends every session,
    # and ending a session releases its lease, so the position `before` held is
    # not something the system promises to restore.
    assert before is not None
    with open_client(config) as client:
        # Reopening rebuilds the tables from the log; the answers are checked
        # against the record itself below, because an answered source is
        # excluded from the pool and so never appears in a fresh batch.
        assert client.get("/api/project").status_code == 200

    results = connect(config.store.db)
    try:
        recorded = {row["object_id"] for row in results.execute("SELECT object_id FROM results")}
    finally:
        results.close()
    assert ids[2] in recorded  # the revised answer survived
    assert ids[0] not in recorded  # the undone one did not come back


def test_events_table_refuses_update_and_delete(make_project: ProjectFactory) -> None:
    config = make_project()
    with open_client(config) as client:
        annotate(client)

    conn = connect(config.store.db)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE events SET kind = 'tampered' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM events WHERE id = 1")
    finally:
        conn.close()


def test_a_torn_final_line_is_survivable(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    with EventLog(path) as log:
        log.append("local", "user_add", {"name": "local", "role": "manager"})
        log.append("local", "submit", {"quality": "good"}, object_id="a")
    # A crash mid-write leaves a partial last line; that event never completed.
    with path.open("a") as handle:
        handle.write('{"id":3,"ts":"2026-01-01T00:00:00.000Z","user":"local","kind":"sub')

    with EventLog(path) as log:
        events = list(log.read())
    assert [e.id for e in events] == [1, 2]

    # ... and the next append continues after the good events, not over them.
    with EventLog(path) as log:
        assert log.append("local", "skip", {}, object_id="b").id == 3


def test_a_corrupt_line_in_the_middle_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    with EventLog(path) as log:
        log.append("local", "user_add", {"name": "local"})
        log.append("local", "submit", {"quality": "good"}, object_id="a")
    lines = path.read_text().splitlines()
    path.write_text(f"{lines[0]}\nthis is not json\n{lines[1]}\n")

    # Opening the log reads it to find the next id, so damage anywhere but the
    # torn last line stops the server from starting. That is deliberate:
    # appending to a log we cannot fully read would assign ids over history.
    with pytest.raises(LogError, match=r":2: malformed JSON"):
        EventLog(path)


def test_two_processes_can_append_to_one_log(tmp_path: Path) -> None:
    """``vitool adduser`` is expected to run against a live server.

    Two independent ``EventLog`` objects stand in for the two processes. Each
    caches its own next id, so without the lock and the size check they would
    both hand out the same one — and the log would either lose an event or grow
    a duplicate id that replay could not resolve.
    """
    path = tmp_path / "events.jsonl"
    server = EventLog(path)
    cli = EventLog(path)
    try:
        server.append("local", "user_add", {"name": "local", "role": "manager"})
        # The CLI process appends while the server holds its own handle open.
        cli.append("ben", "user_add", {"name": "ben", "role": "inspector"})
        # ... and the server carries on, without reusing an id.
        server.append("local", "submit", {"quality": "good"}, object_id="a")
        cli.append("ben", "submit", {"quality": "bad"}, object_id="b")
    finally:
        server.close()
        cli.close()

    events = list(EventLog(path).read())
    assert [event.id for event in events] == [1, 2, 3, 4]
    assert [event.user for event in events] == ["local", "ben", "local", "ben"]


def test_concurrent_appends_never_share_an_id(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    logs = [EventLog(path) for _ in range(4)]
    barrier = threading.Barrier(len(logs))

    def append(log: EventLog, name: str) -> None:
        barrier.wait()
        for i in range(5):
            log.append(name, "skip", {"reason": str(i)}, object_id=f"{name}-{i}")

    threads = [
        threading.Thread(target=append, args=(log, f"u{i}")) for i, log in enumerate(logs)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for log in logs:
        log.close()

    events = list(EventLog(path).read())
    ids = [event.id for event in events]
    # Contiguous and unique: no interleaved half-lines, no duplicated ids.
    assert sorted(ids) == list(range(1, 21))
    assert len(set(ids)) == 20


def test_replay_rejects_a_log_that_does_not_create_its_users(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_text(
        json.dumps(
            {
                "id": 1,
                "ts": "2026-01-01T00:00:00.000Z",
                "user": "ghost",
                "kind": "submit",
                "object": "a",
                "payload": {},
            }
        )
        + "\n"
    )
    with pytest.raises(LogError, match="unknown user 'ghost'"):
        rebuild_from_log(path, tmp_path / "out.sqlite")


def test_cursor_moves_are_not_logged(make_project: ProjectFactory) -> None:
    """Position is ephemeral now, so it is deliberately kept out of the record.

    Phase 2 logged every cursor move so a restart could resume exactly. Under
    the batch-lease model a restart releases the batch the position points
    into, so logging it would preserve a pointer to something that no longer
    exists — and would bury the judgements in navigation noise.
    """
    config = make_project()
    with open_client(config) as client:
        client.get("/api/next")
        client.get("/api/next")
        client.get("/api/prev")

    with EventLog(config.store.log) as log:
        kinds = {event.kind for event in log.read()}
    assert "cursor" not in kinds
    assert kinds <= {"user_add", "user_passwd", "submit", "skip", "revert"}


def test_the_log_is_append_only_across_restarts(
    make_project: ProjectFactory, tmp_path: Path
) -> None:
    config: ProjectConfig = make_project()
    with open_client(config) as client:
        annotate(client)
    first = config.store.log.read_text()

    with open_client(config) as client:
        # Something that is actually recorded — navigation is no longer logged.
        client.post(
            "/api/result",
            json={"kind": "skip", "object_id": client.get("/api/resume").json()["object_id"]},
        )
    second = config.store.log.read_text()

    assert second.startswith(first), "existing log lines must never be rewritten"
    assert len(second) > len(first)


def test_store_reopens_without_duplicating_history(make_project: ProjectFactory) -> None:
    config = make_project()
    index_holder = create_app(config.root)
    store: RuntimeStore = index_holder.state.store
    lines_before = config.store.log.read_text().count("\n")
    store.close()

    store2 = RuntimeStore(config, index_holder.state.runtime.index)
    try:
        assert config.store.log.read_text().count("\n") == lines_before
        assert store2.user("local").role == "manager"
    finally:
        store2.close()
        index_holder.state.runtime.close()
