# `project.toml`

Every section and key, with its type, default, and what is rejected.

**Validation is strict.** An unknown key is an error, not something quietly
ignored — a typo in `meta_colums` should not cost anybody a day of inspection.
Errors are raised when the project loads, before the server accepts a connection.

Relative paths are resolved against the **project directory**. Absolute paths and
`~` are used as given.

---

## Top level

| Key | Type | Required | Notes |
|---|---|---|---|
| `name` | string | **yes** | Shown in the page title and the log. |

Allowed sections: `data`, `index`, `plot`, `assignment`, `batch`, `auth`,
`store`, `form`. Anything else is an error.

---

## `[data]`

Where the objects come from. **Required.**

| Key | Type | Default | Notes |
|---|---|---|---|
| `glob` | string | **required** | A path, or a glob if it contains `*`, `?` or `[`. Globs are expanded recursively and sorted. |
| `id_column` | string | **required** | The column in `table_hdu` holding each object's identifier. |
| `table_hdu` | integer ≥ 0 | `1` | The HDU whose **rows are objects** — usually a catalogue table. Not necessarily where the flux is. |
| `id_list` | string | none | A file of ids, one per line. Restricts the campaign to those ids, **in that order**. |
| `meta_columns` | list of strings | `[]` | Catalogue columns copied into the index, shown in the page header, and included in exports. |

**Rejected:** a `glob` that is not a string; a non-glob path that does not exist;
a glob matching no files; `meta_columns` containing a non-string; an `id_list`
that does not exist; a negative or non-integer `table_hdu`.

```toml
[data]
glob         = "/data/spectra_*.fits"
table_hdu    = 1
id_column    = "TARGETID"
id_list      = "targets.txt"
meta_columns = ["Z", "SNR", "ZWARN"]
```

`id_list` is what makes a large survey practical: a campaign covers a few hundred
targets, not the millions a survey may hold, and the order of that file is the
order they are inspected in. A list sorted by anomaly rank is worked through in rank order.

---

## `[index]`

| Key | Type | Default |
|---|---|---|
| `path` | string | `"var/index.sqlite"` |

Derived state — `vitool index` regenerates it at any time.

---

## `[plot]`

