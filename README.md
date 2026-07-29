# vitool

A tool for collaborative visual inspection of one-dimensional astronomical
spectra. Several people work through the same dataset from their own browsers;
every judgement is attributable, resumable and auditable.

You write two small Python files — how to load a spectrum, how to plot it — and
vitool turns them into a web application: inspectors sign in, are handed a batch
of sources, drag redshift-locked line groups onto features, and record an answer
per object.

## What it is for

Most visual-inspection tools are built for one survey, and they are good at it —
they know that survey's file layout, its lines, and the questions it asks. That
is exactly what makes them awkward to point at a different dataset, or at the
same dataset with a different question.

vitool inverts that. **The survey-specific part is yours**: two short Python
files saying how to read a spectrum and what to draw. Everything that is the same
for every campaign — accounts, dividing work between inspectors, an audit trail,
measuring agreement, serving it over the web — is what the tool provides.

| | |
|---|---|
| **The plot is yours, and still interactive** | You define the panels, traces, lines and readouts in ordinary Python — a grid of axes if one is not enough, much as in matplotlib. Zooming and dragging then run entirely in the browser and issue **zero network requests**, so a line follows the pointer in under a millisecond even on a spectrum of several thousand pixels. |
| **Line groups, not single lines** | Give a set of features at rest wavelength and they move as one. In the quasar example: drag Ly-α onto a candidate peak, and C IV, C III] and Mg II jump to where that identification demands — if they all land on features, the redshift is right. That judgement is much harder to make one line at a time. Those lines may sit in **separate panels**, each zoomed on its own transition, and still share the one redshift. The measured value is filled into the form, so nobody transcribes a number they could point at. |
| **Several inspectors, no collisions** | Each requests a batch and holds it; nobody else is offered those sources. Close a laptop and the unfinished remainder returns to the pool within ninety seconds — but never the answers already given. |
| **Agreement you can measure** | Ask for two inspections per object and the manager's view lists exactly where the two disagreed, with the numeric spread. That is the point of inspecting twice, and it is usually the part left to a spreadsheet. |
| **A record that survives being wrong** | Judgements are appended to a text file that is never edited; a correction is a new entry naming the one it supersedes. So the record answers "who changed their mind, and when", and the database is rebuilt from that file on demand. |
| **Reachable by a URL** | One command on a rented server gives your collaborators an address. Nothing for them to install, no data for them to download, no VPN. |

## A taste

```bash
pip install -e ".[dev]"

vitool demo-data --out projects/example/var/demo.fits --n 50   # synthetic spectra
vitool index     --project projects/example                     # catalogue them
vitool adduser you --project projects/example --role manager
vitool serve     --project projects/example --port 8000
```

Open <http://127.0.0.1:8000>, sign in, and drag the red line.

That is vitool running on your own machine, which is all it needs for one person.
For a team, [deploy it](docs/guides/deploying.md) — a rented server at about $5 a
month, and a guide written for people who have never done it.

## Documentation

**New here? Start with [the tutorial](docs/tutorial/1-first-run.md).** It takes
about an hour and ends with you inspecting your own spectra.

| | |
|---|---|
| [**Tutorial**](docs/README.md#tutorial) | Learning, first time. Install → your own FITS files → a campaign with several inspectors. |
| [**Guides**](docs/README.md#guides) | One job at a time: [deploying](docs/guides/deploying.md), [backups](docs/guides/backups.md), [security](docs/guides/security.md), [troubleshooting](docs/guides/troubleshooting.md). |
| [**Reference**](docs/README.md#reference) | [`project.toml`](docs/reference/project-toml.md), [the plot spec](docs/reference/plotspec.md), [commands](docs/reference/cli.md), [keyboard](docs/reference/keyboard.md), [glossary](docs/reference/glossary.md). |
| [**Explanation**](docs/README.md#explanation) | [Why the plot is client-side](docs/explanation/architecture.md), [why a text file is the record](docs/explanation/the-record.md), and the [decisions](docs/adr/) behind both. |

The deployment guide assumes you have never hosted a web service and explains
every term it uses.

## Requirements

Python 3.11+. Reads FITS with `fitsio`; plots with [uPlot](https://github.com/leeoniya/uPlot)
in the browser. No build step, no frontend framework, no bundler.

Contributions: [docs/contributing/development.md](docs/contributing/development.md).

## Licence

See [LICENSE](LICENSE).
