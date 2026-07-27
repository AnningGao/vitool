# Deploying on a server

**Goal:** your inspectors type `https://vi.example.org` into a browser and start
work. No SSH, no port forwarding, nothing to install on their machines.

**This guide assumes you have never deployed a web service.** Every piece is
explained before it is used, and every step says what a working result looks
like, so you can tell a step that succeeded from one that quietly did not.

**Time:** about an hour, plus waiting for a domain name if you do not have one.

---

## First: do you actually need this?

If everyone who will inspect has an account on the same HPC system as the data,
you may not. Run the server on a login node bound to `127.0.0.1` and have each
person forward the port. No domain, no certificate, no rented server, and the
data never leaves the cluster.

```bash
# on the login node
vitool serve --project ~/campaigns/mycampaign --port 8000

# on each inspector's own machine
ssh -L 8000:127.0.0.1:8000 you@login01.hpc.example.edu
```

Then they open <http://127.0.0.1:8000>. VS Code sets up this forwarding
automatically when you run a server inside a remote session.

### Choosing a port on a shared machine

A login node is shared, so **port 8000 may already be taken** — by a colleague,
or by you in another window. Only one program can listen on a port at a time, and
vitool says so plainly rather than starting broken:

```
ERROR:    [Errno 98] error while attempting to bind on address
          ('127.0.0.1', 8000): address already in use
```

Pick another with `--port`. Anything from 1024 to 65535 that nobody else is
using; a memorable number in the 8000–9000 range is conventional.

To see what is already taken on that node:

```bash
ss -ltn                  # every port being listened on
ss -ltn | grep :8000     # just the one you had in mind
```

**The two ends of the tunnel are independent**, which is the part that trips
people up. In `ssh -L A:127.0.0.1:B`:

* **`B`** is the port vitool is listening on. Everyone must use the same one,
  because it names the one running server.
* **`A`** is the port on the inspector's own laptop, and is **theirs to choose**.
  If they already have something on 8000 locally, they pick anything else — the
  server neither knows nor cares.

```bash
# vitool is on 8642 on the login node; this inspector prefers 9000 locally
ssh -L 9000:127.0.0.1:8642 ana@login01.hpc.example.edu
# ...then opens http://127.0.0.1:9000
```

So one inspector can browse on `http://127.0.0.1:9000` and another on
`http://127.0.0.1:8080`, both talking to the same server.

### The trap: which login node

Clusters usually have several login nodes behind one name. `ssh you@cluster`
may land you on `login01` today and `login02` tomorrow — and your tunnel will
find nothing, because the server is on the other machine. The symptom is a
browser that says the connection was refused, with no error anywhere on the
cluster.

Note the actual node you started the server on:

```bash
hostname
```

```
login01.hpc.example.edu
```

and have everyone SSH to **that name specifically**, not the round-robin alias.

### Keep it on `127.0.0.1`

It is tempting to bind the login node's public interface (`--host 0.0.0.0`) so
nobody needs a tunnel. Do not, for a shared campaign:

* the connection would be plain HTTP, so **every password crosses the cluster
  network in the clear**;
* anyone with an account on the cluster could reach the page.

The tunnel is doing real work — SSH is the encryption you would otherwise need a
certificate for. If you want to drop the tunnel, that is what the rest of this
guide is for.

One more thing to check: some sites kill long-running processes on login nodes,
or limit how much CPU one may use. vitool is idle between requests, but it is
worth knowing your site's policy before leaving it running for a week.

### When to deploy properly instead

Inspectors at other institutions, or with no account on your system; or you are
tired of explaining SSH tunnels to collaborators; or you want the campaign
reachable from a phone at a conference.

---

## The parts, and what each one is

You are going to assemble five things. None of them are hard, but the names are
unfamiliar if you have not done this.

| Part | What it is |
|---|---|
| **A VPS** | *Virtual Private Server* — a small computer you rent by the month, always on, with its own public address. Your laptop cannot do this job: it sleeps, changes networks, and is not reachable from outside. |
| **A domain name** | `vi.example.org` instead of `203.0.113.10`. Required for encryption: certificates are issued to *names*, not to numbers. |
| **Caddy** | A **web server** — the program that answers the internet. It obtains and renews the HTTPS certificate by itself and passes each request to vitool. Nothing to renew, no cron job to forget. |
| **systemd** | Linux's **service manager**. It starts vitool when the machine boots, restarts it if it crashes, and collects its logs. |
| **A firewall** | Closes every network door except the ones you need. vitool itself listens only on the machine's internal address, so the *only* way in is through Caddy. |

