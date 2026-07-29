# 2. Your own data

**What you will have at the end:** vitool showing *your* spectra, with the lines
you care about, and a form asking the questions you want answered.

**Before you start:** finish [1. First run](1-first-run.md).

**Time:** about forty-five minutes, most of it writing twenty lines of Python.

---

## The idea

You write two small Python files. vitool calls them and does everything else.

```
loader.py     "given an object id, give me its arrays"      → a dict
plotter.py    "given that dict, what should the plot be?"   → a PlotSpec
```

Both are **ordinary Python that you write**, not a plugin API to learn. If you
can open your FITS file in a notebook, you can write `loader.py`.

The crucial thing to understand — and the reason the tool feels fast — is that
**each runs exactly once per object.** They produce a description of the plot,
which is sent to the browser, and the browser then owns everything: zooming,
dragging lines, updating readouts. Your Python is never called again for that
object, no matter what the inspector does. See
[Architecture](../explanation/architecture.md).

## Step 1 — Make a project directory

A *project* is a directory with three files:

```
myproject/
├── project.toml    where the data is, and what the form asks
├── loader.py       one object -> a dict of arrays
└── plotter.py      that dict -> a PlotSpec
```

It can live **anywhere** — `--project` takes any path. Keeping it outside the
vitool repository is a good idea: your campaign is your science configuration,
and upgrading vitool should not touch it.

```bash
mkdir -p ~/campaigns/myproject
cd ~/campaigns/myproject
```

Start by copying the example as a skeleton:

```bash
cp /path/to/vitool/projects/example/{loader.py,plotter.py,project.toml} .
```

## Step 2 — Describe your data

vitool needs to know which rows of which file are the objects. Edit
`project.toml`:

```toml
name = "myproject"

[data]
glob         = "/data/my_spectra.fits"   # a path, or a glob like "spectra/*.fits"
table_hdu    = 1                         # the HDU whose ROWS are objects
id_column    = "TARGETID"                # the column holding each object's id
meta_columns = ["Z", "SNR"]              # copied into the index, shown in the header
```

**The one concept to get right: `table_hdu`.** This is the HDU whose *rows
define the objects* — usually a catalogue table with one row per target. It is
not necessarily where the flux is. In a typical survey file the layout is:

| HDU | Content |
|---|---|
| 1 | Catalogue table: `TARGETID`, `Z`, `SNR`, … — **one row per object** |
| 2 | Wavelength grid, shared by every spectrum |
| 3 | Flux, one **row** per object, aligned with HDU 1 |
| 4 | Inverse variance, likewise |

So `table_hdu = 1`, and your loader reads the flux from HDU 3 *at the same row
number*. vitool records that row number for you.

`meta_columns` are catalogue values you want to see while inspecting — they
appear in the page header and in the CSV export. They are also how the export
can be joined back to your survey.

Now build the index:

```bash
vitool index --project ~/campaigns/myproject
```

```
indexing project 'myproject' from 1 file(s)
wrote 12043 objects to .../var/index.sqlite
```

**Check that number.** If it is not what you expect, `id_column` or `table_hdu`
is wrong, and everything downstream will be wrong in the same way.

### Inspecting only part of a survey

A campaign is rarely the whole file. `id_list` restricts it:

```toml
id_list = "targets.txt"     # one id per line
```

The **order of that file is the order they are inspected in**. If it is sorted by
anomaly rank or by priority, the campaign is worked through in that order. This
is what makes a survey of millions of rows practical: you inspect the few
hundred targets you actually care about.

## Step 3 — Write `loader.py`

One function, `load(object_id, ctx)`, returning any dictionary you like:

```python
from typing import Any
import numpy as np


def load(object_id: str, ctx: Any) -> dict[str, Any]:
    row = ctx.index.lookup(object_id)      # where this object lives
    handle = ctx.open(row.path)            # a pooled fitsio.FITS handle

    wave = handle["WAVELENGTH"].read().astype(np.float64)
    flux = handle["FLUX"][row.row, :][0].astype(np.float64)
    ivar = handle["IVAR"][row.row, :][0].astype(np.float64)

    return {
        "wave": wave,
        "flux": flux,
        "ivar": ivar,
        "z_pipe": float(row.meta["Z"]),
        "targetid": row.id,
    }
```

