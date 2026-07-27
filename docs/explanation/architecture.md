# Architecture

Why your plotting code runs once per object and never again, and why that is
what makes dragging a line feel instant.

Nothing here tells you to do anything. It is here so that the design stops
looking arbitrary.

---

## The problem

Two requirements pull in opposite directions.

**The plot must be freely definable in Python.** Every survey has its own idea of
what a spectrum is and what should be drawn beside it. Nobody wants to learn a
plotting DSL, and no fixed set of options survives contact with the second
project.

**Interaction must be instant.** An inspector dragging a line across a spectrum
is making a judgement with their eyes. If the numbers lag behind the pointer by
even a tenth of a second, the judgement gets harder and slower, and a campaign is
thousands of these.

The obvious way to satisfy the first — call back into Python whenever the user
does something — destroys the second. A round trip to the server is tens of
milliseconds at best, and there are dozens of them in one drag.

## The resolution

Your code runs **exactly once per object** and produces a *declarative
description* of the plot:

```
loader.py  →  plotter.py  →  PlotSpec  →  JSON + float32 payload  →  browser
(once per object, server-side)                                        │
                                                                      ▼
                                          zoom, drag, readouts — no requests
```

The browser receives that description and **owns every subsequent interaction**.
Dragging a line, zooming, watching a redshift update: none of them ask the server
for anything, because none of them need anything the browser does not already
have.

The key realisation is that **zooming and dragging recompute nothing.** They
change which part of an already-loaded array is visible and where a marker is
drawn. Neither is a data question, so neither needs Python.

> If you ever find yourself adding an endpoint that recomputes a plot in response
> to a UI gesture, stop — the architecture has been lost.

See [ADR 0001](../adr/0001-client-owned-view-state.md).

## The one hard part: derived numbers

A readout showing a redshift is not in the arrays. It is a *function* of where
the line currently is:

```
z = x / 1215.67 - 1
```

That has to be evaluated on every mouse-move, which means it has to be evaluated
in the browser. But it must be authored in Python, next to the line it belongs
to.

So it is declared as a **string**:

```python
Readout(label="z", expr="x/1215.67 - 1", fmt=".4f")
```

A small parser evaluates it client-side. The grammar is deliberately tiny —
arithmetic, parentheses, five functions, three variables — and there is **no
`eval` and no `new Function`** on either side. The same grammar is implemented
twice, once in Python for validation and once in JavaScript for evaluation, and
[one shared table of test cases](../../tests/expr_cases.json) is what stops them
drifting apart.

Every expression is parsed **when the project loads**, so a typo fails before an
inspector ever sees the page rather than on the object where it first matters.

## What this buys

* **Dragging is a sub-millisecond operation**, because it is arithmetic on arrays
  already in memory.
* **The server does almost nothing** while inspection is happening. One request
  for the object, one for its payload, then silence until the judgement.
* **The plot is arbitrary Python.** No plotting DSL, no fixed options.
* **A slow network degrades gracefully**: moving between objects is slower, but
  working on the one in front of you is unaffected.

## What it costs

* **Interactions that genuinely need Python are impossible.** Refitting a
  continuum in response to a dragged region, for instance, would need a different
  design. This has not come up, and if it did the right answer would probably be
  to precompute the alternatives in `plotter.py`.
* **Two implementations of one expression grammar**, which could drift. The
  shared test table is the guard.

## Two supporting decisions

**One plugin thread, serialized.** Your `loader.py` runs in a single dedicated
worker thread, one object at a time. Not for simplicity: the FITS library's file
handles are not safe to use from several threads at once, and a pooled handle
being read concurrently produces corrupt arrays rather than an error. Serializing
is what makes handle pooling safe, and pooling is what makes opening one spectrum
out of a very large file fast. See
[ADR 0002](../adr/0002-serialized-plugin-thread.md).

**Objects are rendered ahead of the cursor.** A small cache renders the next few
objects while the inspector is looking at the current one, so pressing `]` shows
a spectrum immediately. It is a pure cache: it holds nothing of record, and
dropping it changes nothing the system knows.

## Related

* [ADR 0001: client-owned view state](../adr/0001-client-owned-view-state.md)
* [ADR 0002: the serialized plugin thread](../adr/0002-serialized-plugin-thread.md)
* [The record](the-record.md) — the other half of the design
* [Reference: the plot specification](../reference/plotspec.md)
