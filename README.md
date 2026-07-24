# vitool

A general-purpose tool for collaborative visual inspection of one-dimensional
astronomical spectra. Several inspectors work through the same dataset from
their own browsers; every judgement is attributable, resumable and auditable.

**Status: Phase 2 of four.** You can index a set of spectra, serve them, inspect
them, and record a judgement for each — with a resumable cursor, an append-only
event log, and undo. Multiple users, logins and the admin view are Phase 3. See
[Build phases](#build-phases) and [demand.md](demand.md), the authoritative
specification.

---

## Quickstart

```bash
conda create -n vitool python=3.11 && conda activate vitool
pip install -e ".[dev]"

vi demo-data --out projects/example/var/demo.fits --n 50
vi index --project projects/example
vi serve --project projects/example --port 8000
```

Open <http://127.0.0.1:8000>. Drag the red Ly-α line and watch the readouts;
drag anywhere else to zoom in wavelength; answer the form and press `Enter` to
record it and move on. Close the browser and come back — you resume where you
left off.

Working over SSH (an HPC login node, a VPS): keep `--host 127.0.0.1` and forward
the port — VS Code does this automatically, otherwise
`ssh -L 8000:127.0.0.1:8000 you@host`.

---

## How it works

The loader and the plotter are ordinary Python that you write. They run
**exactly once per object** and produce a declarative `PlotSpec`. The browser
receives that spec and owns every subsequent interaction:

```
   loader.py  ->  plotter.py  ->  PlotSpec  ->  JSON + float32 payload  ->  browser
   (once per object, server-side)                                          |
                                                                           v
                                                    zoom, drag, readouts — no requests
```

Zooming and dragging a line are *pure view-state operations*: neither recomputes
any underlying data, so neither needs Python. That is what lets the plot be
freely definable in Python and still respond in under a millisecond. The one
subtlety — a readout that needs a derived quantity, such as a redshift from the
dragged wavelength — is handled by declaring the formula as a string that a
small parser evaluates in the browser. See
[docs/adr/0001-client-owned-view-state.md](docs/adr/0001-client-owned-view-state.md).

> If you ever find yourself adding an endpoint that recomputes a plot in
> response to a UI gesture, stop — you have misunderstood the architecture.

---

## Writing a project

A *project* is a directory with three files.

```
projects/myproject/
├── project.toml    # where the data is, and what the form asks
├── loader.py       # one object -> a dict of arrays
└── plotter.py      # that dict -> a PlotSpec
```

### `loader.py`

```python
def load(object_id: str, ctx) -> dict:
    row = ctx.index.lookup(object_id)      # -> IndexRow(id, path, hdu, row, order_index, meta)
    handle = ctx.open(row.path)            # -> a pooled fitsio.FITS handle; do not close it
    return {
        "wave": handle["WAVELENGTH"].read(),
        "flux": handle["FLUX"][row.row, :][0],
        "ivar": handle["IVAR"][row.row, :][0],
        "z": float(row.meta["Z"]),
    }
```

The returned dictionary is opaque to vitool and is passed straight to `plot()`.
Put whatever you like in it; arrays should be numpy arrays.

`row.hdu` is the HDU whose **rows define the objects** — the catalog table. The
flux and inverse variance usually live in *different* HDUs at the same row
number, exactly as above.

### `plotter.py`

```python
from vi.spec import PlotSpec, Readout, Trace, VLine

def plot(data: dict) -> PlotSpec:
    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux", color="#222222"),
            Trace(x=data["wave"], y=data["ivar"] ** -0.5, label="sigma",
                  color="#cc0000", alpha=0.4),
        ],
        vlines=[
            VLine(id="lya", x=1215.67 * (1 + data["z"]),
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

Every field is documented in [`vi/spec.py`](vi/spec.py). In short:

| Class | Purpose |
|---|---|
| `Trace` | One curve: `x`, `y`, `label`, `color`, `width`, `alpha`, `kind` (`line`/`scatter`/`step`). `label` must be unique — it is the key `Readout(trace=...)` uses. |
| `VLine` | A marker line placed and dragged on its own: `id`, `x`, `label`, `draggable`, `color`, `readout`. |
| `VGroup` | Lines locked to one redshift and dragged together — see [Line groups](#line-groups). |
| `GroupLine` | One feature of a group, given at rest: `rest`, `label`. |
| `Readout` | One live number: `label`, `expr`, `trace`, `fmt`. |
| `PlotSpec` | `traces`, `vlines`, `groups`, `xlabel`, `ylabel`, `title`, `xlim`, `ylim`. |

Non-finite values (`NaN`, `±inf` — e.g. `ivar ** -0.5` where `ivar == 0`) are
fine in `y`; they are drawn as gaps. They are **not** allowed in `x`, and `x`
must be ascending.

If `ylim` is set, the y axis is pinned to it. If it is omitted, y refits to
whatever is inside the visible wavelength window as you zoom — see
[Spike clipping](#spike-clipping) for what "fits" means.

### Line groups

A redshift read off a single line is only as good as the identification of that
line. A **line group** is a set of features given at *rest* wavelength that share
one redshift and drag as a unit: put Ly-α on a candidate peak and C IV, C III]
and Mg II jump to where that identification says they must be. If they all land
on features, the redshift is right; if they do not, it is not — a judgement that
is much harder to make one line at a time.

```python
from vi.spec import GroupLine, PlotSpec, Readout, VGroup

VGroup(
    id="qso", z=data["z"], label="QSO", anchor="Ly-alpha",
    lines=[
        GroupLine(rest=1215.67, label="Ly-alpha"),
        GroupLine(rest=1549.48, label="C IV"),
        GroupLine(rest=2798.75, label="Mg II"),
    ],
    readout=[
        Readout(label="z", expr="z", fmt=".4f"),
        Readout(label="lambda_obs", expr="x", fmt=".2f"),
        Readout(label="flux", trace="flux", fmt=".3g"),
    ],
)
```

Dragging *any* member solves `z = x / rest - 1` from **that member's** rest
wavelength and then places every member at `rest * (1 + z)`. Grabbing C IV and
grabbing Ly-α therefore put the group in different places for the same pointer
position, which is exactly the distinction you are usually trying to make.

Positions are never stored — only `z` and the rest wavelengths — so a group
cannot drift out of step with its own redshift.

**The same line may belong to several groups.** C IV in a quasar's own emission
and again in an intervening absorber at a lower redshift are two independent
lines that happen to share a rest wavelength; the groups do not interact.

**Style tells groups apart.** With more than one group, each is drawn with a
distinct line style (solid, dashed, dotted, dash-dot) assigned in order, so they
are still distinguishable when the colours are alike. Set `style=` to pick one
explicitly. A single group stays solid.

In the browser: drag any line to move its whole group; the chips under the plot
show and hide groups and choose which one the arrow keys nudge (`g` cycles).

Readout expressions in a group see `z` (the shared redshift) as well as `x` (the
observed wavelength of the `anchor` line) and `y`. Outside a group there is no
shared redshift, so `z` is a load-time error there.

### Spike clipping

Badly subtracted sky lines leave spikes one or two pixels wide and tens to
hundreds of times the continuum. Scaling y to the raw extremes then squashes the
whole spectrum into the bottom row of pixels; on real DESI data the worst case
measured wasted **47×** the plot height.

With clipping on, the y range comes from a percentile of the visible samples
padded by a fraction of that range — but it is never allowed to fall inside the
extremes of the **median-filtered** spectrum. That is the whole rule: a sky
residual is narrower than the filter and disappears from it, while any feature
resolved across `clip_window` pixels survives and therefore stays on screen.
Over 1500 random DESI spectra this hid a median-filtered feature in **0.0%** of
them.

Clipped samples are still drawn, still under the cursor, and still readable —
only the axis range ignores them. Whenever the clip is doing something the
header says how many samples are off-scale, so a spike is never hidden silently.

Inspectors toggle it with `c`. Projects set the default:

```toml
[plot]
clip_outliers   = true   # default; `c` overrides per session
clip_percentile = 0.5    # trim the most extreme 1% before padding
clip_headroom   = 0.5    # pad by half the trimmed range; larger clips less
clip_window     = 5      # a feature this wide is never clipped
```

### Recording judgements

The form is declared in `project.toml` and rendered from that declaration; there
is no per-project UI code. A field with `source` follows a marker live, so
dragging a line onto a feature fills the redshift in — transcription is where
digits get transposed.

```toml
[[form.fields]]
name     = "quality"
type     = "radio"                # radio | number | text | checkbox
options  = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]        # one key per option

