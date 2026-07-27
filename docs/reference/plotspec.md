# The plot specification

What `plotter.py`'s `plot(data)` returns. Import from `vi.spec`:

```python
from vi.spec import PlotSpec, Trace, VLine, VGroup, GroupLine, Readout
```

Every field is validated when the object is rendered; a violation raises
`SpecError`, which appears in the browser in place of the plot rather than
taking the server down. The first object is rendered at startup, so a spec that
is wrong for every object fails immediately.

The authoritative source is [`vi/spec.py`](../../vi/spec.py).

---

## `PlotSpec`

| Field | Type | Default | Notes |
|---|---|---|---|
| `traces` | list of `Trace` | required | At least one. |
| `vlines` | list of `VLine` | `[]` | Markers positioned and dragged individually. |
| `groups` | list of `VGroup` | `[]` | Sets of lines locked to one redshift. |
| `xlabel` | str | `""` | |
| `ylabel` | str | `""` | |
| `title` | str | `""` | |
| `xlim` | `(float, float)` | data range | Initial x range. |
| `ylim` | `(float, float)` | auto | If given, the y axis is **pinned** and never rescales on zoom. |

Ids must be unique across `vlines` **and** `groups` together — they share one
namespace, because a form field binds by id.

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

```python
VLine(id="lya", x=1215.67 * (1 + z), label="Ly-alpha", draggable=True,
      readout=[Readout(label="z", expr="x/1215.67 - 1", fmt=".4f")])
```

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

* no traces;
* `x` and `y` of different lengths, or not 1-D;
* non-finite or non-ascending `x`;
* duplicate `Trace.label`;
* duplicate id across vlines and groups;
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
