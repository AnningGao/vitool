# 4. Work is leased in batches on request, not dealt in advance

Date: 2026-07-25
Status: Accepted (supersedes the static-assignment part of Phase 2)

## Context

Phase 2 dealt every object to every inspector when the project started, and
recomputed that deal whenever the account list changed. With one inspector this
was invisible. With several it has two problems, and the second is worse than
the first.

The obvious one: adding an inspector part-way through a campaign re-deals
everybody's list, so an inspector's place in their own queue means something
different from one day to the next.

The real one: a static deal cannot express *how much work somebody intends to
do*. An inspector with twenty minutes and an inspector with an afternoon get the
same 4,000-object list, and neither the tool nor the manager can tell whether an
untouched object is unclaimed or merely sitting in a list somebody abandoned.

## Decision

Nothing is allocated when a project is created or when an account is added. A
logged-in inspector **asks for a batch of N sources**, N being theirs to choose,
works through it, and decides whether to take another.

A source is offered to an inspector when it has not reached the project's
inspection target, nobody else holds it, and that inspector has not already
judged it. Among those, the order is:

1. sources they have **not skipped** before, ahead of ones they have;
2. then **fewest inspections completed** — with a target of two, a source at
   zero outranks one at one, so a campaign fills in evenly instead of finishing
   some sources while others sit untouched;
3. then campaign rank, which for an `id_list` project is the order somebody
   deliberately wrote.

A skipped source is **deprioritised, not excluded**. It comes back round once
everything else available to that inspector is exhausted, and the page says so
when it does. The alternative — retiring it from that inspector permanently —
would let a source that several people skip vanish below its target with nobody
noticing; the admin view surfaces repeatedly-skipped sources instead.

**Any session ending releases the lease**: logout, expiry, an idle timeout, or a
server restart. The unfinished remainder goes back to the pool.

**Presence is a heartbeat, not a goodbye.** The commonest way an inspector stops
working is closing the tab, and that sends nothing: HTTP has no "the browser is
gone". The events that come closest — `pagehide`, `beforeunload` — fire just as
readily on a reload, so releasing a batch on them would scatter it every time
somebody pressed F5, and neither fires at all when the machine dies. So the open
page states presence positively, every 20s, and `[batch] lease_grace_seconds` of
silence ends the lease (`vi/batch.py:release_stale`). Closing a tab, quitting the
browser, a dropped network and a power cut are then all the same event, because
from the server they are: nobody is asking for spectra any more.

The sweep runs on sign-in, on a batch request and on each heartbeat rather than
from a background timer — those are exactly the moments somebody needs work, and
it costs no scheduler, no second thread and no second connection. Resolving the
session refreshes `last_seen_ts` *before* the sweep reads it, so a page can never
evict itself. Under `--no-auth` there are no sessions at all, so the sweep is
skipped entirely rather than treating the sole local inspector as absent.

## Consequences

The pool is always an honest picture of what needs doing. There is no state in
which a source is neither done nor available because somebody who left still
nominally owns it.

Adding an inspector needs no re-dealing and no restart — the new account simply
starts appearing in the pool's candidate set. That is what makes `vitool adduser`
safe to run against a live server, which in turn is why `EventLog.append` had to
become multi-process safe (`vi/eventlog.py`).

**Two things follow that are worth stating plainly, because they undo Phase 2
promises.**

*Resume is no longer exact.* Phase 2's acceptance included resuming at exactly
the right object after a kill. A restart now releases leases by design, so an
inspector signs in and takes a fresh batch instead. Their recorded answers are
untouched; only the unfinished lease is scattered back. `tests/test_crash_resume.py`
was rewritten around this: what survives a crash is the *record*, not the
position.

*The `cursor` event kind left the log.* A position inside a batch is meaningless
once that batch is gone, so logging it would preserve a pointer to nothing and
bury the judgements in navigation noise. The `cursor` table remains as ephemeral
state, which is enough to survive a browser reload — the only interruption the
position now outlives.

Allocation is read-then-write, so it needs mutual exclusion. It has three
layers, and the middle one is the one that is easy to get wrong: a process-wide
lock (because every request in this server shares **one** SQLite connection, and
`BEGIN IMMEDIATE` on a shared connection puts two threads in the *same*
transaction rather than separating them), `BEGIN IMMEDIATE` on top of that for
separate processes, and a `UNIQUE` constraint on `assignments.object_id` as the
backstop. The first version had only the transaction; the concurrency test
failed on the constraint, which is exactly what it is there for.