[[form.fields]]
name   = "z_vi"
type   = "number"
source = "group:qso"              # or "vline:lya" — follows the marker as you drag
fmt    = ".4f"
```

Typing in a bound field detaches it: an inspector who overrides the marker means
it, and having the next drag silently undo their edit would be worse than the
convenience is worth.

Every value is validated **server-side** against these definitions before it
reaches the log. The browser checks the same things, but it is a convenience,
not a gatekeeper. A shortcut colliding with a key the plot already owns
(`r y c g u s [ ] Enter ← →`) is a startup error, not a key that quietly does
two things.

**Revising.** Recording an object you have already recorded is refused until you
confirm — the server returns 409 and the page asks. Both answers stay in the log.

**Undo** (`u`) appends a `revert` rather than deleting anything. If the record
had been revised, undo restores the earlier answer: you withdrew the correction,
not the whole judgement. Undo does not move the cursor.

**Skip** (`s`) moves on without recording. A skip is explicitly not a judgement
and does not count towards an object's inspections.

### Assignment and progress

```toml
[assignment]
inspections = 1        # how many *distinct* inspectors must judge each object
order       = "index"  # campaign order (an id_list is usually rank-ordered)
# order     = "shuffle"  # stable per-user hash; decorrelates fatigue from rank
```

`inspections = 3` means three different people must judge every object; the
header shows `2 / 3 inspected` for the object in front of you and
`/api/project` reports campaign totals. If the project has fewer accounts than
the target, no object can reach it — `vi serve` says so at startup rather than
leaving you to infer it from a counter that never moves.

Assignment is *derived*, never recorded: re-index a campaign with more objects
and the work lists extend to cover them, without touching any existing result.

### Durability

`var/events.jsonl` is the record; `var/vi.sqlite` is a materialized view of it.
Every event is appended and flushed to the log *before* it reaches the database,
`events` is append-only (enforced by triggers), and corrections are appends
rather than edits. Delete `vi.sqlite` and the next start rebuilds it; or do it
explicitly:

```bash
vi rebuild --project projects/example
vi rebuild --project projects/example --into /tmp/check.sqlite   # compare, don't replace
```

**Back up `events.jsonl`.** Everything else in the system can be regenerated.
See [docs/adr/0003-the-log-is-the-record.md](docs/adr/0003-the-log-is-the-record.md).

### Readout expressions

`Readout.expr` is a string, because it is evaluated in the browser. The grammar
is small and closed:

- numeric literals and the variables `x` (the marker's position), `y` (the named
  trace interpolated at that position) and, inside a `VGroup`, `z` (its shared
  redshift)
- `+ - * / **`, unary `-`, parentheses
- `log`, `log10`, `exp`, `sqrt`, `abs`

Anything else — attribute access, comparisons, other function calls — is a parse
error raised when the project loads, not when somebody first drags a line. There
is no `eval` and no `new Function` on either side; see
[`vi/exprcheck.py`](vi/exprcheck.py) and [`vi/static/expr.js`](vi/static/expr.js).

`fmt` is a Python format spec, re-implemented in JavaScript. The supported
subset is an optional `+`, an optional `.precision`, and one of `f g G e E %`.

### `project.toml`

```toml
name = "example"

