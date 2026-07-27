# Backups and recovery

**Goal:** losing the server costs you a minute of work, not a campaign.

**Time:** twenty minutes to set up, ten to rehearse a restore. Do both.

---

## What actually needs backing up

Two files matter, and they are different kinds of thing. Getting this distinction
right is the whole guide.

| File | What it is | If you lose it |
|---|---|---|
| `var/events.jsonl` | **The record.** One line per event — every judgement anyone has ever made, appended and never edited. | Gone. Nothing can regenerate it. |
| `var/vi.sqlite` | A fast **view** of that record, so the page does not re-read a text file for every request. | `vitool rebuild` reconstructs it from the log in a minute. |

Everything else on the server is replaceable: the code comes from git, the index
comes from `vitool index`, the spectra you still have on the machine you copied them
from.

> **Why a text file is the source of truth**, rather than the database: a
> database can be corrupted by a bug in this code, whereas an append-only file
> that is only ever opened for appending is very hard to damage. See
> [The record](../explanation/the-record.md).

## Why this takes two mechanisms

**Litestream** is the standard tool for continuously copying a SQLite database
somewhere safe — it watches the file and streams every change offsite within
seconds.

But Litestream can only replicate **SQLite databases**. It cannot replicate
`events.jsonl`, because there is nothing for it to hook into.

So configuring Litestream and stopping there gets the situation exactly backwards:
you would be continuously protecting, to the second, **the file you could have
regenerated**, and never touching the one you could not.

Therefore:

* **Litestream** replicates `vi.sqlite` continuously. Worth having anyway —
  restoring is faster than rebuilding.
* **A one-minute timer** copies `events.jsonl`.

Set up both. See [ADR 0005](../adr/0005-backups-follow-the-log.md).

A plain file copy is a legitimate backup for the log precisely because it is
append-only: **any complete prefix of it is a valid log.** A copy that catches
the file mid-append is still a correct record of everything up to that moment.
The backup takes the same lock the writer uses, so it never captures half a line.

## Where the backups go

You need **S3-compatible object storage** — a service that stores files
("objects") in a "bucket", using the interface Amazon S3 defined and everyone
else copied. Any of these work:

* **Backblaze B2** — cheapest, simple
* **Cloudflare R2** — no charge for retrieving data
* **Amazon S3** — the original
* **MinIO** — if your institution runs its own

At this size (a log measured in megabytes) the cost is **pennies a month**.

Create a bucket. You will be given an **access key ID** and a **secret access
key** — a username and password for the bucket, effectively. Also note the
**endpoint**, the URL of your provider's service.

**Make the bucket private.** This is the one setting that matters: a public
bucket means every judgement anyone has ever made is readable by anyone who finds
the URL.

## Setting it up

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

sudo chmod 600 /etc/vitool/*.env      # readable only by root
sudo nano /etc/litestream.yml          # fill in bucket, endpoint and region
```

`chmod 600` matters: these files are the keys to your backups.

Then start both:

```bash
sudo systemctl enable --now litestream vitool-backup.timer
sudo systemctl start vitool-backup.service      # run one copy now rather than waiting
```

Check both are working — do not assume:

```bash
journalctl -u vitool-backup.service -n 20
```

```
Started Back up the vitool event log to object storage.
... upload: ../events.jsonl to s3://your-bucket/mycampaign/events.jsonl
```

```bash
litestream snapshots /srv/vitool/projects/mycampaign/var/vi.sqlite
```

```
replica  generation        index  size    created
s3       0e3d5f8a1b2c4d6e  0      12345   2026-07-27T10:14:22Z
```

```bash
systemctl list-timers vitool-backup.timer      # shows the next run
```

### One more copy, by hand

Copy the **project directory** and your **subset FITS file** somewhere once —
your laptop, the HPC system, anywhere. They never change, so they need no
continuous replication, and with them `index.sqlite` is a minute's work to
regenerate.

## Restoring

**The order matters, and getting it wrong destroys work.** Read this before you
need it.

```bash
# 1. the record, first
aws s3 cp s3://your-bucket/mycampaign/events.jsonl \
    /srv/vitool/projects/mycampaign/var/events.jsonl --endpoint-url "$S3_ENDPOINT"

# 2. the database
litestream restore -o /srv/vitool/projects/mycampaign/var/vi.sqlite \
    s3://your-bucket/mycampaign/vi.sqlite

# 3. reconcile — BEFORE starting the server
sudo -u vitool /srv/vitool/.venv/bin/vitool rebuild-log --project /srv/vitool/projects/mycampaign
```

### Why step 3 exists

Litestream replicates the database every few seconds; the log is copied once a
minute. So after a restore **the database can hold judgements the log does not.**

vitool treats the log as authoritative and rebuilds its tables from it at
startup. That is correct by design — the log *is* the record — but in this
situation it would throw those newer judgements away, silently.

`vitool rebuild-log` writes the log back out from the database first, so the log is
the longer of the two and startup has nothing to discard. It keeps the file it
replaces as `events.jsonl.superseded`.

**If instead the log is longer** — the ordinary case after a crash, where an
event reached the log but not the database — do nothing. Starting the server
replays it, which is exactly what it is for.

## Rehearse it once

A backup you have never restored is a hypothesis.

Do this on a quiet afternoon, into a scratch directory, never over the live
campaign:

```bash
mkdir -p /tmp/drill && cd /tmp/drill

aws s3 cp s3://your-bucket/mycampaign/events.jsonl . --endpoint-url "$S3_ENDPOINT"
litestream restore -o vi.sqlite s3://your-bucket/mycampaign/vi.sqlite

# does the restored log rebuild to the same thing?
vitool rebuild --project /srv/vitool/projects/mycampaign --into /tmp/drill/check.sqlite
```

Then compare the judgement count against what the admin view reports. If they
match, your backups work. If they do not, you have found that out on a Tuesday
rather than during an emergency.

Also rehearse the awkward case: truncate the copied log by a couple of lines to
simulate the database being ahead, run `vitool rebuild-log --db ... --out ...`, and
confirm the log comes back whole. That is the step nobody thinks to practise and
the one that saves work in a real recovery.

## How much could you lose?

**At most one minute** — the log timer's interval. That is the number to quote to
your inspectors.

## Related

* [ADR 0005: backups follow the log](../adr/0005-backups-follow-the-log.md)
* [Explanation: the record](../explanation/the-record.md)
* [Reference: `vitool rebuild` and `vitool rebuild-log`](../reference/cli.md)
