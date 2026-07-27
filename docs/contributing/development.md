# Development

```bash
conda activate vitool
pip install -e ".[dev]"

pytest -q                    # the whole suite, JavaScript included
ruff check . && mypy
```

Tests generate their own synthetic FITS files and need no real data. The suite
runs in about twenty seconds.

---

## Layout

| Path | What it is |
|---|---|
| `vi/` | The package. `app.py` assembles the server; `api/` holds the endpoints; `static/` is the browser code. |
| `vi/spec.py` | The plotter contract — the one file a project author reads. |
| `vi/config.py` | `project.toml` parsing and validation. |
| `vi/store.py`, `vi/eventlog.py` | The record. |
| `vi/batch.py`, `vi/assign.py` | Who gets which sources. |
| `projects/example/` | A working project, used by the tutorial and the tests. |
| `deploy/` | Caddy, systemd and Litestream configuration, plus the installer. |
| `tests/js/*.mjs` | Browser logic, run under node without a DOM. |

## The JavaScript tests

The browser code is not incidental: the expression evaluator decides what number
an inspector records. It is tested under node, with no DOM, by keeping the
interesting logic in pure functions.

```bash
node tests/js/test_expr.mjs      # or any of the others
pytest tests/test_js.py          # the same suites, via pytest
```

The DOM-building halves are covered by [the manual checks](manual-checks.md).

## The one file that stops the two parsers drifting

There are **two implementations of the readout expression grammar** — one in
Python (`vi/exprcheck.py`) that validates at startup, one in JavaScript
(`vi/static/expr.js`) that evaluates at 60 Hz. They must agree exactly, or a
project passes validation and then shows wrong numbers.

[`tests/expr_cases.json`](../../tests/expr_cases.json) is a table of cases driven
by both suites. **It is the only thing keeping them honest — add to it when you
touch either.**

## The frontend

No build step, no bundler, no framework. Plain ES modules and one vendored
dependency, uPlot (`vi/static/vendor/`, v1.6.32). Editing `vi/static/*.js` needs
only a browser reload.

That is a deliberate constraint, not an accident. See
[the original specification](../explanation/original-spec.md) §3.

## Documentation tests

`tests/test_docs.py` keeps the reference pages from rotting:

* every `project.toml` key the parser accepts must appear in
  [`reference/project-toml.md`](../reference/project-toml.md);
* every CLI subcommand must appear in [`reference/cli.md`](../reference/cli.md);
* every public class in `vi/spec.py` must appear in
  [`reference/plotspec.md`](../reference/plotspec.md);
* every relative link in the docs must resolve.

So adding a config key without documenting it fails the suite. That is the
intent.

## Conventions

* **Type-annotate everything.** `mypy` runs in strict mode.
* **Comment the non-obvious rationale, not the code.** A comment restating what
  the line does is noise; a comment saying why it is not the obvious thing is the
  reason anyone can change it later.
* **Docstrings on every public function** in `spec.py`, `plugin.py` and the
  plugin contract — project authors read those, not the source.
* **A test should fail for one reason.** When adding one, check it fails against
  the unfixed code; a test that cannot fail is worse than no test, because it
  looks like coverage.

## Decisions

Five decisions are recorded in [`docs/adr/`](../adr/), each with the alternatives
that were rejected and what it would cost to change course. Read the relevant one
before changing:

| Changing… | Read |
|---|---|
| how the plot or its interaction works | [0001](../adr/0001-client-owned-view-state.md) |
| anything touching plugin threading or FITS handles | [0002](../adr/0002-serialized-plugin-thread.md) |
| the record, or how state is stored | [0003](../adr/0003-the-log-is-the-record.md) |
| how work is allocated | [0004](../adr/0004-batch-lease-allocation.md) |
| backups or recovery | [0005](../adr/0005-backups-follow-the-log.md) |

New decisions that are hard to reverse, surprising without context, and the
result of a real trade-off get an ADR of their own. Nothing else does.

## Related

* [Manual checks](manual-checks.md) — what the suite cannot cover
* [Glossary](../reference/glossary.md) — the vocabulary the code uses
