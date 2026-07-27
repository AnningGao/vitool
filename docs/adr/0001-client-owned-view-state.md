# 1. The browser owns all view state; Python runs once per object

Date: 2026-07-24
Status: Accepted

## Context

Two requirements looked incompatible.

The data loader and the plotter must be **freely definable in Python**, per
project. Astronomers already have the code that reads their files and decides
what a useful plot of them looks like; a tool that made them re-express it in
JavaScript, or in a configuration language, would not get used.

The plot must also respond to zooming and to dragging a marker line with **no
perceptible latency**. Visual inspection is a repetitive task done for hours;
a hundred milliseconds of lag per gesture is the difference between a usable
instrument and an abandoned one.

The obvious readings of these two requirements conflict: if Python defines the
plot, Python has to redraw it, and a round trip per mouse move is hopeless.

Alternatives considered and rejected:

- **Re-render server-side per gesture.** Simple to write, and the latency budget
  is gone before the first network hop.
- **Translate matplotlib to JavaScript.** A general matplotlib emulation layer
  is a large, permanently incomplete project in its own right.
- **Run Python in the browser** (Pyodide / WebAssembly). Tens of megabytes of
  runtime, a slow first load, and the project's own dependencies — fitsio, and
  whatever else a loader imports — do not follow it there.

## Decision

Zoom and vertical-line dragging are **pure view-state operations**. Neither
recomputes any underlying data. They change only which part of an array is
visible and where a marker is drawn. So they need no Python at all.

Therefore:

- The project's `load()` and `plot()` run **exactly once per object**, and
  produce a declarative `PlotSpec`: traces, marker lines, labels, limits.
- The browser receives that spec plus the trace arrays and owns everything
  afterwards. Zoom and drag issue **zero network requests**.
- Python never emulates matplotlib. It returns a data structure of about six
  dataclasses.
- A readout that needs a derived quantity — a redshift computed from the dragged
  wavelength — declares the formula as a **string expression** evaluated in the
  browser by a small recursive-descent parser. The formula is still authored in
  Python; only its evaluation is client-side. The grammar is closed: literals,
  `x` and `y`, arithmetic, and five functions. No `eval`, no `new Function`.
  Every expression is parsed when the project loads, not when a user first drags
  a line.

## Consequences

The latency budget is met structurally rather than by optimisation: there is no
request to be slow. Measured on a survey's coadded spectra of a few thousand
pixels, an object costs single-digit milliseconds and of order a hundred
kilobytes server-side, and every gesture after that is arithmetic on data
already in memory.

The cost is a second implementation of the expression grammar, in JavaScript,
which can drift from the Python one. `tests/expr_cases.json` is shared by both
test suites specifically to stop that.

A further cost: the whole spectrum must be sent, since any part of it may be
zoomed into without asking the server. That rules out server-side decimation
and puts a ceiling on how large a single object may be.

The load-bearing consequence for anyone extending this: **an endpoint that
recomputes a plot in response to a UI gesture means the architecture has been
misunderstood.** `tests/test_api.py::test_no_endpoint_accepts_a_view_state_parameter`
asserts that no route takes a wavelength, a zoom range, or a line position.
