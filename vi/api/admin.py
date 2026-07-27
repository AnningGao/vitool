"""The manager's views: who recorded what, where they disagree, and export.

The results table and revert are what the specification §12 asks for. The
disagreement view is the reason for setting ``inspections`` above 1 at all: the
counts tell you two people looked at a source, but only a comparison tells you
whether they saw the same thing.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from vi.api.deps import current_manager, get_store
from vi.store import RecordError

# Manager-only, declared once so a new admin endpoint cannot be added
# without the check.
router = APIRouter(prefix="/api/admin", dependencies=[Depends(current_manager)])

BODY = Body(...)


def _results(
    store: Any, user: str | None = None, object_id: str | None = None
) -> list[dict[str, Any]]:
    sql = (
        "SELECT r.object_id, r.event_id, r.ts, r.payload_json, u.name AS user "
        "FROM results AS r JOIN users AS u ON u.id = r.user_id"
    )
    where, params = [], []
    if user:
        where.append("u.name = ?")
        params.append(user)
    if object_id:
        where.append("r.object_id = ?")
        params.append(object_id)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY r.object_id, u.name"
    return [
        {
            "object_id": row["object_id"],
            "user": row["user"],
            "ts": row["ts"],
            "event_id": int(row["event_id"]),
            "form": json.loads(row["payload_json"]),
        }
        for row in store.conn.execute(sql, params)
    ]


@router.get("/results")
def results(
    request: Request,
    user: str = Query(""),
    object_id: str = Query(""),
) -> dict[str, Any]:
    """Every recorded judgement, filterable by inspector and by source."""
    current_manager(request)
    store = get_store(request)
    return {
        "results": _results(store, user or None, object_id or None),
        "users": [u.name for u in store.users()],
    }


def _disagreements(rows: list[dict[str, Any]], fields: list[str]) -> list[dict[str, Any]]:
    """Group results by source and report the fields inspectors answered differently.

    Numeric fields also report their spread, because "2.35 versus 2.36" and
    "2.35 versus 1.81" are different kinds of disagreement and only one of them
    needs a manager's attention.
    """
    by_object: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        by_object.setdefault(row["object_id"], []).append(row)

    out = []
    for object_id, records in sorted(by_object.items()):
        if len(records) < 2:
            continue
        differing = []
        for field in fields:
            values = [record["form"].get(field) for record in records]
            if len({json.dumps(v, sort_keys=True) for v in values}) == 1:
                continue
            entry: dict[str, Any] = {
                "field": field,
                "values": {record["user"]: record["form"].get(field) for record in records},
            }
            numbers = [v for v in values if isinstance(v, int | float)]
            if len(numbers) == len(values) and numbers:
                entry["spread"] = max(numbers) - min(numbers)
            differing.append(entry)
        if differing:
            out.append(
                {
                    "object_id": object_id,
                    "inspectors": [record["user"] for record in records],
                    "fields": differing,
                }
            )
    return out


@router.get("/agreement")
def agreement(request: Request) -> dict[str, Any]:
    """Sources more than one inspector judged, and where their answers differ.

    Also reports sources several *different* people skipped: a source everyone
    passes on usually says something about the source, not the inspectors.
    """
    current_manager(request)
    store = get_store(request)
    fields = [field.name for field in store.config.form]
    rows = _results(store)

    counts: dict[str, int] = {}
    for row in rows:
        counts[row["object_id"]] = counts.get(row["object_id"], 0) + 1
    compared = sum(1 for n in counts.values() if n >= 2)

    disagreements = _disagreements(rows, fields)
    skipped = [
        {"object_id": row["object_id"], "inspectors": int(row["n_users"]), "times": int(row["n"])}
        for row in store.conn.execute(
            "SELECT object_id, COUNT(*) AS n_users, SUM(n) AS n FROM skips "
            "GROUP BY object_id HAVING n_users >= 2 ORDER BY n_users DESC, n DESC LIMIT 100"
        )
    ]
    return {
        "compared": compared,
        "disagreeing": len(disagreements),
        "disagreements": disagreements,
        "repeatedly_skipped": skipped,
    }


@router.get("/inspectors")
def inspectors(request: Request) -> dict[str, Any]:
    """Per-inspector counts: recorded, skipped, currently held."""
    current_manager(request)
    store = get_store(request)
    rows = []
    for user in store.users():
        recorded = int(
            store.conn.execute(
                "SELECT COUNT(*) AS n FROM results WHERE user_id = ?", (user.id,)
            ).fetchone()["n"]
        )
        skipped = int(
            store.conn.execute(
                "SELECT COUNT(*) AS n FROM skips WHERE user_id = ?", (user.id,)
            ).fetchone()["n"]
        )
        held = int(
            store.conn.execute(
                "SELECT COUNT(*) AS n FROM assignments WHERE user_id = ?", (user.id,)
            ).fetchone()["n"]
        )
        online = (
            store.conn.execute(
                "SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (user.id,)
            ).fetchone()["n"]
            > 0
        )
        rows.append(
            {
                "name": user.name,
                "role": user.role,
                "recorded": recorded,
                "skipped": skipped,
                "holding": held,
                "signed_in": bool(online),
            }
        )
    return {"inspectors": rows}


@router.post("/revert")
def revert(request: Request, body: dict[str, Any] = BODY) -> dict[str, Any]:
    """Withdraw an inspector's record, on the manager's authority.

    The appended event names the manager, so the log answers "who undid this";
    replay restores the *inspector's* previous answer, because the judgement
    was theirs. Nothing is deleted.
    """
    manager = current_manager(request)
    store = get_store(request)
    object_id = str(body.get("object_id", ""))
    owner_name = str(body.get("user", ""))
    if not object_id or not owner_name:
        raise HTTPException(status_code=422, detail="object_id and user are required")
    try:
        owner = store.user(owner_name)
        event_id = store.record_revert_for(manager, owner, object_id)
    except RecordError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"event_id": event_id, "object_id": object_id, "user": owner_name}


def export_rows(store: Any) -> tuple[list[str], list[dict[str, Any]]]:
    """Every result, flattened: identity, provenance, catalog metadata, answers.

    The catalog columns come along because an export nobody can join back to
    the survey is an export nobody can analyse.
    """
    fields = [field.name for field in store.config.form]
    meta_columns = list(store.config.data.meta_columns)
    header = ["object_id", "user", "ts", "event_id", *meta_columns, *fields]

    rows = []
    for row in _results(store):
        try:
            meta = store.index.lookup(row["object_id"]).meta
        except KeyError:  # indexed away since it was recorded
            meta = {}
        rows.append(
            {
                "object_id": row["object_id"],
                "user": row["user"],
                "ts": row["ts"],
                "event_id": row["event_id"],
                **{column: meta.get(column) for column in meta_columns},
                **{field: row["form"].get(field) for field in fields},
            }
        )
    return header, rows


@router.get("/export")
def export(request: Request, fmt: str = Query("csv", alias="format")) -> StreamingResponse:
    """Download every result as CSV, or Parquet where pyarrow is installed."""
    current_manager(request)
    store = get_store(request)
    header, rows = export_rows(store)
    name = store.config.name

    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)
        return StreamingResponse(
            iter([buffer.getvalue()]),
            media_type="text/csv",
            headers={"content-disposition": f'attachment; filename="{name}-results.csv"'},
        )

    if fmt == "parquet":
        try:
            import pyarrow as pa  # type: ignore[import-not-found]
            import pyarrow.parquet as pq  # type: ignore[import-not-found]
        except ImportError as exc:
            raise HTTPException(
                status_code=501,
                detail="parquet export needs pyarrow, which is not installed; use format=csv",
            ) from exc
        table = pa.Table.from_pylist(rows) if rows else pa.table({c: [] for c in header})
        sink = io.BytesIO()
        pq.write_table(table, sink)
        return StreamingResponse(
            iter([sink.getvalue()]),
            media_type="application/octet-stream",
            headers={"content-disposition": f'attachment; filename="{name}-results.parquet"'},
        )

    raise HTTPException(status_code=422, detail=f"unknown format {fmt!r}; use csv or parquet")
