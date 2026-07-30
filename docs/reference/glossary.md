# Glossary

Two halves:

* **[The words this tool uses](#the-data-being-inspected)** — *pool*, *batch*,
  *lease*, *judgement*, and the rest. These are used in exactly this sense
  throughout the code, the tests and the interface. Where a term is easily
  confused with a near neighbour — a *skip* and a *judgement*, a *batch* and a
  *lease* — the definition says what the distinction is for.
* **[Web and server words](#web-and-server-words)** — *VPS*, *DNS*, *TLS*,
  *systemd*, and the rest of what the [deployment guide](../guides/deploying.md)
  needs. Skip this half entirely if you are only running vitool on your own
  machine.

Definitions only, no instructions. See [the docs index](../README.md) for how to
do things, and [the ADRs](../adr/) for why the surprising decisions were made.

---

## The data being inspected

- **Object** — one thing an inspector looks at and judges: a single
  one-dimensional spectrum, identified by a text **object identifier** that is
  unique across the campaign. In the survey files this project was built
  against, an object is one *row* of a catalog table, with its flux and
  inverse variance at the same row number of other HDUs in the same file.
- **Index** — the mapping from object identifier to where that object's data
  lives (file, HDU, row) plus a few catalog columns copied alongside it. Built
  offline, entirely derived, and disposable: it can always be rebuilt from the
  source files.
- **Campaign** — the set of objects a project covers, and the order they are
  offered in. Narrowing a large survey to a campaign is what an **id list**
  does, and the order of that list is the campaign's own ranking.
- **Pool** — the sources currently available to a given inspector: not yet at
  their inspection target, not held by anyone else, and not already judged by
  that inspector. The pool is a view, not a list somebody maintains.
- **Batch** — the sources an inspector asks for and is handed at one time. They
  choose how many. Nothing is allocated before they ask.
- **Lease** — an inspector's hold on the sources in their batch. It makes them
  invisible to everyone else, and it ends when they stop working — by signing
  out, a server restart, session expiry, or going quiet. Whatever is unfinished
  returns to the pool.
- **Heartbeat** — an open page saying its inspector is still there. Presence is
  stated, never inferred from a farewell: closing a tab announces nothing, and
  the browser events that come closest fire on an ordinary reload too. **Going
  quiet** — no heartbeat for the **grace window** — is therefore what "left"
  means, and it means the same thing for a closed tab, a shut laptop and a dead
  machine.

## The plugin contract

- **Project** — a directory holding a `project.toml`, a **loader** and a
  **plotter**. One running server serves one project.
- **Loader** — the project's Python function turning an object identifier into
  whatever arrays and scalars the plotter needs.
- **Plotter** — the project's Python function turning a loader's output into a
  **PlotSpec**. Runs exactly once per object.
- **PlotSpec** — the declarative description of what to draw and what may be
  interacted with: **panels**, **traces**, **vertical lines**, axis labels, and
  initial limits. It is the entire contract between Python and the browser.
- **Panel** — one cell of the figure, with its own traces and its own y axis;
  the analogue of one matplotlib axes. A spec with several is laid out
  row-major into a grid. Panels are only *windows*: a marker drawn in three of
  them is still one marker at one position.
- **Share group** — the set of panels whose x (or y) axis moves as one, so
  zooming any of them zooms all. Chosen with `sharex`/`sharey`; `sharex`
  defaults to sharing everything, because in a spectrum tool x is the same
  quantity in every panel.
- **Auto-record** (dangerous mode) — the optional `[form] auto_advance`, where
  answering the last **required** field records the judgement and moves to the
  next source with no confirming keystroke. Off by default. It fires only on
  the inspector's own edit, and never on a source they have already answered.
- **Required field** — one that must be answered before a judgement can be
  recorded, and the thing auto-record waits for. Radios are required by
  default; any field can say otherwise. `0` and `false` are answers.
- **Trace** — one curve of the plot, identified by its label, which is also how
  a readout refers to it. Labels are unique across the whole figure, not just
  within a panel.
- **Vertical line** — a marker at a wavelength, optionally draggable. The
  analogue of matplotlib's `axvline`, positioned and moved on its own.
- **Line group** — a set of features given at *rest* wavelength that share one
  redshift and move as a unit: dragging any member re-solves the redshift from
  that member's rest wavelength and places every member accordingly. A group is
  an instrument for testing an identification, not for marking a position — if
  the other lines land on features too, the redshift is right. The same rest
  wavelength may belong to several groups (a transition seen in the object's own
  emission and again in a foreground absorber); those are independent lines that
  happen to coincide at rest.
- **Anchor** — the line of a group that a readout's observed wavelength refers
  to, so a group's numbers do not depend on which member was grabbed.
- **Readout** — one live number shown beside a vertical line: either a trace
  interpolated at the line's position, or a formula in that position, or both.
  A readout's formula is authored in Python but evaluated in the browser.

## Interaction

- **View state** — everything about *how* the data is currently being looked at:
  the visible wavelength range, the y range, where each vertical line sits.
  View state is owned entirely by the browser and is never recorded. The
  defining property is that changing it recomputes nothing: it only changes
  which part of already-loaded arrays is visible and where a marker is drawn.
- **Gap** — a stretch of a trace with no valid value (typically zero inverse
  variance, giving an infinite uncertainty). Gaps break the drawn line rather
  than being interpolated across, and a readout inside one reports nothing.
- **Form binding** — a form field whose value is taken from a vertical line's
  live position, so dragging the line to a spectral feature fills the field in
  and nothing is transcribed by hand.

## The record

- **Inspector** — a person who judges objects. **Manager** — a person who may
  additionally see, compare, revert and export everyone's records. Both work
  through batches; the role only widens what else they may do.
- **Disagreement** — two or more inspectors answering the same source
  differently. The reason for setting the inspection target above one: the
  counts say the work happened, only a comparison says whether it agreed.
- **Cursor** — an inspector's position within the batch they are holding.
  Ephemeral, like the lease: it survives a browser reload, not the session.
- **Event** — one appended, immutable fact: an account created or its password
  changed, a judgement submitted, an object skipped, a record reverted. Position
  is not among them: it is ephemeral, so recording it would preserve a pointer
  to a batch that no longer exists. The events are the
  only source of truth. Nothing is ever updated or deleted; a correction is a new
  event referring to an earlier one.
- **Judgement** — an inspector's recorded answer for one object: the values of
  the annotation form, and nothing else. A **skip** is deliberately not a
  judgement — it says "I am not answering this", which is a different statement
  from any answer — and does not count towards an object's inspections.
- **Revision** — replacing one's own earlier judgement with a later one. Both
  survive in the events; only the later is the current answer.
- **Undo** — withdrawing one's own judgement, recorded as a **revert** naming the
  event it withdraws. Undoing a revision restores what that revision replaced,
  because withdrawing a correction is not the same as withdrawing the judgement.
- **Result** — the current judgement for one object by one inspector, derived by
  replaying events. Disposable, because it can always be rematerialized.
- **Inspections** — how many *distinct* inspectors have recorded a judgement on
  an object, against the **target** the project asks for. A campaign is complete
  when every object has reached its target; with fewer accounts than the target,
  it cannot, and the counts say so rather than stalling silently.
- **Prefetch** — objects rendered ahead of an inspector's cursor to hide
  latency. A pure cache: it holds no state of record, and dropping it changes
  nothing the system knows.

---

## Web and server words

Everything the [deployment guide](../guides/deploying.md) assumes. If you have
only ever written analysis scripts, this is the vocabulary you are missing —
none of it is difficult, it is just unfamiliar.

### Machines and addresses

- **Server** — two meanings, unfortunately. A *program* that answers requests
  (vitool is one), and a *computer* that runs such programs. Context tells you
  which.
- **VPS** — *virtual private server*. A small computer you rent by the month,
  always on, with its own public address. Somebody else's hardware, sliced up;
  you get what looks like a whole Linux machine for a few dollars.
- **IP address** — a computer's numeric address on the internet, like
  `203.0.113.10`.
- **Localhost** / **127.0.0.1** / **loopback** — *this computer*. A request to
  this address never leaves the machine, so nobody else can reach it. vitool
  binds here on a deployed server, which is why the only route in is through the
  web server in front of it.
- **Port** — a numbered door on a computer, so several programs can each answer
  requests without confusion. Like extension numbers behind one phone line.
  Convention: 22 is SSH, 80 is HTTP, 443 is HTTPS. vitool uses 8000.
- **SSH** — how you get a terminal on a remote machine. An **SSH key** is a pair
  of files, a public half you hand out and a private half you never share, that
  replaces a password with something nobody can guess.

### Names and encryption

- **Domain name** — `vi.example.org`. What people type instead of a number.
- **DNS** — the phone book that turns a domain name into an IP address.
- **A record** — one entry in that phone book: *this name* → *this address*.
- **Registrar** — the company you buy a domain from, and where you edit its DNS
  records.
- **HTTP** / **HTTPS** — the language browsers speak, and the same thing
  encrypted. Without HTTPS, anyone between your inspector and the server can read
  the passwords going past.
- **TLS certificate** — the file proving that `vi.example.org` really is you.
  What makes the padlock appear. Issued to *names*, never to bare IP addresses,
  which is why a domain is required.
- **Let's Encrypt** — a nonprofit that issues certificates free and
  automatically. Caddy asks it for one without being told to.
- **Reverse proxy** — a program that takes requests from the internet and hands
  them to another program behind it. **Caddy** is one: it holds the certificate
  and talks to vitool, which never faces the internet directly.
- **X-Forwarded-For** — a header the proxy adds saying who the *real* visitor is.
  Without it every request would look like it came from the proxy itself, and
  rate limiting one visitor would lock out everybody.

### Running things

- **systemd** — the program Linux uses to start services, restart them if they
  crash, and bring them back after a reboot. A **unit** is one service's
  configuration file.
- **journald** / **`journalctl`** — where systemd puts a service's output, and
  the command that reads it back.
- **Firewall** / **ufw** — closes every network port except the ones you allow.
  `ufw` is Ubuntu and Debian's friendly front end to it.
- **Daemon** — a program that runs in the background rather than in your
  terminal. vitool is one once systemd is looking after it.
- **`sudo`** — run one command as the administrator.
- **Virtualenv** — a private directory of Python packages, so one project's
  dependencies cannot disturb another's.

### Storage and backups

- **SQLite** — a database that lives in a single file and needs no server of its
  own. Both `index.sqlite` and `vi.sqlite` are SQLite.
- **WAL** — *write-ahead log*, the mode SQLite is run in here. It lets one writer
  and several readers work at once without blocking each other.
- **Object storage** / **S3-compatible** — a service that stores files
  ("objects") in a **bucket**, using the interface Amazon S3 defined and everyone
  else copied. Backblaze B2, Cloudflare R2 and MinIO all speak it.
- **Access key** / **secret key** — a username and password for a bucket.
- **Litestream** — a program that watches a SQLite database and copies every
  change to object storage within seconds.

### Security

- **argon2** — the algorithm passwords are stored with. Deliberately slow and
  memory-hungry (about 70 ms and 64 MiB per check) so that guessing a stolen
  password file is impractical.
- **Hash** — a one-way transformation. The server stores the hash of a password,
  checks a login by hashing what was typed, and so never holds the password
  itself.
- **Session cookie** — a small token your browser keeps after signing in, sent
  with each request so you are not asked for the password again. vitool's is
  `HttpOnly` (JavaScript cannot read it), `Secure` (never sent over plain HTTP)
  and `SameSite=Lax` (other sites cannot use it).
- **Rate limiting** — refusing repeated attempts from one source, so passwords
  cannot be guessed indefinitely.

### Status codes you may see

| Code | Means |
|---|---|
| **200** | Fine. |
| **401** | Not signed in, or wrong password. |
| **403** | Signed in, but not allowed — an inspector asking for a manager view. |
| **404** | No such thing. |
| **409** | Conflict — usually recording an object you already answered, which needs confirmation. |
| **422** | The request was understood but the values were invalid. |
| **429** | Too many attempts; wait. |
| **502** | The proxy is up but vitool is not answering. |