What you are given:

| | |
|---|---|
| `ctx.index.lookup(id)` | An `IndexRow`: `.id`, `.path`, `.hdu`, `.row`, `.order_index`, `.meta` |
| `row.row` | The row number in the file — the number you index the image HDUs with |
| `row.meta` | Your `meta_columns`, as a dict |
| `ctx.open(path)` | An open `fitsio.FITS` handle. **Do not close it** — it is pooled and reused across objects, because reopening a very large file once per spectrum is what makes a tool feel slow |

The returned dictionary is **opaque to vitool**. It is handed straight to
`plot()`. Put whatever you need in it.

> **A note on `astype(np.float64)`.** FITS files are often `>f4` (big-endian
> 32-bit). Converting once here avoids surprises later.

## Step 4 — Write `plotter.py`

One function, `plot(data)`, returning a `PlotSpec` — a description of what to
draw:

```python
from typing import Any
import numpy as np
from vi.spec import PlotSpec, Readout, Trace, VLine

LYMAN_ALPHA = 1215.67


def plot(data: dict[str, Any]) -> PlotSpec:
    ivar = data["ivar"]
    with np.errstate(divide="ignore"):
        sigma = np.where(ivar > 0, ivar**-0.5, np.inf)

    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux", color="#222222"),
            Trace(x=data["wave"], y=sigma, label="sigma", color="#cc0000", alpha=0.4),
        ],
        vlines=[
            VLine(
                id="lya",
                x=LYMAN_ALPHA * (1 + data["z_pipe"]),
                label="Ly-alpha",
                draggable=True,
                readout=[
                    Readout(label="lambda_obs", expr="x", fmt=".2f"),
                    Readout(label="z", expr=f"x/{LYMAN_ALPHA} - 1", fmt=".4f"),
                    Readout(label="flux", trace="flux", fmt=".3g"),
                ],
            ),
        ],
        xlabel="Observed wavelength [Angstrom]",
        ylabel="Flux",
        title=f"{data['targetid']}  (pipeline z = {data['z_pipe']:.4f})",
    )
```

Three things are happening:

**Traces** are curves. `label` must be unique — it is the name a readout uses to
say "the flux at the cursor". Non-finite values (`NaN`, `inf` — such as
`ivar ** -0.5` where `ivar == 0`) are fine in `y` and are drawn as gaps, which is
usually what you want for masked pixels. They are **not** allowed in `x`.

**VLine** is a draggable marker. `x` is where it starts.

**Readouts** are the live numbers next to the marker. `expr="x"` means the
marker's position; `expr="x/1215.67 - 1"` converts that to a redshift;
`trace="flux"` means the named trace interpolated at the marker. These are
*strings* because they are evaluated in the browser — that is what lets the
redshift update within a millisecond while you drag. vitool parses every
expression at startup, so a typo fails before an inspector sees the page.

The full list of classes and fields is in
[reference/plotspec.md](../reference/plotspec.md); the expression grammar is in
[reference/project-toml.md](../reference/project-toml.md#readout-expressions).

## Step 5 — Line groups, if you measure redshifts

A redshift read from a single line is only as good as your identification of that
line. A **line group** is a set of features given at *rest* wavelength that share
one redshift and move together.

> The example below uses quasar emission lines, because that is a case where the
> problem bites hardest. Nothing about the mechanism is specific to quasars — a
> group is any set of features at known rest wavelengths that must move as one:
> galaxy emission lines, stellar absorption lines, an intervening absorption
> system, or a set of your own choosing.

```python
from vi.spec import GroupLine, PlotSpec, Readout, VGroup

VGroup(
    id="qso", z=data["z_pipe"], label="QSO", anchor="Ly-alpha",
    lines=[
        GroupLine(rest=1215.67, label="Ly-alpha"),
        GroupLine(rest=1549.48, label="C IV"),
        GroupLine(rest=1908.73, label="C III]"),
        GroupLine(rest=2798.75, label="Mg II"),
    ],
    readout=[
        Readout(label="z", expr="z", fmt=".4f"),
        Readout(label="lambda_obs", expr="x", fmt=".2f"),
    ],
)
```

Put Ly-α on a candidate peak and C IV, C III] and Mg II jump to where that
identification says they must be. **If they all land on features, the redshift is
right. If they do not, it is not** — a judgement much harder to make one line at
a time.

