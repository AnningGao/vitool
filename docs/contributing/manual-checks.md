# Phase 1 acceptance

The automated suite covers the server, the serialization, both expression
parsers, and the readout interpolation:

```bash
conda activate vitool
pytest -q          # 455 tests, JavaScript suites included via node
ruff check . && mypy
```

The headline requirement — *dragging the line updates every readout continuously
with no network request* — is about what a browser does, so it is checked by
hand. It takes two minutes.

**A note on the real-data checks.** Several checks below need a project built
on actual survey spectra, referred to here as `projects/real/`, because a
synthetic spectrum cannot show you whether genuine sky-subtraction residuals are
handled or whether several thousand pixels still drag smoothly. Such a project is
local to whoever set it up and is not in the repository — campaigns are not the
tool's to carry (see `.gitignore`). Without one, run those checks against
`projects/example/` and treat the performance numbers as unmeasured.

## Setup

```bash
vitool demo-data --out projects/example/var/demo.fits --n 50
vitool index --project projects/example
vitool serve --project projects/example --port 8000
```

On a remote machine keep `--host 127.0.0.1` and forward the port (VS Code does
this automatically; otherwise `ssh -L 8000:127.0.0.1:8000 you@host`). Open
<http://127.0.0.1:8000>.

## Checks

1. **The plot appears.** Two traces: a black flux spectrum with emission lines,
   and a faint red uncertainty trace. The red trace has visible breaks where the
   inverse variance is zero — those gaps are the point, not a rendering fault.

2. **Dragging makes no requests.** Open DevTools → Network, filter to XHR/Fetch,
   clear it. Drag the red Ly-α line from one end of the spectrum to the other.
   - [ ] The request count stays at **zero**.
   - [ ] `lambda_obs`, `z` and `flux` all update continuously during the drag,
         not only when the mouse is released.
   - [ ] `z` agrees with `lambda_obs / 1215.67 - 1` at any position.
   - [ ] Dragging the line into a gap in the red trace shows `nan` for a
         readout bound to that trace, rather than a stale or interpolated value.

3. **Zoom.** Drag anywhere away from the line.
   - [ ] The x axis zooms to the selected wavelength range; the y axis refits so
         faint structure becomes visible.
   - [ ] Still zero requests.
   - [ ] `r` or double-click restores the original view.
   - [ ] `y` locks the y range: zoom again and the vertical scale holds. `y`
         again releases it.
   - [ ] The line stays at the same *wavelength* across zooms (it moves on
         screen, not in data coordinates), and hides when scrolled out of view.

4. **Spike clipping.** Best checked on a set of objects chosen for bad
   sky-subtraction residuals, where the clip shrinks the y range by a large
   factor.
   - [ ] The spectrum fills the plot rather than sitting flat along the bottom.
   - [ ] The header reads "N of M samples off-scale" whenever the clip bites.
   - [ ] `c` turns it off: the axis jumps to the raw range and the spectrum
         collapses to a flat line. `c` again restores it. Zero requests either way.
   - [ ] With the clip on, the emission lines are still fully visible — the
         clip must never cut a feature that survives a 5-pixel median filter.
   - [ ] Zoom into a region containing no spike: the off-scale count drops to
         zero, because only the visible window counts.

5. **Line groups** (`projects/real/`, two groups: solid **QSO**, dashed **Absorber**).
   - [ ] Dragging any QSO line moves all six at once; they never change their
         wavelength ratios, and the grabbed line stays exactly under the pointer.
   - [ ] The group's `z` readout and its chip both update continuously. Zero requests.
   - [ ] Grab C IV and drag it to where Ly-α was: the group lands somewhere
         different than if you had dragged Ly-α there. That difference is the
         whole point — it is the catastrophic-failure test.
   - [ ] The Absorber group is drawn dashed and moves independently, even though
         it shares C IV and Mg II with the QSO group.
   - [ ] The chips show and hide groups; clicking one makes `←`/`→` nudge it;
         `g` cycles between them.
   - [ ] Hiding a group hides its readout box too.

6. **Precision.** With a marker selected, `←` and `→` nudge it one pixel,
   `shift` with them ten. The readouts follow.

7. **Navigation.** `[` and `]`, or the header buttons, step through the index.
   - [ ] Each object costs exactly **two** requests: one JSON, one
         `application/octet-stream`.
   - [ ] The position counter and the object id in the URL both track.
   - [ ] Reloading the page on a `?id=` URL returns to the same object.

