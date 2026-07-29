# The plot specification

What `plotter.py`'s `plot(data)` returns. Import from `vi.spec`:

```python
from vi.spec import PlotSpec, Panel, Trace, VLine, VGroup, GroupLine, Readout
```

Every field is validated when the object is rendered; a violation raises
`SpecError`, which appears in the browser in place of the plot rather than
taking the server down. The first object is rendered at startup, so a spec that
is wrong for every object fails immediately.

The authoritative source is [`vi/spec.py`](../../vi/spec.py).

---

## `PlotSpec`

A spec is either **one panel** — give `traces` — or **a grid** — give `panels`.
Giving both is an error, because `traces` is exactly the one-panel shorthand.

| Field | Type | Default | Notes |
|---|---|---|---|
| `traces` | list of `Trace` | — | Shorthand for a single panel. |
| `panels` | list of `Panel` | `[]` | The cells of a grid, filled **row-major**. |
| `ncols` | int ≥ 1 | `1` | Columns in the grid. A short last row leaves cells empty. |
| `sharex` | `"all"` \| `"row"` \| `"col"` \| `"none"` | `"all"` | Which panels zoom together in x. |
| `sharey` | `"all"` \| `"row"` \| `"col"` \| `"none"` | `"none"` | The same for y. |
| `vlines` | list of `VLine` | `[]` | Markers positioned and dragged individually. |
| `groups` | list of `VGroup` | `[]` | Sets of lines locked to one redshift. |
| `xlabel` | str | `""` | Default for every panel. |
| `ylabel` | str | `""` | Default for every panel. |
| `title` | str | `""` | Title of the whole figure. |
| `xlim` | `(float, float)` | data range | Default for every panel's initial x range. |
| `ylim` | `(float, float)` | auto | Default for every panel. Where set, that y axis is **pinned** and never rescales on zoom. |

`xlabel`, `ylabel`, `xlim` and `ylim` are **defaults a panel may override**, not
values that compete with it, so a figure-wide setting and a per-panel one can
never contradict each other.

Ids must be unique across `vlines` **and** `groups` together — they share one
namespace, because a form field binds by id.

---

## `Panel`

One cell of the figure: its own traces, its own y axis.

| Field | Type | Default | Notes |
|---|---|---|---|
| `traces` | list of `Trace` | required | At least one. |
| `ylabel` | str | `PlotSpec.ylabel` | |
| `xlabel` | str | `PlotSpec.xlabel` | Only drawn where the x axis is. |
| `title` | str | `""` | A caption for this cell, distinct from the figure title. |
| `xlim` | `(float, float)` | `PlotSpec.xlim`, then data range | |
| `ylim` | `(float, float)` | `PlotSpec.ylim` | Pins this panel's y axis. |
| `height` | float > 0 | `1` | Relative weight of the **row** this panel is in. |
| `width` | float > 0 | `1` | Relative weight of the **column** this panel is in. |

Panels are laid out row-major into `ncols` columns: with `ncols=2`, the first
panel is at (row 0, column 0), the second at (0, 1), the third at (1, 0).

Because `height` weights a row rather than a panel, two panels in the same row
asking for different heights is a `SpecError` rather than a guess. In the common
one-column layout that never arises — each row holds one panel.

```python
PlotSpec(                                   # flux above, residual below
    panels=[
        Panel(traces=[flux, model], ylabel="Flux"),
        Panel(traces=[resid], ylabel="Residual", height=0.4, ylim=(-3, 3)),
    ],
    xlabel="Observed wavelength [Angstrom]",
)
```

### Sharing an axis

`sharex` and `sharey` say which panels move together when one is zoomed:

| Value | Panels that move together |
|---|---|
| `"all"` | every panel in the figure |
| `"row"` | panels in the same row |
| `"col"` | panels in the same column |
| `"none"` | none — every panel zooms on its own |

A panel that shares its x scale with one **below it in the same column** hands
over the tick labels, so a three-high stack spends one axis row rather than
three on the same numbers.

