# vitool documentation

Four kinds of document, split by what you are doing when you open one. The
distinction matters: a page that tries to teach *and* be exhaustive does neither.

| | For when you are… | Written as |
|---|---|---|
| **[Tutorial](#tutorial)** | learning, for the first time | one path that works, followed top to bottom |
| **[Guides](#guides)** | doing one specific job | a task, with the trade-offs stated |
| **[Reference](#reference)** | looking one thing up | exhaustive and dull; every key, every flag |
| **[Explanation](#explanation)** | wondering why it is like this | no instructions at all |

If you are new: read the tutorial in order. It takes about an hour and by the end
you will have inspected real spectra of your own.

---

## Tutorial

Follow these once, in order. Each ends with something working.

1. **[First run](tutorial/1-first-run.md)** — install vitool and inspect
   synthetic spectra on your own machine. No astronomy data needed. *(20 min)*
2. **[Your own data](tutorial/2-your-own-data.md)** — write the two small Python
   files that turn your FITS files into an inspection tool. *(45 min)*
3. **[Your first campaign](tutorial/3-first-campaign.md)** — accounts, handing
   work to several people, finding where they disagreed, exporting the
   results. *(30 min)*

## Guides

Dip into these when you have a job to do. They assume the tutorial is done.

* **[Deploying on a server](guides/deploying.md)** — from "it runs on my laptop"
  to "my colleagues type an address into a browser". Written for someone who has
  never done this; every term is explained.
* **[Backups and recovery](guides/backups.md)** — what to back up, why it is two
  things and not one, and how to rehearse a restore before you need it.
* **[Security](guides/security.md)** — what an attacker can actually try, what
  already stops them, and the handful of things you should do.
* **[Troubleshooting](guides/troubleshooting.md)** — symptom, then the one
  command that shows the cause.

## Reference

* **[`project.toml`](reference/project-toml.md)** — every section, every key,
  its type, its default, and what is rejected.
* **[The plot specification](reference/plotspec.md)** — every class and field
  your `plotter.py` can return.
* **[Commands](reference/cli.md)** — every `vi` subcommand and flag.
* **[Keyboard and mouse](reference/keyboard.md)** — every shortcut.
* **[Glossary](reference/glossary.md)** — two halves: the words this tool uses in
  a particular way (*pool*, *batch*, *lease*, *judgement*), and the web and
  server words the deployment guide needs (*VPS*, *DNS*, *TLS*, *systemd*).

## Explanation

Background. Nothing here tells you to do anything.

* **[Architecture](explanation/architecture.md)** — why your plotting code runs
  once per object and never again, and why that is what makes dragging a line
  feel instant.
* **[The record](explanation/the-record.md)** — why a text file is the source of
  truth and the database is disposable.
* **[The original specification](explanation/original-spec.md)** — what the tool
  was asked to be, before it existed.

### Architecture decision records

The five decisions that would otherwise look arbitrary. Each records what was
decided, the alternatives that were rejected, and what it would cost to change
course — so a future reader can disagree on the merits rather than guess.

| | Decides | Read it before changing |
|---|---|---|
| **[0001](adr/0001-client-owned-view-state.md)** | The browser owns all view state; your Python runs once per object | anything about the plot or its interaction |
| **[0002](adr/0002-serialized-plugin-thread.md)** | All plugin code runs on one serialized worker thread | anything touching threading or FITS handles |
| **[0003](adr/0003-the-log-is-the-record.md)** | The JSONL log is the record; SQLite is a view of it | the record, or how state is stored |
| **[0004](adr/0004-batch-lease-allocation.md)** | Work is leased in batches on request, not dealt in advance | how work is allocated |
| **[0005](adr/0005-backups-follow-the-log.md)** | Backups follow the log, not the database | backups or recovery |

0001 and 0003 are the two that explain most of the tool: read those if you read
only two.

## Contributing

* **[Development](contributing/development.md)** — the test suite, the linters,
  and the one file that keeps the two expression parsers honest.
* **[Manual checks](contributing/manual-checks.md)** — the acceptance pass a
  test cannot do: whether dragging *feels* instant, whether the plot is legible,
  whether a deployed server is really encrypted.