8. **A broken plotter is survivable.** Introduce a deliberate error in the
   *second* object only — for example add to `projects/example/plotter.py`:

   ```python
   if str(data["targetid"]).endswith("1"):
       raise RuntimeError("deliberate")
   ```

   Restart the server, then step to that object.
   - [ ] The traceback is rendered in the page in place of the plot, with a
         "skip to next object" button.
   - [ ] The server is still running; the next object renders normally.
   - [ ] The full traceback is also in the server log.

   Now break the *first* object instead and restart.
   - [ ] `vitool serve` refuses to start and prints the traceback. A broken project
         should fail at startup, not on somebody's hundredth spectrum.

9. **Real data** (needs a local `projects/real/` pointing at actual survey
   spectra — see the note at the top).

   ```bash
   vitool index --project projects/real
   vitool serve --project projects/real --port 8000
   ```

   - [ ] Spectra of several thousand pixels, with two line groups: a solid
         **QSO** group of six emission lines and a dashed **Absorber** group of
         three.
   - [ ] Dragging is still visibly instantaneous at that array size.
   - [ ] Per object: of order a hundred kilobytes and a few milliseconds
         server-side.

## Phase 2 — the record

10. **Recording.** Answer the form and press `Enter`.
    - [ ] The page advances and the header's inspection count for the *new*
          object is shown (the one you just recorded is now behind you).
    - [ ] `[` back: the form is filled with what you recorded, and a green
          banner says when.
    - [ ] The `z_vi` field followed the QSO group while you dragged it, and
          typing over it stops it following.
    - [ ] Leaving a radio unanswered and pressing `Enter` does not record.

11. **Revising.** On an object you have already recorded, press `Enter` again.
    - [ ] A confirmation appears showing the previous answer; cancelling records
          nothing.
    - [ ] Confirming replaces the answer. `grep submit var/events.jsonl` shows
          **both**, oldest first.

12. **Undo.** Press `u` on a recorded object.
    - [ ] The record clears, the count drops, and the cursor does **not** move.
    - [ ] The log gained a `revert` line; the original `submit` is still there.
    - [ ] Undoing a revised record restores the earlier answer rather than
          clearing it. A second undo then clears it.

13. **Resume (§12 acceptance).** With a few objects recorded, `kill -9` the
    server, then start it again.
    - [ ] You land on exactly the object you were on, not the first unanswered one.
    - [ ] Every prior answer is intact.
    - [ ] Now delete `var/vi.sqlite*` entirely and restart: same result, because
          the database is rebuilt from the log.

14. **Rebuild (§12 acceptance).**

    ```bash
    vitool rebuild --project projects/real --into /tmp/check.sqlite
    ```

    - [ ] Every table in `/tmp/check.sqlite` matches the live `vi.sqlite`
          (`users`, `events`, `results`, `cursor`, `inspections`).

## Phase 3 — two inspectors, side by side

Set up two accounts and a manager, then open two browsers (or one plus a private
window, so the sessions are separate):

```bash
vitool adduser ana --project projects/real --role inspector
vitool adduser ben --project projects/real --role inspector
vitool adduser mgr --project projects/real --role manager
vitool serve --project projects/real --port 8000
```

15. **Signing in hands out work.**
    - [ ] Visiting `/` while signed out redirects to the login form.
    - [ ] The form pre-fills the batch size from `[batch] size`.
    - [ ] Signing in as ana with 5 lands on a spectrum; the header shows
          `batch 0/5` and who you are.
    - [ ] Asking for more than the pool holds says so plainly rather than
          looking like the campaign is finished.

16. **The two inspectors do not collide.** Sign in as ben in the other browser.
    - [ ] His batch shares no source with ana's — compare the object ids.
    - [ ] Both can record at the same time; neither sees the other's answers.
    - [ ] The inspection count on the header reflects *everyone's* work, not
          just yours.

17. **Signing out returns the work.** With ana part-way through, sign her out.
    - [ ] Ben takes another batch and can now be given the sources she left.
    - [ ] Ana's recorded answers are still there when she signs back in.
    - [ ] `Ctrl-C` the server and restart: nobody is holding anything, and the
          pool is whole again. This is deliberate — see ADR 0004.

18. **Skips come back last, and say so.** Skip a source as ana, then work
    through everything else available to her and take another batch.
    - [ ] The skipped source is offered again, only after the rest.
    - [ ] An amber banner says when she skipped it and why.

19. **The manager's view** — sign in as mgr and open `/admin`.
    - [ ] Results lists both inspectors' records; the filters work.
    - [ ] Reverting a row removes the answer; `grep revert var/events.jsonl`
          shows the manager's name and the inspector's event id, and the
          original `submit` is still there.
    - [ ] With `inspections = 2` and the same source judged twice differently,
          Disagreement shows the field and, for numbers, how far apart.
    - [ ] Inspectors shows who is signed in and who is holding work.
    - [ ] `export CSV` downloads the answers with the catalog columns attached.
    - [ ] Signed in as an inspector, `/admin` says the view is for managers
          rather than showing an empty page.

