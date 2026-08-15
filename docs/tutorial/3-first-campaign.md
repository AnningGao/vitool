# 3. Your first campaign

**What you will have at the end:** two inspectors working through the same
dataset without colliding, a list of the objects they disagreed about, and a CSV
you can open in pandas.

**Before you start:** finish [2. Your own data](2-your-own-data.md).

**Time:** about thirty minutes.

---

## What a campaign is

A **campaign** is one dataset, one set of questions, and a group of people
working through it. The things you have to decide are:

1. **How many people must judge each object?** One is fine for triage. Two lets
   you measure agreement, which is the only way to know whether the answers mean
   anything.
2. **Who is doing it?**
3. **How does work get divided up** so two people do not spend an afternoon on
   the same spectra?

vitool answers the third for you. The first two are yours.

## Step 1 — Decide how many inspections

```toml
[assignment]
inspections = 2        # how many DISTINCT inspectors must judge each object
order       = "index"  # tie-break: campaign order
```

`inspections = 2` means **two different people**, not two submissions. One person
changing their mind counts once, always.

A consequence worth knowing before you set it: **with fewer accounts than the
target, no object can ever finish.** With `inspections = 3` and two inspectors,
the pool empties and the campaign sits incomplete. vitool says so on the page
rather than stalling silently, but it is easier to notice here.

`order = "shuffle"` is the alternative: a stable per-inspector shuffle, so that
fatigue late in a session does not always land on the same end of your ranked
list. Use `"index"` when your `id_list` is a ranking you want followed.

## Step 2 — Create the accounts

```bash
cd ~/campaigns/myproject
vitool adduser ana --project . --role inspector
vitool adduser ben --project . --role inspector
vitool adduser you --project . --role manager
vitool users --project .
```

**Choose long passwords.** Four unrelated words beats a short complicated string,
and it is the single most useful security measure you can take — see
[the security guide](../guides/security.md). Generate them yourself and hand them
out; do not let people pick their own.

Accounts can be added later **while the server is running**, with no restart.
Nothing is reallocated, because nothing was allocated in the first place.

## Step 3 — Understand how work is handed out

This is the part that differs most from what you might expect, and it is worth
five minutes.

**Nothing is allocated when a project is created or when an account is added.** A
signed-in inspector asks for a **batch** of however many sources they intend to
do, works through it, then chooses whether to take another.

While an inspector holds a batch, those sources are **leased** to them: invisible
to everyone else. That is what stops two people annotating the same spectrum by
accident.

A source is offered to an inspector when:

* it has not yet reached `inspections`;
* nobody else is holding it;
* **they have not already judged it** — the target counts distinct people, so
  the same person twice is not two inspections.

Among those, the order is: sources **they have not skipped**, then **fewest
inspections so far** (a source at 0 outranks one at 1, so the campaign fills in
evenly instead of finishing a few objects while others sit untouched), then
campaign rank.

A skipped source is **deprioritised, not excluded.** It comes back once
everything else available to that inspector is exhausted, and the page says so
when it does — being shown something you deliberately passed over, with no
indication that you had, invites an accidental answer. This also means a source
several people skip cannot quietly vanish below its target; the admin view lists
repeatedly-skipped sources instead, which usually says something about the source
rather than the inspectors.

### When a batch comes back

**Stopping work returns the unfinished remainder to the pool.** Signing out, a
server restart, a session expiring — and, the common case, simply going away.

That last one is detected by a **heartbeat**: the open page says "still here"
every 20 seconds, and `lease_grace_seconds` of silence releases the lease.
Closing a tab, quitting the browser, shutting a laptop and pulling the plug all
look identical from the server, and are all handled the same way. A browser
cannot reliably announce any of them — the events that try (`pagehide`,
`beforeunload`) fire on an ordinary reload too, so acting on them would scatter a
batch every time somebody pressed F5.

So the pool is always an honest picture of what still needs doing. The cost is
that an interrupted batch is not restored: you sign in and take a fresh one.
**Recorded answers are untouched** — only sources you had not got to go back.

Coming back within the grace window changes nothing; a reload takes a second and
the new page resumes its heartbeat immediately.

```toml
[batch]
size                = 20   # pre-filled in the inspector's box
max                 = 200  # most one lease may hold
lease_grace_seconds = 90   # silence this long and the batch returns to the pool
idle_minutes        = 120  # a session quiet this long ends entirely
```

`max` matters with several inspectors: without it one person can lease the whole
campaign and leave everyone else with an empty pool.

## Step 4 — Watch it work

Start the server and open **two browsers** — or one normal window and one private
window, so the sessions are separate.

```bash
vitool serve --project . --port 8000
```

Sign in as `ana` in one and `ben` in the other, taking 5 sources each.

* **Their batches share no source.** Compare the ids.
* Both can record at the same time; neither sees the other's answers.
* The inspection count in the header reflects **everyone's** work, not just
  yours.

