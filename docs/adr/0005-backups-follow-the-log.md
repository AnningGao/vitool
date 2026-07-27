# 5. Backups follow the log, not the database

*Status: accepted (Phase 4).*

## Context

[ADR 0003](0003-the-log-is-the-record.md) makes `events.jsonl` the record and
`vi.sqlite` a materialized view of it: `vitool rebuild` reconstructs every table from
the log alone, so losing the database costs a minute and losing the log costs the
campaign.

[The specification](../explanation/original-spec.md) §3 names Litestream as the backup mechanism. Litestream replicates
**SQLite databases**. It cannot replicate a JSONL file, because there is nothing
for it to hook into — no WAL, no page cache, no shadow.

Configuring Litestream and stopping there is therefore an inversion: it would
continuously protect, to the second, the file we can regenerate, and never touch
the file we cannot. The setup would look thorough and be wrong in the one way
that matters.

## Decision

**Two mechanisms, one for each file.**

* **Litestream** replicates `vi.sqlite` continuously to object storage. It is
  worth having despite the database being derived: restoring it is faster than
  rebuilding, and it holds `sessions` and `cursor`, which the log does not.
* **A systemd timer** copies `events.jsonl` every minute. Two steps: snapshot
  under `flock --shared` — the same lock `EventLog.append` takes — then upload
  the snapshot with no lock held, so an inspector's submit never waits on the
  network.

A plain file copy is a legitimate backup here precisely because the log is
append-only: **any complete prefix of it is a valid log**. A copy racing an
append captures every judgement up to that moment and nothing malformed. This is
a property the format was chosen for, and it is why the JSONL needs no
Litestream-shaped machinery of its own.

The project directory and the spectra are copied once, by hand. They do not
change, and `index.sqlite` is derivable from them in seconds.

## The restore-ordering hazard

The two mechanisms run at different frequencies — Litestream every few seconds,
the log timer every minute — so **after a restore the database can be ahead of
the log**. That state is not untidy, it is destructive:
`RuntimeStore._recover()` compares the last event id in each and, on any
mismatch, rebuilds every table from the log. Starting the server on a restored
pair therefore *deletes* the judgements the database had and the log did not.

That behaviour is correct and is not being changed: the log is the record, and
recovery deferring to it is the whole point. What was missing was a way to make
the log whole first, so `vitool rebuild-log` was added — the inverse of `vitool rebuild`,
writing `events.jsonl` back out from the `events` table. The documented restore
order is log, then database, then `vitool rebuild-log` **before** the server starts.

Two tests pin this: one demonstrates the loss when the server is started
naively, so the hazard is visible rather than described, and one shows
`vitool rebuild-log` preventing it.

## Consequences

Backups take two units instead of one, and `README.md` has to explain why rather
than presenting Litestream as the answer. That explanation is the point: an
operator who believes the database is the backup will make exactly the wrong
call under pressure.

A total loss of the server costs at most one minute of judgements — the log
timer's interval — which is also the bound worth quoting to inspectors.

Restoring is a procedure with an order that must be followed, which is a real
cost compared with a single `litestream restore`. It is mitigated by the
procedure being in the README, by `vitool rebuild-log` keeping the file it replaces
as `events.jsonl.superseded`, and by the recommendation to rehearse a restore
once before needing one.

### Found while writing this

Recovery had never worked on a populated database. `rebuild_tables` drops and
recreates `events`, which `results.event_id` references, so with foreign keys
enforced the drop failed with `FOREIGN KEY constraint failed` on any database
holding a judgement — that is, every database worth recovering. It went unnoticed
because `vitool rebuild` writes into a *fresh* file, where `results` is empty, and no
test exercised in-place recovery against real content. Fixed by suspending
foreign-key enforcement for the rebuild, which is safe because `replay`
repopulates both tables from the same log before enforcement returns.