20. **`vitool adduser` against a live server.** Without stopping it:

    ```bash
    vitool adduser cara --project projects/real --role inspector
    ```

    - [ ] Cara can sign in immediately, no restart.
    - [ ] `vitool rebuild --project projects/real --into /tmp/check.sqlite` still
          matches the live database, accounts and password hashes included.

21. **Batch view.** Press `b` or click *batch view*, part-way through a batch.
    - [ ] Every source you hold is listed, in batch order, with a badge:
          inspected / skipped / not inspected.
    - [ ] The row you are on is marked; clicking any row jumps to it.
    - [ ] The summary counts match the badges beneath them.
    - [ ] Record or skip something with the pane open — it updates immediately.
    - [ ] On a source you have already recorded, the **skip button is gone**
          (the `s` key does nothing either); undo is the way to withdraw.

22. **Closing a tab returns the work.** This is the one step that needs a short
    `lease_grace_seconds` to be watchable — put `lease_grace_seconds = 30` in
    `[batch]` and restart, then set it back afterwards.

    - [ ] With ana part-way through a batch, **close her tab** — no sign-out.
    - [ ] Within 30s, ben takes a batch and is offered the sources she was
          holding. The ones she had already recorded stay hers and stay done.
    - [ ] Reopening `http://127.0.0.1:8000` as ana says her sources went back to
          the pool and offers a fresh batch, rather than letting her annotate
          work that is now ben's.
    - [ ] **A reload is not a departure**: with ana holding a batch, press F5
          repeatedly and leave the page a minute. She keeps every source. (This
          is why the tab-close events are not used — they fire on reload too.)
    - [ ] Watch the network panel: one `POST /api/ping` every 20s, and nothing
          else while you pan and zoom.

## Phase 4 — the deployed server

Everything here needs a real VPS, a real domain and a real bucket, which is why
none of it is covered by the test suite. The suite checks that the deployment
files are internally consistent; only this pass checks that they work.

Run `sudo ./deploy/install.sh --domain <yours> --project <yours>` first.

23. **It is reachable, and it is really encrypted.**
    - [ ] `https://vi.example.org` loads the login form with a padlock and no
          warning.
    - [ ] `http://vi.example.org` redirects to HTTPS rather than serving.
    - [ ] `curl https://vi.example.org/healthz` returns `{"status":"ok"}`.
    - [ ] From your laptop, `curl http://<server-ip>:8000/` **fails**. The
          application must be unreachable except through Caddy.
    - [ ] `sudo ufw status` lists only SSH, 80 and 443.

24. **The certificate renews itself.** Nothing to do now, but confirm the
    machinery exists:
    - [ ] `journalctl -u caddy | grep -i certificate` shows it was obtained.
    - [ ] `sudo caddy validate --config /etc/caddy/Caddyfile` passes.

25. **It survives the machine.**
    - [ ] `sudo reboot`; when it comes back, the site is up with no
          intervention. This is the whole reason systemd is involved.
    - [ ] `systemctl status vitool` shows `enabled`, not just `active`.

26. **Two inspectors, over the public address.** The Phase 3 acceptance again,
    but through the real thing: two people, two machines, two networks.
    - [ ] Their batches are disjoint, and neither sees the other's answers.
    - [ ] Close one inspector's tab; within `lease_grace_seconds` the other can
          be given those sources.
    - [ ] `sudo systemctl restart vitool` — both are signed out and their unfinished
          batches return to the pool, as designed (ADR 0004). Their **recorded
          answers are still there** when they sign back in. Check that
          explicitly; it is the promise that matters.

27. **Backups are actually running.**
    - [ ] `systemctl list-timers vitool-backup.timer` shows a next run.
    - [ ] `journalctl -u vitool-backup.service -n 20` ends without errors.
    - [ ] `litestream snapshots .../var/vi.sqlite` lists at least one.
    - [ ] Record a judgement, wait a minute, and confirm the object storage copy
          of `events.jsonl` grew.

28. **Rehearse a restore.** The only way to know a backup works is to have used
    one. Do this into a scratch directory, never over the live campaign.
    - [ ] Fetch `events.jsonl` and `litestream restore` the database into
          `/tmp/drill/`.
    - [ ] `vitool rebuild --project ... --into /tmp/drill/check.sqlite` and confirm
          the judgement counts match what the admin view reports.
    - [ ] Truncate the copied log by a couple of lines to simulate the database
          being ahead, run `vitool rebuild-log --db ... --out ...`, and confirm the
          log comes back whole. This is the step that saves work in a real
          recovery, and the one nobody thinks to practise.

