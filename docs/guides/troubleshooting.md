# Troubleshooting

Symptom, then the one command that shows the cause. Reading logs is the skill a
first deployment actually demands, so there is a short primer at the end.

---

## On your own machine

| Symptom | Cause and fix |
|---|---|
| `vi: command not found` | The environment is not active: `conda activate vitool`. |
| `... does not exist — run \`vitool index\` first` | No index yet. `vitool index --project P`. |
| `project.toml does not exist` | `--project` is pointing at the wrong directory. It wants the directory, not the file. |
| `glob ... matched no files` | The `glob` in `[data]` is wrong. It is relative to the project directory unless it starts with `/`. |
| `vitool index` reports the wrong number of objects | `table_hdu` is not the HDU whose rows are objects, or `id_column` is wrong. Everything downstream inherits this error — fix it before inspecting anything. |
| `vitool serve` refuses to start, with a traceback | The startup self-check ran your `loader.py`/`plotter.py` on the first object and it raised. The traceback is the real error. |
| `[Errno 98] ... address already in use` | Something else is on that port — common on a shared login node. `ss -ltn` shows what is taken; `--port N` picks another. |
| Tunnelling to a login node, browser says **connection refused** | Either the port is wrong, or you are on a *different login node* from the server. Run `hostname` where the server is and SSH to that name, not the round-robin alias. See [deploying](deploying.md#the-trap-which-login-node). |
| `unknown key 'meta_colums' in [data]` | A typo. Validation is strict on purpose: a silently ignored key costs a day of inspection. |
| `shortcut '1' is reserved by the plot` | A form shortcut collides with a plot key (`r y c g u s b [ ] Enter`). Pick another. |
| A traceback appears **in the browser** instead of a plot | Your plotting code raised for that particular object. The server is fine; click *skip to next object*. The traceback is in the terminal too. |
| The page loads but there is no plot and no error | Almost always a browser cache holding an old `app.js`. Hard-refresh: `Ctrl-Shift-R` (`Cmd-Shift-R` on a Mac). |

## On a deployed server

| Symptom | Look here |
|---|---|
| Browser shows a **certificate warning** | `journalctl -u caddy -n 50`. Usually DNS was not ready when Caddy first tried. Fix the A record, confirm with `dig +short vi.example.org`, then `sudo systemctl restart caddy`. |
| **502 Bad Gateway** | Caddy is up but vitool is not. `systemctl status vitool`, then `journalctl -u vitool -n 50`. |
| **Site does not respond at all** | Firewall or DNS. `sudo ufw status` should list 22, 80 and 443. `dig +short vi.example.org` should return your server's IP. |
| **Service will not start** | Almost always the project: a missing FITS file, or no index. `journalctl -u vitool -n 50` — the startup check names the cause. |
| **Logins fail with no message** | The browser is on plain HTTP, so the session cookie is refused. Check for the padlock, and that Caddy is proxying. |
| **Everyone is locked out after one person mistyped** | `X-Forwarded-For` is not reaching the application, so every visitor looks like `127.0.0.1`. Check the `header_up` line in `/etc/caddy/Caddyfile`. |
| **"too many sign-in attempts"** | Working as intended: five wrong passwords in a minute. Wait a minute. |
| **Everything works but feels slow** | `curl -s -o /dev/null -w '%{time_total}\n' https://vi.example.org/healthz` separates a slow server (this number is large) from a slow plot (it is not). |
| **An inspector lost their place** | Expected after a restart or after their tab was closed for more than `lease_grace_seconds`. Their *answers* are safe; they take a fresh batch. |
| `vitool rebuild` disagrees with the live database | Should never happen. Keep both, do not overwrite anything, and see [the record](../explanation/the-record.md). |

## Reading the logs

```bash
systemctl status vitool        # running? when did it last start? last few lines
journalctl -u vitool -n 50     # last 50 lines
journalctl -u vitool -f        # watch live; Ctrl-C to stop
journalctl -u vitool --since "1 hour ago"
journalctl -u caddy -n 50  # the web server, for certificate and proxy problems
```

`journalctl` is how you read what systemd collected. `-u` picks one service.

What normal startup looks like:

```
INFO vi.app: project 'mycampaign' validated: 200 objects, first object ... renders in 91000 bytes
INFO vi.app: project 'mycampaign': 200 objects, 0/400 inspections done, 0 complete (target 2 per object, 3 user(s))
INFO:     Uvicorn running on http://127.0.0.1:8000
```

If you do not see the `validated:` line, the startup self-check failed and the
reason is immediately above it.

## Checking things by hand

```bash
curl -s http://127.0.0.1:8000/healthz     # on the server: is the program alive?
curl -s https://vi.example.org/healthz    # from anywhere: is the whole chain alive?
```

If the first works and the second does not, the problem is Caddy, DNS or the
firewall — not vitool.

```bash
sudo -u vitool /srv/vitool/.venv/bin/vitool users --project /srv/vitool/projects/mycampaign
wc -l /srv/vitool/projects/mycampaign/var/events.jsonl    # judgements recorded
```

## When you are stuck

The record is append-only, so **you cannot make things worse by looking**.
Nothing in this list involves deleting anything, and `vitool rebuild --into
/tmp/check.sqlite` compares without replacing.

If you need to move a project or start again, `var/events.jsonl` is the only file
that cannot be regenerated. Copy it somewhere first and everything else is
recoverable.

## Related

* [Deploying on a server](deploying.md)
* [Reference: commands](../reference/cli.md)
* [Glossary](../reference/glossary.md)