Dragging *any* member solves `z = x / rest - 1` from **that member's** rest
wavelength, then places every member at `rest * (1 + z)`. Grabbing C IV and
grabbing Ly-α therefore put the group in different places for the same pointer
position, which is exactly the distinction you are usually trying to make.

Only `z` and the rest wavelengths are ever stored, so a group cannot drift out of
step with its own redshift.

A line may belong to **several groups** — C IV in the quasar's own emission and
again in an intervening absorber are two independent lines that share a rest
wavelength. With more than one group, each is drawn in a distinct style (solid,
dashed, dotted, dash-dot) so they are told apart even when the colours are alike.

Inside a group, readout expressions can use `z` as well as `x` and `y`. Outside
one there is no shared redshift, so `z` there is a startup error.

## Step 6 — More than one panel, if one axis is not enough

Everything so far has drawn a single set of axes. Often that is the right
answer. Sometimes it is not: a residual belongs *under* the flux it came from,
not on top of it, and a faint line is easier to judge zoomed in than in a plot
that also has to show the continuum.

A `PlotSpec` can therefore hold a grid of **panels** — the same idea as several
axes in one matplotlib figure. Each `Panel` has its own traces and its own y
axis; `traces=` on the `PlotSpec` is just the shorthand for having one.

### A stack: flux above, residual below

```python
from vi.spec import Panel, PlotSpec, Trace

return PlotSpec(
    panels=[
        Panel(traces=[Trace(x=wave, y=flux, label="flux"),
                      Trace(x=wave, y=model, label="model", color="#1f5fa9")],
              ylabel="Flux"),
        Panel(traces=[Trace(x=wave, y=flux - model, label="residual")],
              ylabel="Residual", height=0.4, ylim=(-5, 5)),
    ],
    xlabel="Observed wavelength [Angstrom]",
)
```

`height=0.4` makes the lower panel four tenths the height of the upper one — a
relative weight, not pixels, so it means the same on any screen.

The two panels **share their x axis by default**: zoom one and the other
follows, exactly aligned, and only the bottom one draws the wavelength ticks.
That default is `sharex="all"`; the alternatives are `"row"`, `"col"` and
`"none"`.

> This is the one place vitool deliberately differs from matplotlib, which
> defaults to *not* sharing. The reasoning: a stack that quietly stopped sharing
> x looks perfectly fine and is wrong — the residual no longer sits under its
> own feature — whereas a grid that should not have shared is obvious the first
> time you zoom.

### A gallery: one transition per cell

Set `ncols` for columns, and give each panel its own `xlim`:

```python
LINES = [("Ly-alpha", 1215.67), ("C IV", 1549.48), ("Mg II", 2798.75)]

return PlotSpec(
    panels=[
        Panel(traces=[Trace(x=wave, y=flux, label=f"flux {name}")],
              title=name,
              xlim=(rest * (1 + z) - 150, rest * (1 + z) + 150))
        for name, rest in LINES
    ],
    ncols=3,
    sharex="none",              # each cell shows its own wavelength window
    groups=[VGroup(id="qso", z=z, anchor="Ly-alpha",
                   lines=[GroupLine(rest=rest, label=name, panels=[i])
                          for i, (name, rest) in enumerate(LINES)],
                   readout=[Readout(label="z", expr="z", fmt=".4f")])],
)
```

Note the `panels=[i]` on each `GroupLine`: **one group, but each of its lines
drawn in a different cell.** Drag Ly-α onto a feature in the first cell and C IV
and Mg II jump to where that identification demands, in their own cells, at
their own zoom levels. If all three land on features, the redshift is right.

