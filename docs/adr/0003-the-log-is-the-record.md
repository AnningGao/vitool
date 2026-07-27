# 3. The JSONL log is the record; SQLite is a materialized view of it

Date: 2026-07-24
Status: Accepted

## Context

From Phase 2 the tool holds annotation results, which are irreplaceable human
labour. Everything else in the system is disposable: the object index rebuilds
from the FITS files in seconds, the plots re-render on demand, the prefetch cache
can be dropped mid-flight. The spec puts this first — *correctness of recorded
results > interaction latency > breadth of features > code elegance* — and
attaches its only hard requirements to it (`../explanation/original-spec.md` §7.3).

The obvious design is a SQLite database with a `results` table. The problem is
the failure mode: the most likely way to lose annotations is not disk failure,
it is a bug in *this* code issuing the wrong `UPDATE`, or a schema migration
that goes sideways two phases from now. A database is exactly as trustworthy as
the code that writes to it, and that code is going to keep changing.

## Decision

`var/events.jsonl` is the record. Every state change is an appended line. The
file is only ever opened in append mode; no code path rewrites it.

`var/vi.sqlite` is a **materialized view** — `users`, `results`, `skips` and
`inspections` are all pure functions of the log, and `vitool rebuild` recomputes
them from it. Losing the database costs nothing but the time to replay.

Three consequences follow, and each is load-bearing:

- **Log first, then SQLite.** An event reaches the file, and is flushed, before
  it reaches the database. Dying between the two leaves the line in the log and
  replay re-applies it. Dying before the log write means the event never
  happened. The reverse order would permit the one state from which work is
  actually lost: a judgement in the database that the log cannot reproduce.
- **`events` is append-only, enforced by triggers**, not by convention. A
  `BEFORE UPDATE`/`BEFORE DELETE` trigger raises. Rebuilding drops the table
  rather than clearing it, which is the only place that is allowed.
- **Corrections are appends.** A revision is a new `submit`; an undo is a
  `revert` naming the event it withdraws. Nothing is ever destroyed, so "this
  object was answered, then revised, then withdrawn, at these times, by this
  person" stays answerable — which is the whole point of an audit trail.

Phase 2 made one exception to durability, `fsync`-ing judgements but not cursor
moves. Phase 3 removed cursor events from the log entirely, so the exception
went with them: every kind now costs one `fsync`, because every kind is a fact.

The cursor was in the log at all, rather than derived as "first object without a
result", because §12 asks to *resume at exactly the right object*.

> **Superseded in Phase 3.** The batch-lease model releases leases when a
> session ends, so a position inside a batch does not outlive the batch and
> logging it would preserve a pointer to nothing. The `cursor` event kind was
> removed and the cursor became ephemeral state. See
> [0004-batch-lease-allocation.md](0004-batch-lease-allocation.md). Everything
> else in this ADR stands.

Assignments are the opposite case and are **not** replayed: they are derived
from the index, the config and the user list, so a log replayed against a
re-indexed campaign picks up the new objects instead of resurrecting the old
set.

## Consequences

Every write goes through one funnel, `RuntimeStore._append`, which does both
halves. That is not tidiness: the first version of this code had five write
paths each doing their own insert, and two of them forgot the `events` mirror.
The live database and its own rebuild disagreed, and the test comparing them is
what caught it. With one funnel that class of bug cannot recur.

The cost is a second copy of every event and a slower write path (one `fsync`
per judgement). At a few hundred objects per campaign and one judgement every
several seconds, neither is measurable.

`tests/test_eventlog.py` is the enforcement: annotate, delete `vi.sqlite`
entirely, restart, and assert every table matches — and separately, that a
`revert` survives the round trip, that the `events` triggers fire, and that a
torn final line (a crash mid-write) is skipped while damage anywhere else stops
the server rather than being appended over.
