# Build Spec: Spectral Visual Inspection Web Tool

You are implementing a small, self-hosted web application for astronomical
visual inspection (VI) of one-dimensional spectra. This document is the
authoritative specification. Read it fully before writing code.

---

## 1. Context and goal

A researcher needs to visually inspect a large set of one-dimensional
astronomical spectra and record a judgement for each one (e.g. a quality flag
and a measured redshift). Several inspectors work through the same dataset in
parallel, each from their own browser. The results must be attributable to a
person, resumable after an interruption, and auditable by a project manager.

The tool will be deployed on a rented cloud virtual private server (VPS) and
accessed over the public internet. It is maintained by one person.

**Design priority order:** correctness of recorded results > interaction
latency > breadth of features > code elegance.

---

## 2. Scope

### In scope

- One-dimensional spectra only (wavelength versus flux, plus optional overlay
  traces such as inverse-variance-derived uncertainty or a best-fit model).
- Exactly two real-time interactions in the plot:
  1. **Zoom** to a wavelength range (drag-select on the x-axis, plus reset).
  2. **A draggable vertical line** (the analogue of matplotlib's `axvline`)
     with a live readout box that updates continuously while dragging.
- A per-project annotation form with keyboard shortcuts.
- Multiple concurrent inspectors, each with their own identity and their own
  resumable position in the dataset.
- An administrator view showing who recorded what, with the ability to revert
  any individual record.

### Explicitly out of scope — do not build these

- Images, cubes, light curves, or any data type other than 1D spectra.
- A mobile application or mobile-responsive layout. Desktop browser only.
- Any general-purpose matplotlib emulation, matplotlib-to-JavaScript
  translation layer, or Pyodide/WebAssembly Python runtime. These were
  considered and **rejected**; see §4.
- Server-side re-rendering of the plot in response to zoom or drag.
- Real-time collaboration (two inspectors seeing each other's cursors).
- User self-registration, password reset e-mails, or OAuth. Accounts are
  created by the administrator with a command-line tool.

---

## 3. Pinned technology choices

Do not substitute these without asking.

| Layer | Choice | Notes |
|---|---|---|
| Backend framework | FastAPI + uvicorn | |
| FITS reading | `fitsio` (cfitsio bindings), with `astropy.io.fits` as fallback | `fitsio` is substantially faster for single-row reads |
| Object index | SQLite | Maps object identifier to file, HDU, row |
| Result store | SQLite in WAL mode, plus an append-only JSONL event log | See §7 |
| Frontend plotting | uPlot | ~45 kB; its cursor and plugin API is the reason it was chosen |
| Frontend framework | None. Plain ES modules, no build step | The page is one plot and one form |
| Password hashing | argon2 (`argon2-cffi`) | |
| Reverse proxy / TLS | Caddy | Automatic Let's Encrypt |
| Process supervision | systemd | |
| Backup | Litestream, or a cron job running `sqlite3 .backup` | |
| Python | 3.11+ | |
| Dependency management | `pyproject.toml`, `uv` or `pip` | |

No React, no Vue, no Svelte, no Tailwind, no bundler, no TypeScript.

---

## 4. The central architectural decision (read this carefully)

The project owner wants the data loader and the plotter to be **freely
definable in Python** per project. The plot must also respond to zoom and
line-dragging with no perceptible latency. These appear to conflict. They do
not, because:

> Zoom and vertical-line dragging are **pure view-state operations**. Neither
> recomputes any underlying data. They only change which part of the arrays is
> visible and where a marker is drawn.

Therefore:

- The user's Python code runs **exactly once per object**. It produces a
  declarative `PlotSpec` describing what to draw.
- The browser receives that `PlotSpec` and owns all subsequent interaction.
  Zoom and drag issue **zero network requests**.
- The Python side never needs to emulate matplotlib. It only needs to return a
  data structure that is a few dozen lines to define.

The one subtlety: the live readout while dragging often needs a *derived*
quantity, for example a redshift computed from the dragged wavelength. Round
-tripping to Python for this would destroy the latency budget. Instead, the
`PlotSpec` declares the derivation as a **string expression evaluated in the
browser** (see `Readout.expr` in §5). The formula is still authored in Python;
only its evaluation is client-side.

**Consequence for you as the implementer:** if you ever find yourself adding an
endpoint that recomputes a plot in response to a UI gesture, stop — you have
misunderstood the architecture.

---

## 5. The plugin contract

A "project" is a directory the user writes containing three files. This
contract is the most important public surface of the system; design it
carefully and document it well.

### 5.1 `loader.py`

```python
def load(object_id: str, ctx) -> dict:
    """Return everything needed to plot and annotate one object.

    ctx provides:
      ctx.index.lookup(object_id) -> IndexRow(path, hdu, row, meta)
      ctx.open(path)              -> cached fitsio file handle (LRU)
    """
```

The returned dictionary is opaque to the framework; it is passed straight to
`plot()`. Arrays should be numpy arrays.

### 5.2 `plotter.py`

```python
from vi.spec import PlotSpec, Trace, VLine, Readout

def plot(data: dict) -> PlotSpec:
    ...
```

### 5.3 `project.toml`

Declares the data location, the annotation form, and the assignment policy.

### 5.4 `vi/spec.py` — the data structures you must define

```python
@dataclass
class Trace:
    x: np.ndarray          # float32 after serialization
    y: np.ndarray
    label: str             # also the key used by Readout(trace=...)
    color: str = "#222222"
    width: float = 1.0
    alpha: float = 1.0
    kind: Literal["line", "scatter", "step"] = "line"

@dataclass
class Readout:
    label: str             # shown in the readout box
    expr: str | None = None   # expression in `x` (and `y` if trace given)
    trace: str | None = None  # interpolate this trace at the line position
    fmt: str = ".4g"       # Python-style format spec, implemented in JS

@dataclass
class VLine:
    id: str
    x: float               # initial position, data coordinates
    label: str = ""
    draggable: bool = False
    color: str = "#cc0000"
    readout: list[Readout] = field(default_factory=list)

@dataclass
class PlotSpec:
    traces: list[Trace]
    vlines: list[VLine] = field(default_factory=list)
    xlabel: str = ""
    ylabel: str = ""
    title: str = ""
    xlim: tuple[float, float] | None = None
    ylim: tuple[float, float] | None = None
```

### 5.5 Worked example the implementation must support

```python
# projects/example/plotter.py
def plot(data):
    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux", color="#222222"),
            Trace(x=data["wave"], y=data["ivar"] ** -0.5, label="sigma",
                  color="#cc0000", alpha=0.4),
        ],
        vlines=[
            VLine(id="lya", x=1215.67 * (1 + data["z_pipe"]),
                  label="Ly-alpha", draggable=True,
                  readout=[
                      Readout(label="lambda_obs", expr="x", fmt=".2f"),
                      Readout(label="z", expr="x/1215.67 - 1", fmt=".4f"),
                      Readout(label="flux", trace="flux", fmt=".3g"),
                  ]),
        ],
        xlabel="Observed wavelength [Angstrom]",
        ylabel="Flux",
        xlim=(3600, 9800),
    )
```

### 5.6 Expression evaluation

Implement `vi/static/expr.js` as a **small recursive-descent parser and
evaluator**, not `eval()` and not `new Function()`. Supported grammar:

- Numeric literals, the variables `x` and `y`
- Binary `+ - * / **`, unary `-`, parentheses
- Functions: `log`, `log10`, `exp`, `sqrt`, `abs`

Anything else is a parse error, surfaced to the project author at load time
(validate every `Readout.expr` when the project is loaded, not when a user
first drags a line).

### 5.7 Form binding

`project.toml` form fields may bind to a vertical line's live position:

```toml
[[form.fields]]
name = "quality"
type = "radio"
options = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]

[[form.fields]]
name = "z_vi"
type = "number"
source = "vline:lya"      # expr applied: the VLine's first Readout with an expr
```

so that dragging the line to a spectral feature directly populates the
submitted redshift, with no manual transcription.

---

## 6. Serialization and the latency budget

- `PlotSpec` metadata (labels, colors, vlines, readouts) is sent as **JSON**.
- Trace arrays are sent as **raw little-endian float32** over a separate
  `application/octet-stream` response, concatenated in a documented order,
  with byte offsets given in the JSON metadata. The browser wraps them with
  `new Float32Array(buffer, offset, length)` — zero parsing cost.
  Do not send 4000-element arrays as JSON.
- Replace non-finite values (NaN, inf) with a sentinel handled by uPlot's gap
  logic before serializing.

Target budget per object, end to end including network: **under 50 ms**.
Zoom and drag: **under 1 ms, zero requests**.

---

## 7. Data model

### 7.1 `var/index.sqlite` — built offline by `vitool index`

| Table | Columns |
|---|---|
| `objects` | `id TEXT PRIMARY KEY`, `path TEXT`, `hdu INT`, `row INT`, `meta_json TEXT` |

### 7.2 `var/vi.sqlite` — runtime state

| Table | Columns | Notes |
|---|---|---|
| `users` | `id`, `name UNIQUE`, `password_hash`, `role` | role in {`inspector`, `manager`} |
| `assignments` | `user_id`, `object_id`, `order_index` | deterministic, see §8 |
| `events` | `id`, `user_id`, `object_id`, `ts`, `kind`, `payload_json` | **append only** |
| `results` | `user_id`, `object_id`, `event_id`, `payload_json` | materialized from `events` |
| `cursor` | `user_id`, `order_index` | resume position |

### 7.3 Durability rules — these are hard requirements

- `events` is **append-only**. Never issue `UPDATE` or `DELETE` against it.
- Every event is written to `var/events.jsonl` (append, `fsync`) **and** to the
  `events` table. If the SQLite file is lost or corrupted, the entire state
  must be reconstructible from the JSONL log alone. Provide `vitool rebuild` that
  does exactly this, and a test that proves it.
- "Undo" is an appended event with `kind="revert"` referencing a prior event
  id, followed by re-materializing `results`. The original record is never
  destroyed.
- Enable `PRAGMA journal_mode=WAL` and `PRAGMA synchronous=NORMAL`.

Rationale: annotation results are irreplaceable human labour. Everything else
in this system is disposable.

---

## 8. Assignment, resume, and prefetch

- Assignment order must be **deterministic** — derived from a stable hash of
  the object identifier combined with the user identifier, or from an explicit
  ordering stored in `assignments`. The same user must always see the same
  sequence.
- The server prefetches the next N objects (default 5) into an in-memory LRU
  cache, keyed by `(user_id, object_id)`.
- **The prefetch buffer is a pure cache and holds no state of record.** A
  refill race after a skip or a backward navigation must not be able to
  double-show or drop an object. The JSONL event log and the `cursor` row are
  the only sources of truth. Add a test that navigates forward, backward, and
  skips in an interleaved pattern and asserts that the set of objects presented
  is exactly the assignment set.

---

## 9. HTTP API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/login` | Set a session cookie (HttpOnly, Secure, SameSite=Lax) |
| POST | `/api/logout` | |
| GET | `/api/resume` | Current cursor and object identifier |
| GET | `/api/next`, `/api/prev` | Advance or rewind the cursor, return object metadata |
| GET | `/api/object/{id}` | `PlotSpec` metadata as JSON, plus form definition |
| GET | `/api/object/{id}/data` | Raw float32 payload |
| POST | `/api/result` | Append an annotation event, advance cursor |
| GET | `/api/admin/results` | Manager only: all results, filterable by user |
| POST | `/api/admin/revert` | Manager only: append a revert event |
| GET | `/api/admin/export` | Manager only: CSV or Parquet export |

All endpoints except `/api/login` require a valid session. Manager endpoints
check `role`.

---

## 10. Directory layout

```
vi/
├── pyproject.toml
├── README.md
├── vi/
│   ├── __init__.py
│   ├── app.py              # FastAPI assembly
│   ├── cli.py              # vitool index | vitool adduser | vitool serve | vitool rebuild | vitool export
│   ├── config.py           # project.toml parsing and validation
│   ├── spec.py             # PlotSpec, Trace, VLine, Readout, serialization
│   ├── plugin.py           # dynamic import of loader.py / plotter.py, error isolation
│   ├── indexing.py         # FITS scan, index build, fitsio row reads, handle LRU
│   ├── auth.py             # argon2, session cookies
│   ├── db.py               # schema, migrations, WAL setup
│   ├── eventlog.py         # append-only JSONL, rebuild logic
│   ├── assign.py           # deterministic assignment, cursor
│   ├── prefetch.py         # LRU prefetch cache
│   ├── api/
│   │   ├── session.py
│   │   ├── objects.py
│   │   ├── results.py
│   │   └── admin.py
│   └── static/
│       ├── index.html
│       ├── app.js          # state machine, keyboard shortcuts, form
│       ├── plot.js         # uPlot setup, draggable-vline plugin, readout box
│       ├── expr.js         # safe expression parser and evaluator
│       └── uplot.min.js    # vendored
├── projects/
│   └── example/
│       ├── project.toml
│       ├── loader.py
│       └── plotter.py
├── tests/
└── deploy/
    ├── Caddyfile
    └── vitool.service
```

---

## 11. Error isolation

User-authored `loader.py` and `plotter.py` will contain bugs. When either
raises:

- Catch it, log the full traceback server-side.
- Return HTTP 200 with an error payload, and render the traceback **in the
  browser** in place of the plot, with a "skip this object" button.
- Never let a plugin exception take down the server or advance the cursor.

Validate the project at startup: import both modules, run `plot()` against one
real object, and parse every `Readout.expr`. Fail loudly at startup rather than
on the hundredth object.

---

## 12. Build order

Implement in these phases. Stop at the end of each phase and report.

**Phase 1 — single-user core, localhost, no authentication.**
`vitool index` over a directory of FITS files; `vitool serve --project projects/example`;
a browser page that loads one object, renders the traces with uPlot, supports
zoom, and supports dragging the vertical line with a live readout box.
*Acceptance:* dragging the line updates all readout fields continuously with no
network request (verify in the network panel); zoom and reset work.

**Phase 2 — event log, cursor, resumability.**
Annotation form from `project.toml`, keyboard shortcuts, `POST /api/result`,
append-only JSONL, `vitool rebuild`, forward/backward navigation, prefetch.
*Acceptance:* kill the server mid-session, restart, and resume at exactly the
right object with all prior results intact; `vitool rebuild` from JSONL alone
reproduces `vi.sqlite` byte-equivalently in content.

**Phase 3 — multi-user.**
`vitool adduser`, argon2, session cookies, per-user assignment, admin view,
revert, export.
*Acceptance:* two browsers, two users, simultaneous annotation, no interference;
manager can see and revert either user's records.

**Phase 4 — deployment.**
Caddyfile, systemd unit, Litestream configuration, a README section covering
first-time setup on a fresh Debian or Ubuntu VPS.

---

## 13. Testing requirements

- `pytest` with a fixture that generates synthetic FITS files, so tests need no
  real data.
- A test for the JSONL-to-SQLite rebuild (§7.3).
- A test for navigation and prefetch consistency (§8).
- A test for the expression parser: valid expressions evaluate correctly;
  `__import__`, function calls other than the whitelist, and attribute access
  all raise parse errors.
- A test that a raising `plotter.plot()` yields an error payload and does not
  advance the cursor.

---

## 14. Style

- Type-annotate everything; run `mypy` and `ruff`.
- Docstrings on every public function in `spec.py`, `plugin.py`, and the
  plugin contract — the project author reads these, not the source.
- No comments restating what the code does; comment only non-obvious rationale.
- Keep `vi/static/*.js` dependency-free apart from the vendored uPlot.

---

## 15. Open questions to raise before implementing

Ask the project owner about these rather than guessing:

1. What is the actual FITS layout? One spectrum per file, or many spectra as
   rows of a binary table (DESI coadd style)? This determines `indexing.py`.
2. Is the wavelength array per-object, or a shared logarithmic grid?
3. Should two inspectors ever be assigned the *same* object, for
   inter-inspector agreement statistics? This changes the `assignments` schema.
4. Roughly how many objects, and how many inspectors?
5. Is the annotation strictly one submission per object per user, or may a user
   revise their own earlier answer?