Plus backups, which have [their own guide](backups.md).

**Cost:** about **$5–6/month** for the VPS, plus pennies for backup storage.
Hetzner's CX22 or DigitalOcean's smallest droplet are both ample — 2 GB of RAM is
far more than this needs. Any **Debian 12** or **Ubuntu 22.04+** image works.

### A few words you will meet

* **IP address** — a computer's numeric address on the internet, like
  `203.0.113.10`. Your VPS gets one when you create it.
* **DNS** — the phone book that turns `vi.example.org` into that number. An **A
  record** is one entry in it: this name → this address.
* **Registrar** — the company you buy a domain name from (Namecheap, Cloudflare,
  Porkbun, …), and where you edit its DNS records.
* **HTTP / HTTPS** — the language browsers speak. HTTPS is the same thing
  encrypted. Without it, anyone between your inspector and the server can read
  the passwords going past.
* **TLS certificate** — the file that proves `vi.example.org` really is you, and
  makes the padlock appear. **Let's Encrypt** issues them free; Caddy asks for
  and renews them without being told.
* **Reverse proxy** — a program that takes requests from the internet and hands
  them to another program behind it. That is Caddy's job here: it holds the
  certificate and talks to vitool, which never faces the internet directly.
* **SSH** — how you get a terminal on the rented machine.

---

## Step 1 — Prepare the data (do this first)

This is the step people discover too late, so it comes first.

**Your spectra almost certainly do not fit on a VPS.** A VPS has 25–80 GB of
disk, while a survey's coadded spectra can run to hundreds of GB.

But a campaign is not a survey. Inspecting a few hundred objects out of a file
holding millions is normal, and a few hundred spectra of a few thousand pixels
each is a few tens of megabytes — small enough to copy in a minute.

So on the machine where the big file lives (an HPC system, typically), write a
new FITS containing only your campaign's objects. It must keep:

* the **id column** named in `[data] id_column`, with the same values;
* the **HDU layout your `loader.py` expects** — for the layout used in
  [the tutorial](../tutorial/2-your-own-data.md#step-2--describe-your-data), a
  catalogue table, a shared wavelength grid, and row-aligned flux and inverse
  variance images.

Nothing else has to match. Row numbers may change, because `vitool index` records
wherever each object actually ended up.

Then copy it over — `scp` copies a file over SSH:

```bash
scp campaign-spectra.fits you@your-server:/tmp/
```

You will point `project.toml`'s `glob` at the new file on the server. The check
that it worked comes at step 4: `vitool index` must report the number of objects you
expect.

## Step 2 — Rent the server

Create the smallest Debian 12 or Ubuntu instance your provider offers. During
setup you will be asked for an **SSH key** — if you have never made one:

```bash
ssh-keygen -t ed25519          # on your own machine; press Enter at each prompt
cat ~/.ssh/id_ed25519.pub      # paste this into the provider's form
```

An SSH key is a pair of files: a public half you hand out and a private half you
never share. It replaces a password with something nobody can guess.

You will be given an IP address. Check you can get in:

```bash
ssh root@203.0.113.10
```

## Step 3 — Point the domain at it

At your registrar, create one **A record**:

| Type | Name | Value |
|---|---|---|
| A | `vi` | `203.0.113.10` |

That makes `vi.example.org` resolve to your server. Then confirm it, from
anywhere:

```bash
dig +short vi.example.org
```

```
203.0.113.10
```

**Wait until you see the right address before continuing.** Certificate issuance
works by Let's Encrypt connecting *back* to this name; starting before DNS has
propagated fails in a way that is hard to read. It usually takes a minute or two,
occasionally an hour.

## Step 4 — Run the installer

```bash
ssh you@your-server
git clone https://github.com/your-org/vitool.git
cd vitool
sudo ./deploy/install.sh --domain vi.example.org --project mycampaign
```

`sudo` runs a command as the administrator, which is needed to install system
packages and services.

The script announces each step. In order, it:

1. **Installs system packages** — Python, a compiler in case `fitsio` has no
   prebuilt wheel for this architecture, and the firewall tool.
2. **Installs Caddy and Litestream.**
3. **Creates a `vitool` system account** with no login shell and no home directory.
   If the application is ever compromised, what an attacker gets is an account
   that can read your spectra and write one directory. Nothing else.
4. **Copies the code to `/srv/vitool`** and builds a virtualenv there.
5. **Installs the systemd service files** so vitool starts at boot.
6. **Writes `/etc/caddy/Caddyfile`** with your domain, and validates it.
7. **Opens the firewall** — SSH first, *then* the firewall. That order is not
   cosmetic: enabling a firewall before allowing SSH drops the connection you are
   typing into and locks you out of the machine you just rented.
8. **Starts the service**, if there is an index to serve.

**It is safe to run again.** If it stops half way — a typo, a network blip — fix
the cause and re-run it. It skips what is already done and never touches your
`var/` directory, where the campaign lives.

Now put the data in place and build the index:

```bash
sudo mv /tmp/campaign-spectra.fits /srv/vitool/projects/mycampaign/
sudo -u vitool nano /srv/vitool/projects/mycampaign/project.toml   # set glob to the new file
sudo -u vitool /srv/vitool/.venv/bin/vitool index --project /srv/vitool/projects/mycampaign
```

```
indexing project 'mycampaign' from 1 file(s)
wrote 200 objects to .../var/index.sqlite      <- the number you expect
```

`sudo -u vitool` runs the command as the `vitool` account, so the files it writes are
owned by the account that will read them.

```bash
sudo systemctl enable --now vitool
```

`enable` means "start at boot"; `--now` means "and also right now".

## Step 5 — Create the accounts

```bash
cd /srv/vitool
sudo -u vitool .venv/bin/vitool adduser you --project projects/mycampaign --role manager
sudo -u vitool .venv/bin/vitool adduser ana --project projects/mycampaign --role inspector
sudo -u vitool .venv/bin/vitool adduser ben --project projects/mycampaign --role inspector
```

You will be asked for each password twice. **Use four random words**; this is the
single most valuable security measure available to you, and it costs nothing.
See [security](security.md).

New inspectors can be added later while the server is running — no restart, and
nothing is reallocated.

## Step 6 — Check it works

```bash
curl -s https://vi.example.org/healthz
```

```
{"status":"ok"}
```

`curl` fetches a URL from the command line. `/healthz` is a deliberately
contentless page that only proves the program is alive.

Now open `https://vi.example.org` in a browser. You should see **a padlock and no
warning**, then the login form. Sign in, choose a batch size, and you are looking
at a spectrum.

**That is the deployment.** Everything below is about keeping it.

## Step 7 — Turn on backups

Do not skip this. [Backups and recovery](backups.md) is a short guide and the
campaign is worth more than the twenty minutes it takes.

## Day to day

```bash
systemctl status vitool          # is it running?
journalctl -u vitool -f          # what is it doing right now (Ctrl-C to stop watching)
journalctl -u vitool -n 50       # the last 50 lines, after something went wrong
systemctl restart vitool         # see the warning below
```

`journalctl` reads the logs systemd collected. `-u vi` means "only this service".

### Upgrading

```bash
cd /srv/vitool && sudo -u vitool git pull
sudo -u vitool .venv/bin/pip install .
sudo systemctl restart vitool
```

### Tell your inspectors before restarting

A restart ends every session, and ending a session returns its unfinished batch
to the pool. Recorded answers are untouched; people lose their *place* and take a
fresh batch. Restart when nobody is working, or accept a small interruption.

### Adding an inspector mid-campaign

```bash
sudo -u vitool .venv/bin/vitool adduser cara --project projects/mycampaign --role inspector
```

No restart. Nobody working at the time notices anything.

---

## If something goes wrong

See [troubleshooting](troubleshooting.md) — symptom, then the one command that
shows the cause.

## Related

* [Backups and recovery](backups.md)
* [Security](security.md)
* [Reference: commands](../reference/cli.md)
* [Glossary](../reference/glossary.md) — every term above, in one place