> **`sharex` defaults to `"all"`, unlike matplotlib.** In a spectrum tool x is
> the same quantity — usually wavelength — in every panel, and the two mistakes
> are not equally bad. A stack that quietly stopped sharing x looks fine and is
> wrong: a residual no longer sits under the feature it belongs to. A gallery
> that forgot `sharex="none"` snaps every cell to one range and is obvious
> immediately. So the default protects against the mistake you cannot see.

Two panels that move together cannot start at two different ranges: giving them
contradictory `xlim`s is a `SpecError`.

---

## `Trace`

One curve.

| Field | Type | Default | Notes |
|---|---|---|---|
| `x` | 1-D array | required | **Ascending and finite.** Non-finite values here are an error. |
| `y` | 1-D array | required | Same length as `x`. Non-finite entries (`NaN`, `inf`) become **gaps** in the drawn line — which is usually what you want for masked pixels. |
| `label` | str | required | Legend text, and the key `Readout(trace=…)` uses. **Must be unique.** |
| `color` | str | `"#222222"` | Any CSS colour. |
| `width` | float | `1.0` | Line width in pixels. |
| `alpha` | float | `1.0` | Opacity in `[0, 1]`. |
| `kind` | `"line"` \| `"scatter"` \| `"step"` | `"line"` | |

```python
Trace(x=wave, y=flux, label="flux", color="#222222")
Trace(x=wave, y=sigma, label="sigma", color="#cc0000", alpha=0.4)
```

> Arrays are sent to the browser as float32. Convert to `np.float64` in your
> loader if your FITS data is big-endian; the conversion happens once per object
> either way.

---

## `VLine`

A vertical marker the inspector can drag.

| Field | Type | Default | Notes |
|---|---|---|---|
| `id` | str | required | Unique. A form field binds to it as `"vline:<id>"`. |
| `x` | float | required | Initial position, in data coordinates. |
| `label` | str | `""` | Shown in the readout box. |
| `draggable` | bool | `False` | |
| `color` | str | `"#cc0000"` | |
| `readout` | list of `Readout` | `[]` | Recomputed continuously while dragging. |
| `panels` | list of int | every panel | Which panels to draw it in. |

```python
VLine(id="lya", x=1215.67 * (1 + z), label="Ly-alpha", draggable=True,
      readout=[Readout(label="z", expr="x/1215.67 - 1", fmt=".4f")])
```

A marker's `x` is a number in data space, and a panel is only a window onto it.
So a marker drawn in three panels is still **one** marker with one position:
drag it in any of them and it moves in all three, and the value a form field
takes from it is the same wherever you grabbed it.

---

## `VGroup`

Several lines locked to one redshift and dragged as a unit. This is the right
instrument for identifying a system: drag any member onto a feature and every
other line jumps to where that identification says it must be.

The examples here use quasar emission lines, but the mechanism is general: any
set of features at known rest wavelengths that should move together — galaxy
emission, stellar absorption, an intervening system — is a group.

| Field | Type | Default | Notes |
|---|---|---|---|
| `id` | str | required | Unique across groups **and** vlines. A form field binds as `"group:<id>"`. |
| `z` | float | required | Initial shared redshift. |
| `lines` | list of `GroupLine` | required | At least one. |
| `label` | str | `""` | Group name, shown in the readout box and the group list. |
| `draggable` | bool | `True` | |
| `color` | str | `"#1f5fa9"` | Shared by every line of the group. |
| `style` | `"solid"` \| `"dashed"` \| `"dotted"` \| `"dashdot"` | auto | Left unset, distinct styles are assigned in order so groups are told apart even when colours are alike. |
| `anchor` | str | first line | Label of the line that `x` refers to in readouts. |
| `readout` | list of `Readout` | `[]` | |
| `panels` | list of int | every panel | Which panels its lines are drawn in, unless a line overrides it. |

Dragging any member solves `z = x / rest - 1` from **that member's** rest
wavelength, then places every member at `rest * (1 + z)`. Only `z` and the rest
wavelengths are stored, so a group cannot drift out of step with its own
redshift.

The same rest wavelength may appear in more than one group — C IV in a quasar's
own emission and again in an intervening absorber — and the groups stay
independent.

```python
VGroup(id="qso", z=z_pipe, label="QSO", anchor="Ly-alpha",
       lines=[GroupLine(rest=1215.67, label="Ly-alpha"),
              GroupLine(rest=1549.48, label="C IV")],
       readout=[Readout(label="z", expr="z", fmt=".4f")])
```