Now sign `ana` out mid-batch. Have `ben` take another batch: he can now be
offered the sources she left. Her recorded answers are still hers.

Press `b` (or *batch view*) to see every source you are holding with its state —
inspected, skipped, or not yet — alongside its catalogue columns and your answer.
Clicking a row jumps to it.

### Recording faster, at a price

If a campaign's form is a single radio, three actions per source — answer,
`Enter`, wait — become one:

```toml
[form]
auto_advance = true
```

Answering the last required field then records and moves on **immediately**. It
is off by default and deliberately called dangerous, because a misclick becomes
a recorded judgement on a source that is no longer on screen. The recovery is
`[` then `u`, and the page says so in a banner it does not let you dismiss.

Four things it will not do: fire on a source you have already answered, fire
because a dragged marker filled a bound field, fire part-way through typing in a
text box, or read a key you typed into a box as a shortcut — asking for a batch
of `20` is not an answer of `2`. Full rules in
[`project.toml`](../reference/project-toml.md#auto_advance--the-dangerous-mode).

Mark other fields required when they must be answered too, so it waits for them:

```toml
[[form.fields]]
name     = "z_vi"
type     = "number"
required = true
```

## Step 5 — The manager's view

Sign in as your manager account and open `/admin`.

Three views:

* **Results** — every judgement, filterable by inspector and by source, each one
  revertable. A manager's revert appends a `revert` naming *them*, and restores
  the inspector's previous answer. Nothing is ever deleted.
* **Disagreement** — sources judged more than once where the answers differ, with
  the gap shown for numeric fields. **This is the reason to set `inspections`
  above 1 at all.** The counts tell you two people looked; only a comparison
  tells you whether they saw the same thing. Sources repeatedly skipped by
  *different* people are listed alongside.
* **Inspectors** — who has recorded what, who is signed in, who is holding work.

### Reordering a table

**Click a column heading to sort by it; click it again to reverse.** An arrow
marks the column in use. It costs no request — the whole table is already in the
browser — so it is instant however many records there are.

This is how you ask the questions the default order cannot answer:

| Sort by | Answers |
|---|---|
| **Recorded**, descending | What came in most recently — the natural check after an afternoon's work. |
| **Inspector** | One person's records together, each of them still in source order. |
| **Answers** in the Disagreement view | The *widest* numeric disagreements first, which are the ones worth your time; 2.35 versus 1.81 is a different problem from 2.35 versus 2.36. |
| **Recorded** or **Skipped** in Inspectors | Who has got through the most, and who has been passing on a lot. |

Two details worth knowing, because they are where sortable tables usually
mislead:

* **Recorded sorts by the real time, not by the text in the cell.** The cell
  shows a local date, and ordering those as text would put April before January.
* **Blanks always sort last**, whichever direction you pick. A gap is not a small
  value, and reversing a column to see the other end should not fill the top of
  it with nothing.

Sorting is a view, not a filter: every row is still there, and the sort stays
put when you revert a record. The `export CSV` link always writes the campaign's
own order, so an export is reproducible no matter what you were looking at.

## Step 6 — Get the results out

```bash
vitool export --project . --out results.csv
```

The export carries your `meta_columns` alongside the answers, so it can be joined
back to your catalogue:

```python
import pandas as pd

results = pd.read_csv("results.csv")
results.head()
#    object_id  user                 ts  event_id       Z   SNR  quality   z_vi
# 0  3962...      ana  2026-07-27T10:14         7  2.4131  6.2     good  2.4128
```

One row per (inspector, object). With `inspections = 2` each object appears
twice, which is what makes agreement measurable:

```python
# Where did two inspectors disagree about quality?
disagreed = results.groupby("object_id")["quality"].nunique()
disagreed[disagreed > 1]

# How far apart were their redshifts?
spread = results.groupby("object_id")["z_vi"].agg(["mean", "std", "count"])
spread[spread["count"] > 1].sort_values("std", ascending=False).head()
```

Parquet is offered instead of CSV when `pyarrow` happens to be installed.

> **Opening the CSV in Excel?** Read the note on formula injection in
> [the security guide](../guides/security.md) first. Free-text answers can
> contain things Excel treats as formulas.

## What you have learned

* `inspections` counts **distinct people**, and needs at least that many accounts.
* Work is leased in batches on request; nothing is dealt in advance.
* Leaving — however you leave — returns the unfinished remainder to the pool, but
  never your answers.
* Skips are deprioritised, not discarded, and are visible to the manager.
* Disagreement, not the count, is what tells you the answers mean something.

## Where next

* **[Deploying on a server](../guides/deploying.md)** — so inspectors elsewhere
  can reach it by typing an address, instead of you forwarding a port.
* **[Backups](../guides/backups.md)** — before the campaign is worth anything.
* **[Security](../guides/security.md)** — before it faces the internet.
