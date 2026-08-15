# Keyboard and mouse

Everything an inspector can do without leaving the keyboard. Nothing here sends a
request to the server except where noted — the plot is entirely client-side.

---

## Mouse

| Gesture | Action |
|---|---|
| drag **on a line** | move that line (and, in a group, all its siblings) |
| drag **anywhere else** | zoom to the selected wavelength range |
| double-click | reset the zoom |
| click a group chip | select that group for the arrow keys |
| click the chip's checkbox | show or hide that group |
| click a row in the batch view | jump to that source *(sends a request)* |
| click a column heading in `/admin` | sort by it; click again to reverse |

## The plot

| Key | Action |
|---|---|
| `r` | reset the zoom |
| `y` | lock / unlock the y range |
| `c` | toggle spike clipping |
| `g` | select the next line group |
| `←` `→` | nudge the selected marker one pixel |
| `shift` `←` `→` | nudge it ten pixels |

**Y-lock** (`y`) holds the vertical scale while you zoom horizontally, so two
regions can be compared at the same scale.

**Spike clipping** (`c`) toggles whether sky-residual spikes are ignored when
scaling the y axis. The header says how many samples are off-scale whenever it is
doing something, so nothing is hidden silently.

**With several panels**, `r`, `y` and `c` act on the whole figure rather than on
whichever one you last touched, and the off-scale count is the total across it.
Zooming and dragging, by contrast, are local: a drag zooms the panel it started
in, and every panel sharing that panel's x axis follows exactly. The arrow keys
nudge the selected marker wherever it happens to be drawn.

## Recording

| Key | Action |
|---|---|
| `Enter` | record the form and advance |
| `s` | skip this object without recording |
| `u` | undo your record for this object |
| the form's own keys | per project — one key per radio option |

`Enter` refuses if a required field is unanswered, and says which.

**With `auto_advance` on** (see [`project.toml`](project-toml.md#auto_advance--the-dangerous-mode))
you rarely press `Enter` at all: answering the last required field records and
advances by itself, whether you clicked or used the field's own shortcut key. An
amber banner above the form says so for the whole session. To undo a mistake,
`[` then `u`. A source you have already answered never auto-advances, so
revising stays deliberate.

**Recording an object twice** asks for confirmation first, showing the previous
answer. Both stay in the log.

**`s` is hidden once you have recorded** something: a skip means "I am not
answering this", which cannot follow an answer. Undo first if you mean to
withdraw.

**`u` does not move the cursor.** Undoing a revision restores the earlier answer
rather than clearing the object — you withdrew the correction, not the whole
judgement.

## Navigation

| Key | Action |
|---|---|
| `[` | previous object |
| `]` | next object |
| `b` | show / hide the batch view |
| the object-id box | jump to a source by identifier |

The **object-id box** searches **your current batch**, not the whole campaign —
those are the only sources you can move to. Typing an id you are not holding says
*not in your batch* rather than doing nothing.

The **batch view** (`b`) lists every source you hold with its state — inspected,
skipped, or not inspected — alongside its catalogue columns and your answer.

## While you are typing

**Every key on this page is off while the cursor is in a box you can type in.**
Shortcuts are bare letters and digits, so there is no other way to type a
redshift of `2.35`, an object identifier, or a batch size of `20` without also
answering a form whose options are on `1`, `2` and `3`.

That applies to every box, not to a list of them: the object-id box, the
batch-size box, and a form's own fields all behave the same way, whatever they
hold. `Enter` and `Escape` leave the box; `Enter` first does whatever that box
is for — takes the batch, jumps to the source, commits the value you typed.

## Reserved keys

These belong to the plot and navigation, so a form shortcut claiming one is a
startup error rather than a key that quietly does two things:

```
r  y  c  g  u  s  b  [  ]  Enter  ←  →
```

## Related

* [Reference: form fields](project-toml.md#formfields) — defining your own shortcuts
* [Tutorial: first run](../tutorial/1-first-run.md)