Y-axis scaling. See [spike clipping](../tutorial/2-your-own-data.md#step-9--make-the-axis-useful)
for what these do and why.

| Key | Type | Default | Notes |
|---|---|---|---|
| `clip_outliers` | boolean | `true` | Whether to ignore sky-residual spikes when scaling y. Inspectors override per session with `c`. |
| `clip_percentile` | float in `[0, 50)` | `0.5` | Trim this percentile from each end before padding. |
| `clip_headroom` | float ≥ 0 | `0.5` | Pad by this fraction of the trimmed range. Larger clips less. |
| `clip_window` | positive **odd** integer | `5` | Median-filter width. A feature resolved across this many pixels is never clipped. |

**Rejected:** `clip_outliers` that is not a boolean (`1` is an error, not `true`);
a percentile outside `[0, 50)`; negative headroom; an even or non-positive window.

---

## `[assignment]`

How much work each object needs, and in what order it is offered.

| Key | Type | Default | Notes |
|---|---|---|---|
| `inspections` | positive integer | `1` | How many **distinct inspectors** must judge each object. Not submissions — one person revising counts once. |
| `order` | `"index"` or `"shuffle"` | `"index"` | Final tie-break. `"index"` preserves campaign order (an `id_list` is usually a ranking). `"shuffle"` is a stable per-inspector hash, decorrelating fatigue from rank. |

With **fewer accounts than `inspections`**, no object can reach its target. The
campaign progress line says so rather than stalling silently.

---

## `[batch]`

How work is leased. See
[how work is handed out](../tutorial/3-first-campaign.md#step-3--understand-how-work-is-handed-out).

| Key | Type | Default | Notes |
|---|---|---|---|
| `size` | positive integer | `20` | Pre-filled in the inspector's batch box. |
| `max` | positive integer | `200` | The most one lease may hold. Without a bound, one inspector can take the whole campaign and leave everyone else an empty pool. |
| `lease_grace_seconds` | integer ≥ 30 | `90` | Silence this long and the batch returns to the pool. The open page sends a heartbeat every 20 s. |
| `idle_minutes` | positive integer | `120` | A session untouched this long ends entirely, requiring a fresh sign-in. |

**Rejected:** `size > max`; any non-positive value; `lease_grace_seconds` below
30 — browsers throttle background-tab timers to roughly one a minute, so a
shorter window would evict somebody for switching tabs.

---

## `[auth]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `session_days` | positive integer | `7` | How long a sign-in lasts. |
| `login_attempts` | positive integer | `5` | Wrong passwords tolerated from one address inside the window. |
| `login_window_seconds` | positive integer | `60` | How long a failed attempt is held against an address. |

The refusal is decided **before** any password hashing, so it bounds both
guessing and the CPU a stranger can spend. The count is per address, not per
account. See [security](../guides/security.md).

---

## `[store]`

Where the record lives.

| Key | Type | Default | Notes |
|---|---|---|---|
| `log` | string | `"var/events.jsonl"` | **The record.** Back this up. |
| `db` | string | `"var/vi.sqlite"` | A materialized view of the log; `vitool rebuild` regenerates it. |

---

## `[form]`

| Key | Type | Default | Notes |
|---|---|---|---|
| `auto_advance` | boolean | `false` | Filling the last **required** field records the judgement and moves to the next source immediately. See below. |

### `auto_advance` — the dangerous mode

With it on, answering the last required field **records and advances with no
confirmation**. For a one-radio form that turns three actions into one, which
over a few hundred sources is the difference between an afternoon and an
evening.

It is off unless you ask for it, because it converts a misclick into a recorded
judgement on a source you are no longer looking at. Four things bound that:

* It fires **only on the inspector's own edit** — never when a dragged marker
  fills a bound field, and never when a recorded answer is loaded back in.
* It **never fires on a source already recorded.** Coming back to review your
  own answer must not fling you forward; revising stays deliberate.
* A **text or number field fires on leaving it**, not on each keystroke —
  otherwise typing `2.35` would record at `2`.
* **A key typed into a box is not a shortcut**, whichever box it is. Asking for
  a batch of `20` sources, or typing an object identifier, cannot answer a form
  whose options are on `1`, `2` and `3`. See
  [keyboard](keyboard.md#while-you-are-typing).

The inspector sees a standing amber warning above the form for the whole
session, and the record button reads `record & next (auto)`. To fix a mistake:
`[` to go back, `u` to undo, answer again.

**Rejected:** `auto_advance = true` when no field is `required` — every source
would already count as answered and the page would advance at the first touch.

---

## `[[form.fields]]`

One table per field, in the order they appear on the page.

| Key | Type | Required | Notes |
|---|---|---|---|
| `name` | string | **yes** | The key the value is recorded under. Must be unique. |
| `type` | `radio` \| `number` \| `text` \| `checkbox` | **yes** | |
| `label` | string | no | Shown to the inspector; defaults to `name`. |
| `options` | list of strings | for `radio` | The choices. |
| `shortcut` | list of strings | no | For `radio`, one key per option. Otherwise one key that focuses the field. |
| `source` | `"vline:<id>"` or `"group:<id>"` | no | Binds the field to a marker's live position: dragging it fills the field in. A group supplies its shared redshift. |
| `fmt` | format spec | `".4g"` | Used when a bound value is written into the field. |
| `required` | boolean | `true` for `radio`, else `false` | An answer is needed before the form can be recorded, and before `auto_advance` fires. |

`required` is enforced on both sides: the page will not submit without it, and
the server refuses the request if one arrives anyway. **`0` and `false` are
answers** — a redshift of zero is a measurement, an unticked box is a decision —
so only a blank counts as unanswered. Whitespace-only text is blank.

**Rejected:** a duplicate `name`; an unknown `type`; a `radio` with no `options`;
a `shortcut` list whose length does not match `options`; a `source` not starting
`vline:` or `group:`; an unsupported `fmt`; a `source` naming a marker that does
not exist (caught by the startup check); `required` on a `checkbox`, which
always carries an answer and so has nothing to wait for.

### Reserved shortcut keys

These belong to the plot and navigation, and a form field claiming one is a
startup error rather than a key that quietly does two things:

```
r  y  c  g  u  s  b  [  ]  Enter  ArrowLeft  ArrowRight
```

Two fields claiming the same key is also an error.

```toml
[[form.fields]]
name     = "quality"
type     = "radio"
options  = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]

[[form.fields]]
name   = "z_vi"
type   = "number"
source = "group:qso"
fmt    = ".4f"

[[form.fields]]
name = "note"
type = "text"
```

---

## Readout expressions

`Readout.expr` (in `plotter.py`, not this file) is a string because it is
evaluated in the browser. The grammar is small and closed:

* numeric literals;
* the variables `x` (the marker's position), `y` (the named trace interpolated
  there) and, **inside a `VGroup` only**, `z` (its shared redshift);
* `+ - * / **`, unary `-`, parentheses;
* the functions `log`, `log10`, `exp`, `sqrt`, `abs`.

Anything else — attribute access, comparisons, other function calls — is a parse
error raised when the project loads, not when somebody first drags a line. There
is no `eval` and no `new Function` on either side; see
[`vi/exprcheck.py`](../../vi/exprcheck.py) and
[`vi/static/expr.js`](../../vi/static/expr.js).

Using `z` outside a group is a load-time error, because there is no shared
redshift to mean.

## Format specs

`fmt` is a Python format spec, re-implemented in JavaScript so both sides agree.
The supported subset is an optional `+`, an optional `.precision`, and one of
`f g G e E %`.

---

## Full example

```toml
name = "mycampaign"

[data]
glob         = "spectra-subset.fits"
table_hdu    = 1
id_column    = "TARGETID"
id_list      = "targets.txt"
meta_columns = ["Z", "SNR"]

[index]
path = "var/index.sqlite"

[plot]
clip_outliers   = true
clip_percentile = 0.5
clip_headroom   = 0.5
clip_window     = 5

[assignment]
inspections = 2
order       = "index"

[batch]
size                = 20
max                 = 200
lease_grace_seconds = 90
idle_minutes        = 120

[auth]
session_days         = 7
login_attempts       = 5
login_window_seconds = 60

[store]
db  = "var/vi.sqlite"
log = "var/events.jsonl"

# [form] must come before the [[form.fields]] entries it contains.
[form]
auto_advance = false

[[form.fields]]
name     = "quality"
type     = "radio"
options  = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]

[[form.fields]]
name     = "z_vi"
type     = "number"
source   = "group:qso"
fmt      = ".4f"
required = true
```