29. **Guessing is refused.** From the login page, with a real account name:
    - [ ] Five wrong passwords in a row; the sixth says *too many sign-in
          attempts* rather than *incorrect username or password*.
    - [ ] The **correct** password, immediately after, is still refused — the
          block is on where the attempt came from, not on whether it guessed
          right.
    - [ ] Wait a minute; the correct password now works.
    - [ ] From a second machine on a different network, sign in normally
          **while the first is blocked**. One person guessing must never lock
          out everybody — if it does, `X-Forwarded-For` is not reaching the
          application and every visitor looks like `127.0.0.1`.

30. **The object-id box.** Mid-batch, with the batch view open to read ids from:
    - [ ] Typing an id you hold jumps to that source — check the spectrum
          changes to the right one, not merely that it moves.
    - [ ] Typing an id you do **not** hold (take one from a colleague's batch)
          says *not in your batch* and leaves you where you were.
    - [ ] Typing nonsense does the same rather than failing silently.

31. **Adding an inspector mid-campaign.** With people working:
    - [ ] `vitool adduser cara ...` succeeds without a restart.
    - [ ] Cara signs in and is given a batch disjoint from everyone else's.
    - [ ] Nobody working at the time noticed anything.

## Multipanel figures

A grid is drawn as several uPlot instances, so the parts worth checking by hand
are the ones no unit test can see: that the cells line up, that a shared zoom
really is shared, and that a marker spread across cells still behaves as one
marker. Point a scratch project at the demo data with the two plotters from
[the tutorial](../tutorial/2-your-own-data.md#step-6--more-than-one-panel-if-one-axis-is-not-enough).

32. **A stack, sharing x.** Flux above, residual below, `height=0.4`.
    - [ ] The lower panel is visibly shorter, in about that ratio.
    - [ ] The two plot areas share a **left edge** and a **right edge**, so a
          feature and its residual are on the same vertical line. Check with a
          straight edge on the screen if it looks close.
    - [ ] Only the bottom panel draws wavelength ticks and the x label.
    - [ ] Drag-zoom in the **upper** panel: both zoom together, still aligned.
          Then drag-zoom in the lower one: same.
    - [ ] The alignment survives a y range whose tick labels change width
          (zoom until the numbers go from `1` to `0.0001`).
    - [ ] Still **zero** requests throughout.
    - [ ] `r` resets both. `y` locks both. `c` toggles clipping on both, and the
          off-scale count in the header is the total over the figure.
    - [ ] A `VLine` that named no panels is drawn in both, with the label on the
          upper one only. Dragging it in either panel moves both copies, and the
          readouts update once, not twice.
    - [ ] Resize the browser window: the panels keep their ratio and stay aligned.

33. **A gallery, not sharing x.** Three cells, `ncols=3`, `sharex="none"`, one
    transition each.
    - [ ] Each cell shows its own wavelength window and its own caption.
    - [ ] Drag-zoom one cell: **the others do not move.** This is the check that
          `sharex="none"` is real rather than merely accepted.
    - [ ] **The cross-cell group.** Drag Ly-α onto a feature in the first cell:
          C IV and Mg II move in *their* cells, to `rest * (1 + z)`, and the
          group's `z` readout updates continuously.
    - [ ] Grab C IV instead and drag it to the same screen position: the group
          lands somewhere different, because the redshift is solved from the
          rest wavelength of the line you grabbed.
    - [ ] A form field bound to `group:qso` fills with the same `z` the readout
          shows — whichever cell you dragged in.
    - [ ] `g` cycles selection; `←`/`→` nudge the group by pixels of the cell
          its anchor line is drawn in.
    - [ ] A line dragged outside its own cell's window disappears from that cell
          without affecting the others.

34. **A grid degrades sensibly.**
    - [ ] Make the browser window short: panels shrink to a floor rather than to
          nothing, and the form is still reachable by scrolling.
    - [ ] Break `plot()` for one object as in check 8: the traceback replaces the
          whole figure, not just one cell, and the next object renders normally.
    - [ ] Step between a multipanel object and a single-panel one (raise the
          panel count only for some ids): each renders correctly, with no
          leftover cells from the object before.

## Sorting the manager's tables

The ordering itself is unit-tested; what needs eyes is that the clicks reach it
and that the rows carry their own actions with them. Sign in as a manager with
at least two inspectors' records in hand.

35. **The Results table.**
    - [ ] Every heading but the last is clickable and shows a pointer; the blank
          action column is not, because a button has no order.
    - [ ] Click **Recorded**: the arrow appears, the header turns blue, and the
          oldest record is first. Click again: exactly the reverse.
    - [ ] **The decisive one** — with records spanning a month boundary
          (December and January, say), confirm the order is chronological and
          not alphabetical by the displayed date. Sorting the rendered string
          puts `1/2/2026` before `12/30/2025`; sorting the real timestamp does
          not. This is the whole reason a column can name its own sort key.
    - [ ] Click **Inspector**: each inspector's records group together, and
          *within* a group the sources are still in campaign order. An unstable
          sort scrambles that, and it is easy not to notice.
    - [ ] Press **revert** on a row after sorting: the confirmation names *that*
          row's source and inspector. A per-row action pointing at the wrong row
          is the usual way a sortable table goes wrong.
    - [ ] After the revert the table reloads, one record lighter, and **the sort
          you chose is still applied** — it does not snap back to the default
          under your cursor.
    - [ ] Change the inspector filter: the sort survives that too.
    - [ ] Watch the network panel: sorting sends **no request**.

36. **The other two views.**
    - [ ] Disagreement: every row shows its own source id, including the second
          and third rows of the same source.
    - [ ] Sort by **Answers**: the widest numeric gap goes to one end. Check a
          case with gaps of 0.9 and 0.15 — read as text those order the wrong
          way round, and 0.9 must come out the larger.
    - [ ] Rows with no numeric spread stay at the bottom in **both** directions.
    - [ ] Inspectors: sorting by Recorded or Skipped orders numerically, and the
          signed-in dot column sorts by whether they are signed in.

## Auto-record (`[form] auto_advance`)

The feature is "the page moved on by itself", so all of it is browser behaviour.
Run against a project with `auto_advance = true` and a required radio.

37. **It is impossible to miss, and it works.**
    - [ ] An amber banner sits above the form on every source, not just the
          first, and cannot be dismissed. The record button reads
          `record & next (auto)`.
    - [ ] Click the last required field: the source is recorded and the next one
          appears, with no `Enter`. The position counter advances.
    - [ ] The same happens from the field's **shortcut key** — that is the path
          a fast inspector actually uses, and setting a radio from script fires
          no `change` event, so it is easy to leave broken.
    - [ ] The new source arrives with a blank form, not the previous answer.

38. **It does not fire when nobody answered anything.**
    - [ ] Press `[` to go back to the source you just recorded. The green
          "you recorded this" banner is shown and the button reads
          `revise & next` — **without** `(auto)`.
    - [ ] Change the answer there: it does **not** advance. Revising stays
          deliberate; press `Enter` to commit it.
    - [ ] With a project whose only required field is **bound to a marker**
          (`source = "vline:…"`, `required = true`): open a source. The field
          fills from the plot, "unanswered" is empty — and the page stays put.
          Drag the marker repeatedly: the value changes each time and the page
          still stays put. Filling a field from a marker is not an answer.
    - [ ] With a required **text or number** field, type into it. It must not
          record part-way through what you are typing; it fires when you leave
          the field.

39. **A mistake is recoverable, and the control case still works.**
    - [ ] Answer wrongly, `[` back, `u` to undo: the record clears and the
          cursor does not move. Answer again.
    - [ ] `grep submit var/events.jsonl` shows the mistake *and* the correction.
          Nothing was hidden by the speed.
    - [ ] With `auto_advance` absent or false: no banner, no `(auto)`, and
          answering does nothing until `Enter`. This is the default and the
          behaviour every existing project must keep.

## Typing versus shortcuts

Form shortcuts are bare digits and letters, so every box on the page is one a
digit could leak out of. Worth the two minutes on a project whose radio uses
`1`/`2`/`3`.

40. **A key typed into a box stays in that box.**
    - [ ] Finish a batch so the *take another* panel appears. Type `20` in the
          size box: the box reads `20`, and **no radio is answered**. Before
          this was fixed the `2` answered the radio and never reached the box,
          so the size read `0` — both halves of that are worth looking at.
    - [ ] Press `Enter` there: it takes a batch of 20, rather than recording the
          source behind the panel.
    - [ ] Type an identifier in the object-id box: no radio is answered, and
          `Enter` jumps to it with **one** `/api/goto-id` request in the network
          panel, not two.
    - [ ] Type `2.35` into a required number field: no radio is answered and,
          with `auto_advance` on, nothing is recorded until you leave the field.
    - [ ] Click the plot, then press `1`: the shortcut answers, as it must. The
          rule is about boxes you type in, not about the page losing its keys.
