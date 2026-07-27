# CONTEXT — ubiquitous language for vitool

Glossary of project terms. Definitions only — no implementation details. See
[README.md](README.md) for how to run things and [docs/adr/](docs/adr/) for the
decisions behind them.

These words are used in exactly this sense throughout the code, the tests and
the interface. Where a term is easily confused with a near neighbour — a *skip*
and a *judgement*, a *batch* and a *lease* — the definition says what the
distinction is for.

## The data being inspected

- **Object** — one thing an inspector looks at and judges: a single
  one-dimensional spectrum, identified by a text **object identifier** that is
  unique across the campaign. In the survey files this project was built
  against, an object is one *row* of a catalog table, with its flux and
  inverse variance at the same row number of other HDUs in the same file.
- **Index** — the mapping from object identifier to where that object's data
  lives (file, HDU, row) plus a few catalog columns copied alongside it. Built
  offline, entirely derived, and disposable: it can always be rebuilt from the
  source files.
- **Campaign** — the set of objects a project covers, and the order they are
  offered in. Narrowing a large survey to a campaign is what an **id list**
  does, and the order of that list is the campaign's own ranking.
- **Pool** — the sources currently available to a given inspector: not yet at
  their inspection target, not held by anyone else, and not already judged by
  that inspector. The pool is a view, not a list somebody maintains.
- **Batch** — the sources an inspector asks for and is handed at one time. They
  choose how many. Nothing is allocated before they ask.
- **Lease** — an inspector's hold on the sources in their batch. It makes them
  invisible to everyone else, and it ends when they stop working — by signing
  out, a server restart, session expiry, or going quiet. Whatever is unfinished
  returns to the pool.
- **Heartbeat** — an open page saying its inspector is still there. Presence is
  stated, never inferred from a farewell: closing a tab announces nothing, and
  the browser events that come closest fire on an ordinary reload too. **Going
  quiet** — no heartbeat for the **grace window** — is therefore what "left"
  means, and it means the same thing for a closed tab, a shut laptop and a dead
  machine.

## The plugin contract

- **Project** — a directory holding a `project.toml`, a **loader** and a
  **plotter**. One running server serves one project.
- **Loader** — the project's Python function turning an object identifier into
  whatever arrays and scalars the plotter needs.
- **Plotter** — the project's Python function turning a loader's output into a
  **PlotSpec**. Runs exactly once per object.
- **PlotSpec** — the declarative description of what to draw and what may be
  interacted with: **traces**, **vertical lines**, axis labels, and initial
  limits. It is the entire contract between Python and the browser.
- **Trace** — one curve of the plot, identified by its label, which is also how
  a readout refers to it.
- **Vertical line** — a marker at a wavelength, optionally draggable. The
  analogue of matplotlib's `axvline`, positioned and moved on its own.
- **Line group** — a set of features given at *rest* wavelength that share one
  redshift and move as a unit: dragging any member re-solves the redshift from
  that member's rest wavelength and places every member accordingly. A group is
  an instrument for testing an identification, not for marking a position — if
  the other lines land on features too, the redshift is right. The same rest
  wavelength may belong to several groups (a transition seen in the object's own
  emission and again in a foreground absorber); those are independent lines that
  happen to coincide at rest.
- **Anchor** — the line of a group that a readout's observed wavelength refers
  to, so a group's numbers do not depend on which member was grabbed.
- **Readout** — one live number shown beside a vertical line: either a trace
  interpolated at the line's position, or a formula in that position, or both.
  A readout's formula is authored in Python but evaluated in the browser.

## Interaction

- **View state** — everything about *how* the data is currently being looked at:
  the visible wavelength range, the y range, where each vertical line sits.
  View state is owned entirely by the browser and is never recorded. The
  defining property is that changing it recomputes nothing: it only changes
  which part of already-loaded arrays is visible and where a marker is drawn.
- **Gap** — a stretch of a trace with no valid value (typically zero inverse
  variance, giving an infinite uncertainty). Gaps break the drawn line rather
  than being interpolated across, and a readout inside one reports nothing.
- **Form binding** — a form field whose value is taken from a vertical line's
  live position, so dragging the line to a spectral feature fills the field in
  and nothing is transcribed by hand.

## The record

- **Inspector** — a person who judges objects. **Manager** — a person who may
  additionally see, compare, revert and export everyone's records. Both work
  through batches; the role only widens what else they may do.
- **Disagreement** — two or more inspectors answering the same source
  differently. The reason for setting the inspection target above one: the
  counts say the work happened, only a comparison says whether it agreed.
- **Cursor** — an inspector's position within the batch they are holding.
  Ephemeral, like the lease: it survives a browser reload, not the session.
- **Event** — one appended, immutable fact: an account created or its password
  changed, a judgement submitted, an object skipped, a record reverted. Position
  is not among them: it is ephemeral, so recording it would preserve a pointer
  to a batch that no longer exists. The events are the
  only source of truth. Nothing is ever updated or deleted; a correction is a new
  event referring to an earlier one.
- **Judgement** — an inspector's recorded answer for one object: the values of
  the annotation form, and nothing else. A **skip** is deliberately not a
  judgement — it says "I am not answering this", which is a different statement
  from any answer — and does not count towards an object's inspections.
- **Revision** — replacing one's own earlier judgement with a later one. Both
  survive in the events; only the later is the current answer.
- **Undo** — withdrawing one's own judgement, recorded as a **revert** naming the
  event it withdraws. Undoing a revision restores what that revision replaced,
  because withdrawing a correction is not the same as withdrawing the judgement.
- **Result** — the current judgement for one object by one inspector, derived by
  replaying events. Disposable, because it can always be rematerialized.
- **Inspections** — how many *distinct* inspectors have recorded a judgement on
  an object, against the **target** the project asks for. A campaign is complete
  when every object has reached its target; with fewer accounts than the target,
  it cannot, and the counts say so rather than stalling silently.
- **Prefetch** — objects rendered ahead of an inspector's cursor to hide
  latency. A pure cache: it holds no state of record, and dropping it changes
  nothing the system knows.