[data]
glob         = "var/demo.fits"   # a path or a glob, relative to the project directory
table_hdu    = 1                 # the HDU whose rows are objects
id_column    = "TARGETID"
id_list      = "targets.txt"     # optional: only these ids, in this order
meta_columns = ["Z", "SNR"]      # copied into the index, shown in the header

[index]
path = "var/index.sqlite"

[plot]                           # y-axis scaling; see Spike clipping below
clip_outliers = true

[[form.fields]]                  # parsed and validated now; rendered in Phase 2
name     = "quality"
type     = "radio"               # radio | number | text | checkbox
options  = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]

[[form.fields]]
name   = "z_vi"
type   = "number"
source = "vline:lya"             # bind to a line: drag it, and this field follows
fmt    = ".4f"
```

Validation is strict — an unknown key is an error, not something quietly
ignored. A typo in `meta_colums` should not cost anybody a day of inspection.

`id_list` is what makes a large survey practical: a campaign covers a few
hundred targets, not 1.4 million, and the order of that file is the order they
are inspected in. A list sorted by anomaly rank is worked through in rank order.

### Errors in your code

A `loader.py` or `plotter.py` that raises does not take down the server. The
traceback is logged server-side and rendered in the browser in place of the
plot, with a button to skip to the next object. At startup vitool imports both
modules and renders the first indexed object, so a project that is broken
outright fails immediately and loudly.

---

## Commands

| Command | Purpose |
|---|---|
| `vi index --project P` | Scan the project's FITS files into `index.sqlite`. |
| `vi serve --project P` | Run the inspection server. |
| `vi rebuild --project P` | Rebuild `vi.sqlite` from `events.jsonl` alone. |
| `vi demo-data --out F` | Write synthetic spectra to try the tool with. |

`vi adduser` and `vi export` arrive with Phase 3.

---

## Keyboard

| Key | Action |
|---|---|
| drag on a line | move it |
| drag elsewhere | zoom to a wavelength range |
| `r`, double-click | reset the zoom |
| `Enter` | record the form and advance |
| `s` | skip this object without recording |
| `u` | undo your record for this object |
| `c` | clip sky-residual spikes out of the y range |
| `y` | lock / unlock the y range |
| `←` `→` | nudge the selected marker one pixel (`shift` for ten) |
| `g` | select the next line group |
| `[` `]` | previous / next object |
| per-project | the form's own `shortcut` keys |

---

## Development

```bash
pytest              # 247 tests, including the JavaScript suites via node
ruff check . && mypy
node tests/js/test_expr.mjs     # or run the JS suites directly
node tests/js/test_plot.mjs
```

Tests generate their own synthetic FITS files and need no real data.

The two expression parsers — one in Python for validation, one in JavaScript for
evaluation — are driven by the same table of cases in
[`tests/expr_cases.json`](tests/expr_cases.json). That file is the only thing
stopping them from drifting apart; add to it when you touch either.

The frontend has no build step and no dependencies beyond the vendored uPlot
(`vi/static/vendor/`, v1.6.32). Editing `vi/static/*.js` needs only a browser
reload.

---

## Build phases

| Phase | Contents | Status |
|---|---|---|
| 1 | Index, serve, plot, zoom, draggable lines and redshift-locked line groups with live readouts | **done** |
| 2 | Annotation form, keyboard shortcuts, append-only event log, `vi rebuild`, cursor and resume, undo, prefetch | **done** |
| 3 | Multiple users, argon2 and session cookies, per-user assignment, admin view, revert, export | not started |
| 4 | Caddy, systemd, Litestream, VPS setup notes | not started |

Phase 2 has one implicit account, `local`. Real accounts, logins and the admin
view arrive in Phase 3 without a schema change — the `users` and `assignments`
tables and the `user_add` event exist from the first line written.

See [VERIFY.md](VERIFY.md) for the manual acceptance pass,
[CONTEXT.md](CONTEXT.md) for the project's vocabulary, and
[docs/adr/](docs/adr/) for the decisions that would otherwise be puzzling.
