# Commands

Every `vi` subcommand and flag. `--project` always takes a **directory** — the
one holding `project.toml` — and accepts any path, not only one inside the
repository.

```
vitool index | serve | adduser | passwd | users | export | rebuild | rebuild-log | demo-data
```

---

## `vitool index`

Scan the project's FITS files and record where every object lives.

```bash
vitool index --project P [-v]
```

| Flag | Notes |
|---|---|
| `--project P` | Required. |
| `-v`, `--verbose` | Per-file progress. |

Writes `index.sqlite`: for each object its file, HDU, row, campaign position, and
`meta_columns`. Derived state — safe to delete and regenerate.

Run it again after changing `glob`, `id_list`, `id_column`, `table_hdu` or
`meta_columns`. **Check the object count it prints.**

---

## `vitool serve`

Run the inspection server.

```bash
vitool serve --project P [--host H] [--port N] [--log-level L] [--no-auth]
```

| Flag | Default | Notes |
|---|---|---|
| `--project P` | required | |
| `--host` | `127.0.0.1` | The address to listen on. **Leave this alone** on a deployed server: `127.0.0.1` means only this machine can connect, so the only route in is through Caddy. |
| `--port` | `8000` | |
| `--log-level` | `info` | `debug`, `info`, `warning`, `error`. |
| `--no-auth` | off | No login; every request acts as a built-in `local` account. |

Before accepting a connection it runs a **startup self-check**: imports your
`loader.py` and `plotter.py`, renders the first object, and validates every
readout expression and form binding. A broken project fails here rather than on
somebody's hundredth spectrum.

`--no-auth` **refuses any non-loopback `--host`**, and prints a warning. It is
for working alone on your own machine; without a password on the door, a public
address would hand the whole record to anyone who found the port.

Note that a restart ends every session and returns unfinished batches to the
pool. Recorded answers are untouched.

---

## `vitool adduser`

Create an account. There is no sign-up page anywhere in vitool.

```bash
vitool adduser NAME --project P [--role inspector|manager]
```

| Flag | Default | Notes |
|---|---|---|
| `NAME` | required | Positional. |
| `--project P` | required | |
| `--role` | `inspector` | `inspector` or `manager`. |

Prompts for the password twice; nothing is echoed. Passwords are hashed with
argon2 and never stored or logged in the clear.

**Safe to run against a running server** — no restart, and nothing is
reallocated, because nothing is allocated until an inspector asks for a batch.

A **manager** can additionally see everyone's records, compare them, revert any
of them, and export.

---

## `vitool passwd`

```bash
vitool passwd NAME --project P
```

Prompts twice. The new hash is appended to the event log, so `vitool rebuild`
restores the current password rather than an old one.

---

## `vitool users`

```bash
vitool users --project P
```

Lists accounts with their role and what they have recorded.

---

## `vitool export`

```bash
vitool export --project P --out FILE
```

Writes every result to CSV: one row per (inspector, object), carrying your
`meta_columns` alongside the answers so it can be joined back to your catalogue.

Managers can also download it from `/admin`. Parquet is offered instead when
`pyarrow` happens to be installed.

> Opening the result in Excel? See the note on formula injection in
> [security](../guides/security.md).

---

## `vitool rebuild`

Rebuild `vi.sqlite` from `events.jsonl` alone.

```bash
vitool rebuild --project P [--into FILE]
```

| Flag | Notes |
|---|---|
| `--into FILE` | Write here instead of the project's database — use this to **compare** without replacing anything. |

This is the proof that the log really is the record. Deleting `vi.sqlite` and
restarting has the same effect; this makes it explicit.

---

## `vitool rebuild-log`

The inverse: write `events.jsonl` back out from `vi.sqlite`.

```bash
vitool rebuild-log --project P [--db FILE] [--out FILE]
```

| Flag | Notes |
|---|---|
| `--db FILE` | Read this database instead of the project's. |
| `--out FILE` | Write here instead of the project's log. |

**For one situation only:** a restore in which the database is *ahead of* the
log. Litestream replicates the database every few seconds while the log is
copied once a minute, so after a disaster the restored database can hold
judgements the restored log does not — and starting the server would then rebuild
from the shorter log and discard them.

Run this first and the log is the longer of the two, so startup has nothing to
undo. It keeps the file it replaces as `events.jsonl.superseded`.

See [backups and recovery](../guides/backups.md#restoring).

---

## `vitool demo-data`

Write synthetic spectra, so the tool can be tried without real data.

```bash
vitool demo-data --out FILE [--n 50] [--seed 0]
```

| Flag | Default |
|---|---|
| `--out FILE` | required |
| `--n` | `50` |
| `--seed` | `0` |

Produces a FITS file in the layout `projects/example` expects: a catalogue table,
a shared wavelength grid, and row-aligned flux and inverse variance.

---

## Exit codes

`0` success. `1` a project or record error, with the reason on stderr. `2`
misuse — for example `--no-auth` with a public `--host`.