That is worth dwelling on, because it is the whole reason panels exist here.
Judging a redshift means checking one identification against several
transitions at once, and those transitions are thousands of Ångström apart — so
on a single axis you are always either too zoomed out to see the line profile
or too zoomed in to see the others.

### What stays true however many panels there are

A marker's position is **a number in your data's units**; a panel is only a
window onto it. So:

* a marker drawn in three panels is still one marker with one position — drag it
  anywhere and it moves everywhere;
* a `VLine` or `VGroup` that says nothing about panels is drawn in all of them;
* a form field bound with `source = "group:qso"` records the same number
  whichever cell you dragged in;
* the recorded answer, the log and the export do not know panels exist.

## Step 7 — Ask your questions

The form is declared in `project.toml`. There is no per-project UI code.

```toml
[[form.fields]]
name     = "quality"
type     = "radio"                # radio | number | text | checkbox
options  = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]        # one key per option

[[form.fields]]
name   = "z_vi"
type   = "number"
source = "group:qso"              # or "vline:lya"
fmt    = ".4f"
```

`source` is the useful one: **the field follows the marker as you drag it.** Put
the line group on the right features and the redshift is filled in for you.
Transcription is where digits get transposed, so this removes a whole class of
error.

Typing in a bound field detaches it — an inspector who overrides the marker means
it, and having the next drag silently undo their edit would be worse than the
convenience is worth.

Every value is validated **server-side** before it reaches the record. The
browser checks the same things, but it is a convenience, not a gatekeeper. A
shortcut that collides with a key the plot already owns
(`r y c g u s b [ ] Enter ← →`) is a startup error rather than a key that quietly
does two things.

## Step 8 — Run it

```bash
vitool index --project ~/campaigns/myproject
vitool adduser you --project ~/campaigns/myproject --role manager
vitool serve --project ~/campaigns/myproject --port 8000
```

### When your code has a bug

It will, and vitool is built for that:

* A `loader.py` or `plotter.py` that **raises** does not take down the server.
  The traceback appears in the browser in place of the plot, with a button to
  skip to the next object, and in the server log.
* At **startup** vitool imports both modules and renders the first object. A
  project that is broken outright fails immediately, with the traceback, rather
  than on somebody's hundredth spectrum.

So the loop is: edit, `Ctrl-C`, `vitool serve` again, reload the browser.

## Step 9 — Make the axis useful

Badly subtracted sky lines leave spikes one or two pixels wide and tens to
hundreds of times the continuum. Scaling the y axis to those spikes squashes the
whole spectrum into the bottom row of pixels. In a survey sample this was
measured on, the worst case wasted a factor of tens of the plot height — the
spectrum was a flat line along the bottom.

vitool clips them by default. The rule: the y range comes from a percentile of
the visible samples, but is **never allowed to fall inside the extremes of the
median-filtered spectrum**. A sky residual is narrower than the filter and
vanishes from it; any feature resolved across `clip_window` pixels survives and
therefore stays on screen. Over a sample of some 1500 spectra, this hid a
median-filtered feature in **none** of them.

Clipped samples are still drawn and still readable under the cursor — only the
axis ignores them, and the header says how many are off-scale, so nothing is
hidden silently. Inspectors toggle it with `c`.

```toml
[plot]
clip_outliers   = true   # default; `c` overrides per session
clip_percentile = 0.5    # trim the most extreme 1% before padding
clip_headroom   = 0.5    # pad by half the trimmed range; larger clips less
clip_window     = 5      # a feature this wide is never clipped
```

## What you have learned

* A project is three files and can live anywhere.
* `table_hdu` is the HDU whose *rows* are objects, not where the flux is.
* `loader.py` returns any dict; `plotter.py` turns it into a `PlotSpec`.
* Both run **once per object** — the browser owns everything after that.
* Line groups turn "is this redshift right?" into a question you can answer by
  looking.
* A figure can be a grid of panels, and a group's lines can live in different
  cells while sharing one redshift.
* `source` on a form field means nobody has to type a number they can point at.

## Next

**[3. Your first campaign →](3-first-campaign.md)** — several inspectors, work
allocation, disagreement, and getting the results out.
