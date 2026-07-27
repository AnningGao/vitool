# 1. First run

**What you will have at the end:** vitool running on your own machine, showing
synthetic spectra in your browser, with a judgement of yours recorded to disk.

**What you need:** a terminal, and conda or Python 3.11+. No astronomy data —
this tutorial generates its own.

**Time:** about twenty minutes.

---

## What we are actually doing

vitool is a **web application**, which here means: a program that runs on a
computer and answers requests from a browser. That sounds like it needs a server
somewhere on the internet, but it does not. For this tutorial the program runs on
*your* machine and your browser talks to it without any network involved.

Two words you will see in a moment:

* **localhost** (and its numeric form **127.0.0.1**) means *this computer*. A
  browser asked for `http://127.0.0.1` never reaches the internet; the request
  goes to a program on your own machine. Nobody else can reach it.
* A **port** is a numbered door on a computer, so that several programs can each
  answer requests without confusion — like extension numbers behind one phone
  line. We will use port 8000, written `127.0.0.1:8000`.

Later, [the deployment guide](../guides/deploying.md) puts the same program on a
rented computer so other people can reach it. Nothing about the program changes.

## Step 1 — Install

```bash
conda create -n vitool python=3.11
conda activate vitool
git clone https://github.com/your-org/vitool.git
cd vitool
pip install -e ".[dev]"
```

`-e` installs it in "editable" mode, meaning Python uses the files in this
directory rather than copying them elsewhere. Useful while you are changing
things; harmless if you are not.

Check it worked:

```bash
vitool --help
```

You should see a list of subcommands: `index`, `serve`, `adduser`, and others.
If you get `command not found`, the environment is not active — run
`conda activate vitool` again.

## Step 2 — Make some spectra

Real spectra come later. For now, generate synthetic ones so that everything
downstream can be checked against a known answer:

```bash
vitool demo-data --out projects/example/var/demo.fits --n 50
```

```
wrote 50 synthetic spectra to projects/example/var/demo.fits
```

This writes a FITS file containing 50 fake quasar spectra — a continuum, some
emission lines at known redshifts, and noise.

## Step 3 — Build the index

```bash
vitool index --project projects/example
```

```
indexing project 'example' from 1 file(s)
wrote 50 objects to /path/to/projects/example/var/index.sqlite
```

**What just happened.** vitool read the FITS file and wrote down, for every
object, where to find it: which file, which HDU, which row. That little
catalogue is the **index**, and it is what makes opening one spectrum out of a
million fast. It is stored in SQLite, a database that lives in a single file and
needs no server of its own.

The index is *derived* — you can delete it and run `vitool index` again at any time.

**If it fails:** the most common cause is `glob` in `project.toml` pointing at a
file that is not there. The error names the path it tried.

## Step 4 — Make yourself an account

```bash
vitool adduser you --project projects/example --role manager
```

You will be asked for a password twice. Nothing is echoed as you type.

```
created manager 'you'
no work allocated — they will take a batch when they sign in
```

There is no sign-up page anywhere in vitool: accounts are made at a shell
prompt, on purpose. The person with shell access decides who can see the data.

A **manager** can do everything an inspector can, and additionally see everyone's
records and export them. Working alone you want to be a manager.

That second line — "no work allocated" — is worth noticing. vitool does not deal
out work when an account is created. Inspectors ask for a batch when they sign
in. [Tutorial 3](3-first-campaign.md) covers why.

## Step 5 — Start the server

```bash
vitool serve --project projects/example --port 8000
```

```
INFO vi.app: project 'example' validated: 50 objects, first object ... renders in 24000 bytes
INFO:     Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

That first line is a **startup self-check**: before accepting a single
connection, vitool imports your plotting code and renders the first object with
it. A project that is broken fails here, loudly, rather than on somebody's
hundredth spectrum.

Leave this running. It occupies the terminal; open a second one if you need a
shell.

## Step 6 — Inspect something

Open <http://127.0.0.1:8000> in a browser and sign in with the account you made.

You will be asked **how many sources you want this session**. Type 10. This is a
**batch**: vitool hands out work in batches you ask for, rather than assigning
you the whole campaign up front. Take 10.

You should now be looking at a spectrum. Try these in order:

1. **Drag the red vertical line.** It is Ly-α. The readout box follows it
   continuously, showing the observed wavelength, the implied redshift, and the
   flux at that point.

   Open your browser's developer tools (F12) → Network tab, and drag again.
   **Zero requests.** Everything about the plot happens in the browser; nothing
   asks the server for anything. That is the central design decision, and
   [Architecture](../explanation/architecture.md) explains why.

2. **Drag anywhere else** to zoom into a wavelength range. Press `r` or
   double-click to zoom back out.

3. **Answer the form** on the right and press `Enter`. The page records your
   judgement and moves to the next spectrum.

4. **Press `[`** to go back. Your answer is there, with a green banner saying
   when you made it.

5. **Press `u`** to undo it. The answer clears, but — see the next step — it is
   not deleted.

## Step 7 — Look at what was recorded

In your second terminal:

```bash
cat projects/example/var/events.jsonl
```

```
{"id":1,"ts":"2026-...","user":"you","kind":"user_add","payload":{...}}
{"id":2,"ts":"2026-...","user":"you","kind":"submit","object":"...","payload":{"quality":"good","z_vi":2.51}}
{"id":3,"ts":"2026-...","user":"you","kind":"revert","object":"...","payload":{"event_id":2}}
```

This file is **the record**. One line per event, appended and never edited. Your
undo did not delete the judgement — it appended a `revert` naming it. Both are
still there, which is what makes the record auditable: you can always answer
"who said what, and when did they change their mind".

The database, `var/vi.sqlite`, is a *convenience view* of this file. Prove it:

```bash
rm projects/example/var/vi.sqlite
vitool rebuild --project projects/example
```

```
replaying /path/to/projects/example/var/events.jsonl
rebuilt /path/to/projects/example/var/vi.sqlite from 3 events
```

Everything came back from the text file. This is why **`events.jsonl` is the one
file you must back up** — see [The record](../explanation/the-record.md).

## What you have learned

* vitool runs as a program on a machine; a browser talks to it over a port.
* `vitool index` builds a catalogue of where each spectrum lives.
* Accounts are created at a shell prompt; there is no sign-up.
* Work is handed out in **batches** an inspector asks for.
* The plot is entirely client-side — dragging and zooming never touch the server.
* Every judgement is appended to `events.jsonl`, which can rebuild the database.

## Next

**[2. Your own data →](2-your-own-data.md)** — replace the synthetic spectra with
your own FITS files.

Stop the server with `Ctrl-C` when you are done.
