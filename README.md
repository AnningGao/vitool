# vitool

A general-purpose tool for collaborative visual inspection of one-dimensional
astronomical spectra. Several inspectors work through the same dataset from
their own browsers; every judgement is attributable, resumable and auditable.

You write two small Python files saying how to load a spectrum and how to plot
it. vitool turns that into a web application: inspectors sign in, are handed a
batch of sources to work through, drag redshift-locked line groups onto features,
and record a judgement per object. Every judgement lands in an append-only log
that can rebuild the whole database from scratch.

* **[Quickstart](#quickstart)** — a running server on synthetic data, from scratch.
* **[Writing a project](#writing-a-project)** — pointing it at your own spectra.
* **[Deploying on a server](#deploying-on-a-server)** — so inspectors reach it by
  typing an address into a browser.

---

## Quickstart

```bash
conda create -n vitool python=3.11 && conda activate vitool
pip install -e ".[dev]"

vi demo-data --out projects/example/var/demo.fits --n 50
vi index --project projects/example
vi adduser you --project projects/example --role manager
vi serve --project projects/example --port 8000
```

Open <http://127.0.0.1:8000>, sign in, and say how many sources you want this
session. Drag the red Ly-α line and watch the readouts; drag anywhere else to
zoom; answer the form and press `Enter` to record it and move on.

Working alone on your own machine, `vi serve --no-auth` skips the login and acts
as a built-in `local` account. It refuses to listen on anything but a loopback
address, because without a password on the door that would hand the whole record
to anyone who found the port.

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
and does not count towards an object's inspections. It is offered only before
an answer exists: once you have recorded something, the action is undo, and the
server refuses a skip that would contradict a judgement sitting next to it.

**Batch view** (`b`, or the button) lists every source you are holding with its
state — inspected, skipped, or not inspected yet — alongside its catalog
columns and your answer. Clicking a row jumps to it.

### Accounts

Accounts are created at a shell prompt, never in the browser: there is no
self-registration, and no way to become a manager except by an administrator
saying so.

```bash
vi adduser ana --project P --role inspector   # prompts for a password
vi adduser mgr --project P --role manager
vi passwd ana --project P
vi users --project P
```

An **inspector** works through batches. A **manager** does that too, and can
additionally see everyone's records, compare them, revert any of them, and
export. `vi adduser` is safe to run against a running server: nothing is
allocated at account creation, so the new inspector simply starts appearing in
the pool, with no restart.

Passwords are hashed with argon2 and never stored or logged in the clear.

**Sign-in attempts are rate limited.** Five wrong passwords from one address
buys a minute of refusal, which turns unlimited guessing into about five tries a
minute — the difference between a password being guessable and not. Tune it if
you need to:

```toml
[auth]
session_days          = 7    # how long a sign-in lasts
login_attempts        = 5    # wrong passwords tolerated per address...
login_window_seconds  = 60   # ...within this long
```

Two details worth knowing, because they are the difference between a limit that
works and one that looks like it does:

* The refusal is decided **before** the password is hashed. Verifying costs
  64 MiB and about 70 ms by design — that is what makes a stolen hash expensive
  to crack — so a limiter that hashed first would leave the login form usable as
  a way to exhaust the machine's memory. Concurrent verifications are capped as
  well, so even a flood from many addresses cannot.
* The count is kept **per address, not per account**. Locking an account after N
  failures sounds stricter and is worse: anyone who knew an inspector's name
  could lock them out at will. Rate-limiting the source, and choosing passwords
  that survive a few guesses a minute, is the better pair.

Behind Caddy this depends on `X-Forwarded-For`, which `deploy/Caddyfile` sets —
without it every request looks like it comes from `127.0.0.1` and one person
guessing would lock out everybody. The header is believed only when the request
arrives from loopback, i.e. from your own proxy.

### How work is handed out

Nothing is allocated when a project is created or when an account is added. A
logged-in inspector asks for a **batch** of however many sources they intend to
do, works through it, and chooses whether to take another.

```toml
[assignment]
inspections = 2        # how many *distinct* inspectors must judge each source
order       = "index"  # tie-break: campaign order (an id_list is usually ranked)
# order     = "shuffle"  # or a stable per-user hash, decorrelating fatigue from rank

[batch]
size                = 20   # pre-filled in the inspector's batch box
max                 = 200  # most one lease may hold
lease_grace_seconds = 90   # silence this long and the batch goes back to the pool
idle_minutes        = 120  # a session quiet this long ends, requiring a fresh sign-in
```

A source is offered to an inspector when it has not reached `inspections`,
nobody else holds it, and they have not already judged it. Among those, the
order is: **sources they have not skipped**, then **fewest inspections so far**
(so a source at 0 outranks one at 1 and the campaign fills in evenly), then
campaign rank.

A skipped source is deprioritised, not excluded — it comes back once everything
else available to that inspector is exhausted, and the page says so when it
does. That way a source several people skip cannot quietly vanish below its
target; the admin view lists repeatedly-skipped sources instead.

**Stopping work returns the unfinished batch to the pool** — signing out, a
server restart, session expiry, or simply going away. That last case is the
common one and it is detected by a heartbeat: the open page pings every 20s, and
`lease_grace_seconds` of silence releases the lease. Closing a tab, quitting the
browser, shutting the laptop and pulling the plug all look identical from the
server, and all are handled the same way — a browser cannot reliably announce any
of them, and the events that try (`pagehide`, `beforeunload`) fire on an ordinary
reload too, which would scatter a batch every time somebody pressed F5.

So the pool is always an honest picture of what needs doing, and nothing is
stranded behind somebody who left. The cost is that an interrupted batch is not
restored; you sign in and take a fresh one. Recorded answers are of course
untouched — only the sources you had not got to go back.

Coming back inside the grace window changes nothing: a reload takes a second and
the new page resumes pinging immediately.

See [docs/adr/0004-batch-lease-allocation.md](docs/adr/0004-batch-lease-allocation.md).

### The manager's view

`/admin`, for manager accounts only:

* **Results** — every judgement, filterable by inspector and by source, each
  revertable. A manager's revert appends a `revert` naming them, and restores
  the inspector's previous answer; nothing is deleted.
* **Disagreement** — sources judged more than once where the answers differ,
  with the gap shown for numeric fields. This is the reason to set
  `inspections` above 1 at all: the counts tell you two people looked, only a
  comparison tells you whether they saw the same thing. Sources repeatedly
  skipped by *different* people are listed alongside — usually a property of the
  source rather than of the inspectors.
* **Inspectors** — who has recorded what, who is signed in, who is holding work.

```bash
vi export --project P --out results.csv     # or /api/admin/export?format=csv
```

The export carries the catalog columns (`Z`, `SNR`, …) alongside the answers,
because an export nobody can join back to the survey is an export nobody can
analyse. Parquet is offered when `pyarrow` happens to be installed.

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

[[form.fields]]                  # one field of the annotation form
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

## Deploying on a server

So that your inspectors type `https://vi.example.org` into a browser and start
work — no SSH, no port forwarding, no software to install.

This section assumes you have never deployed a web service. Each piece is
explained before it is used, and every step says what a working result looks
like, so you can tell a step that succeeded from one that quietly did not.

### The parts, and why each is there

| Part | What it does |
|---|---|
| **A VPS** | A small computer you rent, on all the time, with its own public IP address. Your laptop cannot do this job: it sleeps, moves between networks, and is not reachable from outside. |
| **A domain name** | `vi.example.org` instead of `203.0.113.10`. Needed for a certificate: HTTPS is issued to *names*, not numbers. |
| **Caddy** | The program that answers the internet. It obtains and renews the HTTPS certificate by itself, and passes each request to vitool. Nothing to renew, no cron job to forget. |
| **systemd** | Linux's service manager. It starts vitool at boot, restarts it if it crashes, and collects its logs. |
| **A firewall** | Closes every port except SSH and web traffic. vitool itself listens only on the machine's internal address, so the *only* way to reach it is through Caddy. |
| **Litestream + a backup timer** | Copy your data off the machine continuously, so losing the server costs minutes rather than a campaign. |

Cost is about **$5–6/month** for the VPS (Hetzner CX22 or DigitalOcean's
smallest droplet are both ample — 2 GB of RAM is far more than this needs),
plus pennies for backup storage. Any Debian 12 or Ubuntu 22.04+ image works.

### 1. Prepare the data — do this first

This is the step people discover too late, so it comes first.

**Your spectra almost certainly do not fit on a VPS.** A VPS has 25–80 GB of
disk, and survey files are far larger than that — the DESI Iron file one of
these campaigns reads is 136 GB. But a campaign is not a survey: that one
inspects **200 objects out of 1.44 million rows**, and those 200 spectra are
about **20 MB**.

So on the machine where the big file lives (an HPC system, in our case), write a
new FITS containing only your campaign's objects. It must keep:

* the **id column** named in `[data] id_column`, with the same values;
* the **HDU layout your `loader.py` expects** — for the DESI project, a catalog
  table, a shared wavelength grid, and row-aligned `FLUX`/`IVAR` images.

Nothing else has to match: row numbers may change, because `vi index` records
wherever each object actually ended up.

```bash
scp campaign-spectra.fits you@your-server:/tmp/
```

You will point `project.toml`'s `glob` at the new file on the server. The check
that it worked comes later: `vi index` must report the same number of objects
you expect.

### 2. Point the domain at the server

Create one **A record** with your domain registrar: `vi` → your server's IP
address. Then confirm it, from anywhere:

```bash
dig +short vi.example.org
# 203.0.113.10      <- your server's IP
```

Wait until you see the right address before continuing. Certificate issuance
works by Let's Encrypt connecting *back* to this name, so starting early fails
in a way that is hard to read.

### 3. Run the installer

```bash
ssh you@your-server
git clone https://github.com/your-org/vitool.git
cd vitool
sudo ./deploy/install.sh --domain vi.example.org --project mycampaign
```

It prints each step. In order, it:

1. installs system packages;
2. installs **Caddy** and **Litestream**;
3. creates a `vi` system account with no login shell — if the application is
   ever compromised, that account can read your spectra and write one directory,
   and nothing else;
4. copies the code to `/srv/vitool` and builds a virtualenv there;
5. installs the systemd units;
6. writes `/etc/caddy/Caddyfile` with your domain, and validates it;
7. opens the firewall — **SSH first, then the firewall**, which is the order
   that does not lock you out of the server you just rented;
8. starts the service, if there is an index to serve.

It is safe to run again. If it stops half way, fix the cause and re-run it; it
skips what is already done and never touches your `var/` directory, where the
campaign lives.

Now put the data in place and build the index:

```bash
sudo mv /tmp/campaign-spectra.fits /srv/vitool/projects/mycampaign/
sudo -u vi nano /srv/vitool/projects/mycampaign/project.toml   # set glob to the new file
sudo -u vi /srv/vitool/.venv/bin/vi index --project /srv/vitool/projects/mycampaign
# indexing project 'mycampaign' from 1 file(s)
# wrote 200 objects to .../var/index.sqlite      <- the number you expect
sudo systemctl enable --now vi
```

### 4. Create the accounts

There is no sign-up page: accounts are made at a shell prompt, on purpose, and
there is no way to become a manager except by someone with shell access saying
so. You will be asked for each password twice.

```bash
cd /srv/vitool
sudo -u vi .venv/bin/vi adduser you  --project projects/mycampaign --role manager
sudo -u vi .venv/bin/vi adduser ana  --project projects/mycampaign --role inspector
sudo -u vi .venv/bin/vi adduser ben  --project projects/mycampaign --role inspector
```

New inspectors can be added later **while the server is running** — no restart,
and nothing is reallocated, because work is only handed out when somebody asks
for a batch.

### 5. Check it works

```bash
curl -s https://vi.example.org/healthz
# {"status":"ok"}
```

Then open `https://vi.example.org` in a browser. You should see a padlock and no
warning, then the login form. Sign in, choose a batch size, and you are looking
at a spectrum.

That is the deployment. Everything below is about keeping it.

### 6. Turn on backups

Two mechanisms, because there are two files that matter and they are different
kinds of thing:

* **`events.jsonl`** is the record — every judgement anyone has ever made. It is
  irreplaceable.
* **`vi.sqlite`** is a fast view of that record. `vi rebuild` reconstructs it
  from the log at any time, so losing it costs a minute.

Litestream can only replicate SQLite, so it covers the *second* one. A one-minute
timer copies the first. **Set up both** — Litestream alone continuously protects
the file you could have regenerated, and never touches the one you could not.
See [ADR 0005](docs/adr/0005-backups-follow-the-log.md).

Create a bucket at any S3-compatible provider (Backblaze B2 and Cloudflare R2
are the cheap ones), then:

```bash
sudo mkdir -p /etc/vitool
sudo tee /etc/vitool/backup.env >/dev/null <<'EOF'
BUCKET=your-bucket
S3_ENDPOINT=https://s3.us-west-002.backblazeb2.com
AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
EOF
sudo tee /etc/vitool/litestream.env >/dev/null <<'EOF'
LITESTREAM_ACCESS_KEY_ID=...
LITESTREAM_SECRET_ACCESS_KEY=...
EOF
sudo chmod 600 /etc/vitool/*.env
sudo nano /etc/litestream.yml        # fill in bucket, endpoint and region

sudo systemctl enable --now litestream vi-backup.timer
sudo systemctl start vi-backup.service      # run one now rather than waiting
journalctl -u vi-backup.service -n 5        # should end without an error
litestream snapshots /srv/vitool/projects/mycampaign/var/vi.sqlite
```

Also copy the project directory and your subset FITS somewhere once. They never
change, so they need no replication — and with them, `index.sqlite` is a
minute's work to regenerate.

### 7. Restoring, if the server is lost

**The order matters, and getting it wrong destroys work.** Restore the log
first, then the database, then reconcile:

```bash
# 1. the record
aws s3 cp s3://your-bucket/mycampaign/events.jsonl \
    /srv/vitool/projects/mycampaign/var/events.jsonl --endpoint-url "$S3_ENDPOINT"

# 2. the database
litestream restore -o /srv/vitool/projects/mycampaign/var/vi.sqlite \
    s3://your-bucket/mycampaign/vi.sqlite

# 3. reconcile, BEFORE starting the server
sudo -u vi /srv/vitool/.venv/bin/vi rebuild-log --project /srv/vitool/projects/mycampaign
```

Why step 3: Litestream replicates the database every few seconds, while the log
is copied once a minute, so the restored database can hold judgements the
restored log does not. vitool treats the log as authoritative and rebuilds its
tables from it at startup — correct by design, but it would throw those newer
judgements away. `vi rebuild-log` writes the log back out from the database
first, so there is nothing to discard. It keeps the file it replaces as
`events.jsonl.superseded`.

If instead the *log* is the longer of the two, do nothing: starting the server
replays it, which is exactly what it is for.

Rehearse this once, into a scratch directory, before you need it. A backup you
have never restored is a hypothesis.

### 8. Day to day

```bash
systemctl status vi              # is it running?
journalctl -u vi -f              # what is it doing right now
journalctl -u vi -n 50           # the last 50 lines, after a failure
systemctl restart vi             # see the warning below
```

Upgrading:

```bash
cd /srv/vitool && sudo -u vi git pull
sudo -u vi .venv/bin/pip install .
sudo systemctl restart vi
```

**Tell your inspectors before restarting.** A restart ends every session, and
ending a session returns its unfinished batch to the pool
([ADR 0004](docs/adr/0004-batch-lease-allocation.md)). Recorded answers are
untouched; people simply lose their place and take a fresh batch. Restart when
nobody is working, or accept a small interruption.

### When something is wrong

| Symptom | Look here |
|---|---|
| Browser shows a certificate warning | `journalctl -u caddy -n 50` — usually DNS was not ready when Caddy first tried. Fix the A record, then `systemctl restart caddy`. |
| "502 Bad Gateway" | vitool is not running: `systemctl status vi`, then `journalctl -u vi -n 50`. |
| Site does not respond at all | Firewall or DNS: `sudo ufw status`, `dig +short vi.example.org`. |
| Service will not start | Almost always the project: a missing FITS file, or no index. The startup check names the cause. |
| Logins fail with no message | You are on plain HTTP somehow; the session cookie is refused. Check the padlock and that Caddy is proxying. |
| Everything is fine but slow | `curl -s -o /dev/null -w '%{time_total}\n' https://vi.example.org/healthz` separates a slow server from a slow plot. |

---

## Commands

| Command | Purpose |
|---|---|
| `vi index --project P` | Scan the project's FITS files into `index.sqlite`. |
| `vi serve --project P` | Run the inspection server (`--no-auth` for local solo work). |
| `vi adduser N --project P` | Create an account; `--role inspector\|manager`. |
| `vi passwd N --project P` | Change an account's password. |
| `vi users --project P` | List accounts and what they have done. |
| `vi export --project P --out F` | Write every result to CSV. |
| `vi rebuild --project P` | Rebuild `vi.sqlite` from `events.jsonl` alone. |
| `vi rebuild-log --project P` | The inverse: write `events.jsonl` back out from `vi.sqlite`, for a restore where the database is newer than the log. |
| `vi demo-data --out F` | Write synthetic spectra to try the tool with. |

---

## Keyboard

| Key | Action |
|---|---|
| drag on a line | move it |
| drag elsewhere | zoom to a wavelength range |
| `r`, double-click | reset the zoom |
| `b` | show the batch overview |
| `Enter` | record the form and advance |
| `s` | skip this object without recording |
| `u` | undo your record for this object |
| `c` | clip sky-residual spikes out of the y range |
| `y` | lock / unlock the y range |
| `←` `→` | nudge the selected marker one pixel (`shift` for ten) |
| `g` | select the next line group |
| `[` `]` | previous / next object |
| object id box | jump to a source you hold, by identifier |
| per-project | the form's own `shortcut` keys |

The object-id box searches **your current batch**, not the whole campaign —
those are the only sources you can move to. Typing an id you are not holding
says so rather than doing nothing.

---

## Development

```bash
pytest              # 357 tests, including the JavaScript suites via node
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

## Further reading

| Document | What it is for |
|---|---|
| [CONTEXT.md](CONTEXT.md) | The project's vocabulary — what *pool*, *batch*, *lease*, *judgement* and *skip* precisely mean. Read this before changing allocation or the record. |
| [VERIFY.md](VERIFY.md) | The manual acceptance pass, covering what a test cannot: that dragging feels instantaneous, that the plot is legible, that a deployed server really is encrypted. |
| [docs/adr/](docs/adr/) | Why the surprising decisions are the way they are — client-owned view state, the serialized plugin thread, the log being the record, batch leases, and the two-part backup. |
| [demand.md](demand.md) | The original specification this was built to. |
| [`vi/spec.py`](vi/spec.py) | The plotter contract, field by field. |