---

## `GroupLine`

| Field | Type | Default | Notes |
|---|---|---|---|
| `rest` | float | required | Rest-frame wavelength, in the same units as the trace x axis. |
| `label` | str | `""` | Shown on the line; defaults to the rest wavelength. |
| `panels` | list of int | the group's | Which panels to draw this one line in. |

### A group across several panels

Setting `panels` per line is what makes a **gallery** possible: one cell zoomed
on each transition, all of them still locked to a single redshift. Drag Ly-α
onto a feature in its own cell and C IV jumps to where that identification
demands — in the cell next door, at its own zoom level.

```python
PlotSpec(
    panels=[Panel(traces=[t], title="Ly-alpha", xlim=lya_window),
            Panel(traces=[t2], title="C IV",    xlim=civ_window)],
    ncols=2,
    sharex="none",                       # each cell has its own wavelength range
    groups=[VGroup(id="qso", z=z_pipe, anchor="Ly-alpha", lines=[
        GroupLine(rest=1215.67, label="Ly-alpha", panels=[0]),
        GroupLine(rest=1549.48, label="C IV",     panels=[1]),
    ], readout=[Readout(label="z", expr="z", fmt=".4f")])],
)
```

The group still stores only `z` and each line's rest wavelength, exactly as it
does on one axis — so a group spread across cells cannot drift out of step with
itself, and a form field bound to `group:qso` records the same number it would
have recorded from a single panel.

---

## `Readout`

One live number in the box beside a dragged line.

| Field | Type | Default | Notes |
|---|---|---|---|
| `label` | str | required | Shown beside the number. |
| `expr` | str | `None` | An expression. See below. |
| `trace` | str | `None` | A `Trace.label` to interpolate at the line's position. |
| `fmt` | str | `".4g"` | Python format spec, re-implemented in JavaScript. |

**At least one of `expr` and `trace` is required.**

| Given | `x` is | `y` is |
|---|---|---|
| `trace` alone | — | that trace at the line's position |
| `expr` alone | the line's position | unavailable |
| both | the line's position | that trace, interpolated there |

Inside a `VGroup`, expressions also see **`z`**, the shared redshift. Outside a
group `z` is a load-time error.

### Expression grammar

Small and closed, because it is evaluated in the browser:

* numeric literals; the variables `x`, `y`, and `z` (groups only);
* `+ - * / **`, unary `-`, parentheses;
* `log`, `log10`, `exp`, `sqrt`, `abs`.

Anything else is a parse error raised when the project loads. There is no `eval`
and no `new Function` on either side.

### Format specs

Optional `+`, optional `.precision`, one of `f g G e E %`. Examples: `".4f"`,
`".3g"`, `"+.2e"`, `".1%"`.

---

## What raises `SpecError`

* no traces, a `Panel` with no traces, or both `traces=` and `panels=`;
* `x` and `y` of different lengths, or not 1-D;
* non-finite or non-ascending `x`;
* duplicate `Trace.label` — labels are unique across the **whole figure**, not
  per panel, because a `Readout` names a trace by label wherever it is drawn;
* duplicate id across vlines and groups;
* a `panels=` index out of range, repeated, or an empty list (use `None` for
  every panel);
* two panels in one row asking for different `height`, or one column different
  `width`;
* two panels that share an axis asking for different `xlim` or `ylim`;
* an unknown `sharex`/`sharey` value, or `ncols` below 1;
* a `Readout` with neither `expr` nor `trace`;
* a `trace=` naming a trace that does not exist;
* an expression using an unknown name or unsupported syntax;
* an unsupported `fmt`;
* a `VGroup` with no lines;
* `z` used in an expression outside a group.

The startup check additionally rejects a form field whose `source` names a
marker that does not exist, and a bound field on a marker with no expression to
derive a value from.

## Related

* [Tutorial: your own data](../tutorial/2-your-own-data.md)
* [`project.toml`: form fields](project-toml.md#formfields)
* [Explanation: architecture](../explanation/architecture.md) — why this is a
  declarative spec rather than callbacks
