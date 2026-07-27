# 2. All plugin code runs on one serialized worker thread

Date: 2026-07-24
Status: Accepted

## Context

The server is asynchronous (FastAPI on uvicorn), but everything a project's
`loader.py` does is blocking: cfitsio reads, numpy arithmetic.

Reading a single spectrum out of a survey file means seeking into something
tens of gigabytes large. Reopening it per object costs far more than the read
itself, so the
`fitsio.FITS` handles are pooled and kept open — and cfitsio handles are **not
thread-safe**. Two threads reading rows through one handle can interleave the
seek and the read and quietly return the wrong bytes.

Quietly returning the wrong bytes is the worst failure this system can have. An
inspector cannot tell a mis-served spectrum from a real one; they would record a
judgement about object A against object B's data, and nothing downstream would
ever reveal it.

Alternatives considered:

- **Call the plugins inline in the async handler.** Fewest moving parts, and
  fine for one local user. But a slow read blocks every other request on the
  event loop, and it is precisely the thing Phase 2's prefetch would have to
  unpick.
- **A pool of N worker threads with one lock per open file.** More throughput,
  and it introduces genuine concurrency in the one place where a subtle bug is
  invisible.

## Decision

Every call into project code — `load()`, `plot()`, and the serialization of the
resulting `PlotSpec` — runs on a **single dedicated worker thread**, reached
through a one-worker executor. The event loop is never blocked, and the FITS
handle cache is only ever touched from that one thread. This holds no matter who
asks: the blocking entry point used by the CLI and the startup self-check
dispatches through the same worker rather than running inline.

## Consequences

The handle cache needs no internal synchronisation, and no plugin author has to
think about thread safety. `loader.py` may use whatever non-reentrant library it
likes.

Throughput is one object at a time. At the measured few milliseconds per object that is a
ceiling of roughly 100–300 objects per second, against a demand of a handful of
inspectors clicking "next" every few seconds. If that ever becomes the
constraint, the fix is one worker thread *per open file*, not a shared pool.

Phase 2's prefetch queues onto the same worker and inherits the property for
free. The payload cache in front of it is a pure cache — it holds no state of
record and may be dropped at any point without changing what the system knows.
