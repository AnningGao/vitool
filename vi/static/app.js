// Page state machine: the cursor, one object at a time, and the form.
//
// Navigation is server-backed: /api/resume, /api/next and /api/prev move a
// cursor stored alongside the batch, so reloading the page lands back on the
// same object. That cursor is ephemeral — a restart releases the batch it points
// into — which is why it is not in the event log.
// Everything inside the plot — zoom, dragging, readouts — is pure view state and
// issues no requests at all.

import { SpectrumPlot, styleSwatch } from './plot.js';
import { formatValue } from './expr.js';
import { AnnotationForm } from './form.js';

const el = (id) => document.getElementById(id);

const state = {
  project: null,
  plot: null,
  form: null,
  position: null,
  object: null,
  busy: false,
};

async function request(url, options) {
  const response = await fetch(url, {
    headers: { accept: 'application/json', 'content-type': 'application/json' },
    ...options,
  });
  if (response.status === 401) {
    // The session ended — expired, swept as idle, or the server restarted.
    // Whatever the cause, the batch has gone back to the pool and the only
    // sensible next step is to sign in and take a new one.
    window.location.href = '/login';
    throw new Error('signed out');
  }
  const body = response.status === 204 ? null : await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(
      typeof body?.detail === 'string' ? body.detail : `${response.status} ${response.statusText}`,
    );
    error.status = response.status;
    error.detail = body?.detail;
    throw error;
  }
  return body;
}

// --------------------------------------------------------------------------
// rendering one object
// --------------------------------------------------------------------------

function showError(payload) {
  el('plot').style.display = 'none';
  el('readout').style.display = 'none';
  el('groups').style.display = 'none';
  el('annotate').style.display = 'none';
  el('error').style.display = 'block';
  el('error-title').textContent = `${payload.type} in ${payload.stage}()`;
  el('error-message').textContent = payload.message;
  el('error-traceback').textContent = payload.traceback || '';
}

function hideError() {
  el('error').style.display = 'none';
  el('plot').style.display = '';
  el('readout').style.display = '';
  el('groups').style.display = '';
  el('annotate').style.display = '';
}

function renderMeta(object) {
  const meta = el('meta');
  meta.textContent = '';
  const id = document.createElement('b');
  id.textContent = object.id;
  meta.appendChild(id);
  for (const [key, value] of Object.entries(object.meta || {})) {
    const span = document.createElement('span');
    const shown = typeof value === 'number' ? Number(value.toPrecision(6)) : value;
    span.textContent = `${key} ${shown === null ? '—' : shown}`;
    meta.appendChild(span);
  }
}

/** Reflect a position payload from /api/resume, /api/next, /api/prev or /api/result. */
function applyPosition(position) {
  state.position = position;
  el('position').textContent = `${position.order_index + 1} / ${position.total}`;
  el('prev').disabled = position.at_start;
  el('next').disabled = position.at_end;

  const { done, target } = position.inspections;
  const badge = el('insp');
  badge.textContent = `${done} / ${target} inspected`;
  badge.classList.toggle('done', done >= target);

  const skipped = el('skipped-before');
  skipped.classList.toggle('shown', Boolean(position.skipped_before));
  if (position.skipped_before) {
    const when = new Date(position.skipped_before.ts).toLocaleString();
    const why = position.skipped_before.reason;
    skipped.textContent = `You skipped this source on ${when}`
      + (why ? ` — "${why}"` : '')
      + '. It is back because everything else available to you is done.';
  }

  const recorded = el('recorded');
  recorded.classList.toggle('shown', Boolean(position.recorded));
  if (position.recorded) {
    recorded.textContent = '';
    const head = document.createElement('b');
    head.textContent = 'You recorded this object ';
    const when = document.createElement('span');
    when.textContent = new Date(position.recorded.ts).toLocaleString();
    recorded.append(head, when);
    recorded.append(
      document.createTextNode(' — the form shows that answer. Recording again revises it.'),
    );
  }
  el('undo').disabled = !position.recorded;
  // Skipping is only meaningful before an answer exists. Once one does, the
  // action available is undo, not skip.
  el('skip').hidden = Boolean(position.recorded);
  // The "(auto)" suffix is dropped on a source that already carries an answer,
  // because auto-advance deliberately does not fire there — the button should
  // not claim a behaviour this source will not get.
  const auto = state.project?.auto_advance && !position.recorded ? ' (auto)' : '';
  el('submit').textContent = (position.recorded ? 'revise & next' : 'record & next') + auto;
  state.form?.setValues(position.recorded ? position.recorded.form : null);
  updateBatch(position);
  updateSubmitNote();
  if (!el('overview-pane').hidden) renderOverview();
}

async function loadObject(objectId) {
  const object = await request(`/api/object/${encodeURIComponent(objectId)}`);
  state.object = object;
  renderMeta(object);

  if (object.error) {
    showError(object.error);
    return;
  }
  hideError();

  const digest = object.plot.payload_sha256;
  const response = await fetch(`/api/object/${encodeURIComponent(objectId)}/data?v=${digest}`);
  if (!response.ok) throw new Error(`payload fetch failed: ${response.status}`);
  state.plot.render(object.plot, await response.arrayBuffer());
  renderGroupPanel();
  updateClipStatus();

  const url = new URL(window.location);
  url.searchParams.set('id', object.id);
  window.history.replaceState({}, '', url);
}

/** Move to a position and draw whatever is there. */
async function go(position) {
  if (state.busy) return;
  state.busy = true;
  try {
    applyPosition(position);
    if (position.object_id) {
      await loadObject(position.object_id);
      // Bound fields follow the markers, but only where the inspector has not
      // already recorded an answer — a recorded answer is what was recorded.
      if (!position.recorded) state.form?.syncBound(state.plot);
      // applyPosition computed the unanswered list before the plot existed, so
      // a field the marker has just filled would still be listed as missing.
      // Note only: filling a bound field is not an answer the inspector gave,
      // and must never be what records a judgement.
      updateSubmitNote();
    }
  } catch (err) {
    showError({
      stage: 'fetch',
      type: 'NetworkError',
      message: String(err.message || err),
      traceback: '',
    });
  } finally {
    state.busy = false;
  }
}

const step = async (delta) => go(await request(delta > 0 ? '/api/next' : '/api/prev'));

// --------------------------------------------------------------------------
// recording
// --------------------------------------------------------------------------

function updateSubmitNote() {
  const note = el('submit-note');
  const missing = state.form?.missing() ?? [];
  note.textContent = missing.length ? `unanswered: ${missing.join(', ')}` : '';
  note.classList.toggle('warn', missing.length > 0);
}

/**
 * Auto-record: the inspector's own edit completed the form, so record it and
 * move on without waiting for Enter.
 *
 * Off unless the project asks for it, because it turns a misclick into a
 * recorded judgement on a source that is no longer on screen. Three guards,
 * each for a distinct way it could fire when nobody meant it to:
 *
 * - only when the inspector changed something, never when a dragged marker
 *   fills a bound field or a recorded answer is loaded back into the form;
 * - never on a source already recorded — coming back to look at your own
 *   answer must not fling you forward;
 * - never while a request is in flight, so two quick keystrokes cannot post
 *   the same judgement twice.
 */
function maybeAutoAdvance() {
  if (!state.project?.auto_advance) return;
  if (state.busy || !state.position?.object_id || state.position.recorded) return;
  if (!state.form || state.form.missing().length) return;
  submit();
}

async function post(body) {
  return request('/api/result', { method: 'POST', body: JSON.stringify(body) });
}

async function submit() {
  if (state.busy || !state.position?.object_id) return;
  const missing = state.form.missing();
  if (missing.length) {
    updateSubmitNote();
    state.form.focusFirstMissing();
    return;
  }
  const body = {
    kind: 'submit',
    object_id: state.position.object_id,
    form: state.form.values(),
  };
  try {
    await go(await post(body));
  } catch (err) {
    if (err.status !== 409) throw err;
    // The server refuses a second answer unless it is deliberate; ask, then say so.
    const previous = err.detail?.recorded;
    const when = previous ? new Date(previous.ts).toLocaleString() : 'earlier';
    const summary = previous
      ? Object.entries(previous.form)
        .map(([k, v]) => `${k}: ${v}`)
        .join(', ')
      : '';
    if (!window.confirm(`You already recorded this object ${when}:\n\n  ${summary}\n\nReplace it?`)) {
      return;
    }
    await go(await post({ ...body, revise: true }));
  }
}

async function takeBatch(size) {
  const batch = await request('/api/batch', {
    method: 'POST',
    body: JSON.stringify({ size: Number(size) || undefined }),
  });
  if (batch.short && batch.size > 0) {
    window.alert(`Requested ${batch.requested}, allocated ${batch.size} — `
      + 'that is all that is available to you right now.');
  }
  el('batch-done').classList.remove('shown');
  await go(await request('/api/resume'));
}

async function signOut() {
  await request('/api/logout', { method: 'POST' });
  window.location.href = '/login';
}

// --------------------------------------------------------------------------
// heartbeat
// --------------------------------------------------------------------------

// Closing a tab tells the server nothing: there is no goodbye a browser can be
// trusted to send. `pagehide` and `beforeunload` fire on an ordinary reload too,
// so acting on them would scatter a batch every time somebody pressed F5, and
// neither fires at all when the machine dies. So presence is stated positively —
// while this page is open it says so, and vi/batch.py takes the lease back once
// it stops hearing that.
//
// This interval must stay well under [batch] lease_grace_seconds, with room for
// the ~60s that browsers throttle timers to in a backgrounded tab.
const PING_MS = 20000;

/** Offer a fresh batch. Shown when we hold nothing, whatever the reason. */
function showNoBatch(position, reason) {
  el('batch-done').classList.add('shown');
  const pool = position.pool;
  el('batch-done-text').textContent = `${reason} `
    + (pool > 0
      ? `${pool} source${pool === 1 ? '' : 's'} available to you.`
      : 'Nothing is available to you right now.');
  el('next-batch').disabled = pool === 0;
}

async function heartbeat() {
  try {
    const { holding } = await request('/api/ping', { method: 'POST' });
    if (holding || !state.position?.object_id) return;
    // Asleep past the grace window: the sources on screen are somebody else's
    // to do now, and saying so is better than a puzzling refusal on submit.
    const position = await request('/api/resume');
    await go(position);
    showNoBatch(position, 'This page went quiet for long enough to look abandoned, '
      + 'so your unfinished sources went back to the pool.');
  } catch {
    // A dropped ping is not worth interrupting anyone for; the next one is 20s
    // away, and a genuinely dead session redirects to /login inside request().
  }
}

function startHeartbeat() {
  window.setInterval(heartbeat, PING_MS);
  // A backgrounded tab has its timers throttled, so ping the moment it comes
  // back rather than waiting out an interval that may have been stretched.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') heartbeat();
  });
}

async function skip() {
  // Guarded as well as hidden, so the `s` key cannot do what the button will
  // not: skipping something you have already answered is a contradiction.
  if (state.busy || !state.position?.object_id || state.position.recorded) return;
  await go(await post({ kind: 'skip', object_id: state.position.object_id }));
}

async function undo() {
  if (state.busy || !state.position?.recorded) return;
  if (!window.confirm('Undo your record for this object?')) return;
  // The judgement is not deleted; a revert is appended and the log keeps both.
  await go(await post({ kind: 'revert', object_id: state.position.object_id }));
}

// --------------------------------------------------------------------------
// line groups
// --------------------------------------------------------------------------

function renderGroupPanel() {
  const host = el('groups');
  host.textContent = '';
  const groups = state.plot.groups;
  if (!groups.length) return;

  for (const group of groups) {
    const chip = document.createElement('div');
    chip.className = 'vi-group';

    const toggle = document.createElement('input');
    toggle.type = 'checkbox';
    toggle.checked = group.visible;
    toggle.title = 'Show this group';
    toggle.addEventListener('click', (event) => {
      event.stopPropagation();
      state.plot.setGroupVisible(group, toggle.checked);
      refreshGroupPanel();
    });

    const swatch = document.createElement('span');
    swatch.className = 'vi-group-swatch';
    styleSwatch(swatch, group.spec.color, group.style);

    const name = document.createElement('span');
    name.className = 'vi-group-name';
    name.style.color = group.spec.color;
    name.textContent = group.spec.label;

    const z = document.createElement('span');
    z.className = 'vi-group-z';

    const lines = document.createElement('span');
    lines.className = 'vi-group-lines';
    lines.textContent = group.lines.map((line) => line.label).join(' · ');

    chip.append(toggle, swatch, name, z, lines);
    chip.addEventListener('click', () => {
      if (!group.visible) return;
      state.plot.select(group);
      refreshGroupPanel();
    });
    host.appendChild(chip);
    group.chip = chip;
    group.zCell = z;
  }
  refreshGroupPanel();
}

function refreshGroupPanel() {
  for (const group of state.plot.groups) {
    if (!group.chip) continue;
    group.chip.classList.toggle('vi-group-active', state.plot.selected === group);
    group.chip.classList.toggle('vi-group-hidden', !group.visible);
    group.zCell.textContent = `z = ${formatValue(group.z, '.4f')}`;
  }
}

function cycleSelection() {
  const candidates = state.plot.markers().filter((m) => m.spec.draggable && m.visible !== false);
  if (!candidates.length) return;
  const at = candidates.indexOf(state.plot.selected);
  state.plot.select(candidates[(at + 1) % candidates.length]);
  refreshGroupPanel();
}

/** Header summary of the current batch, and the panel shown when it runs out. */
function updateBatch(position) {
  const batch = position?.batch;
  if (!batch || !batch.total) {
    el('batch-progress').textContent = '';
    return;
  }
  const done = batch.answered + batch.skipped;
  el('batch-progress').textContent = `batch ${done}/${batch.total}`;

  const panel = el('batch-done');
  panel.classList.toggle('shown', Boolean(batch.finished));
  if (batch.finished) {
    const pool = position.pool;
    el('batch-done-text').textContent = pool > 0
      ? `Batch finished — ${batch.answered} recorded, ${batch.skipped} skipped. `
        + `${pool} source${pool === 1 ? '' : 's'} still available to you.`
      : `Batch finished — ${batch.answered} recorded, ${batch.skipped} skipped. `
        + 'Nothing else is available to you right now: every source is either '
        + 'finished or held by somebody else.';
    el('next-batch').disabled = pool === 0;
  }
}

// --------------------------------------------------------------------------
// batch overview
// --------------------------------------------------------------------------

/** Count each state in a batch listing. Pure, so it can be tested without a DOM. */
export function batchCounts(objects) {
  const counts = { inspected: 0, skipped: 0, pending: 0 };
  for (const row of objects) counts[row.status] += 1;
  return counts;
}

/** "12 inspected · 3 skipped · 5 to do", omitting whichever are zero. */
export function summariseBatch(objects) {
  const counts = batchCounts(objects);
  const parts = [];
  if (counts.inspected) parts.push(`${counts.inspected} inspected`);
  if (counts.skipped) parts.push(`${counts.skipped} skipped`);
  if (counts.pending) parts.push(`${counts.pending} to do`);
  return parts.length ? parts.join(' · ') : 'nothing in this batch';
}

/**
 * Column definitions for the batch pane.
 *
 * Header and cells are generated from this one list, so a column's label and
 * its values cannot end up aligned differently — which is exactly what happened
 * when the two were built separately: right-aligned numbers under left-aligned
 * headings.
 */
export function overviewColumns(metaKeys) {
  return [
    { key: 'position', label: '#', cls: 'num' },
    { key: 'object', label: 'Source' },
    { key: 'status', label: 'Status' },
    ...metaKeys.map((name) => ({ key: `meta:${name}`, label: name, cls: 'num' })),
    { key: 'answer', label: 'Answer' },
  ];
}

/** The text of one cell. Numbers are rounded for width, not for meaning. */
export function overviewCell(column, row) {
  if (column.key === 'position') return String(row.order_index + 1);
  if (column.key === 'object') return row.object_id;
  if (column.key === 'status') return row.status === 'pending' ? 'not inspected' : row.status;
  if (column.key === 'answer') {
    return row.form
      ? Object.entries(row.form).map(([k, v]) => `${k}: ${v ?? '—'}`).join('  ')
      : '';
  }
  const value = (row.meta || {})[column.key.slice(5)];
  if (value == null) return '—';
  return typeof value === 'number' ? String(Number(value.toPrecision(5))) : String(value);
}

async function renderOverview() {
  const body = await request('/api/batch');
  el('overview-counts').textContent = summariseBatch(body.objects);

  const host = el('overview-body');
  host.textContent = '';
  if (!body.objects.length) {
    const empty = document.createElement('p');
    empty.className = 'muted';
    empty.style.padding = '16px';
    empty.textContent = 'You are not holding any sources.';
    host.appendChild(empty);
    return;
  }

  const columns = overviewColumns(Object.keys(body.objects[0].meta || {}).slice(0, 3));
  const table = document.createElement('table');
  const head = document.createElement('tr');
  for (const column of columns) {
    const th = document.createElement('th');
    th.textContent = column.label;
    if (column.cls) th.className = column.cls;
    head.appendChild(th);
  }
  table.createTHead().appendChild(head);

  const tbody = table.createTBody();
  for (const row of body.objects) {
    const tr = document.createElement('tr');
    tr.classList.toggle('here', row.order_index === body.cursor);

    for (const column of columns) {
      const td = document.createElement('td');
      if (column.cls) td.className = column.cls;

      if (column.key === 'object') {
        const code = document.createElement('code');
        code.textContent = row.object_id;
        td.appendChild(code);
      } else if (column.key === 'status') {
        const badge = document.createElement('span');
        badge.className = `badge badge-${row.status}`;
        badge.textContent = overviewCell(column, row);
        td.appendChild(badge);
        if (row.status === 'inspected' && row.skipped) {
          // Only possible for records made before skipping an answered source
          // was refused; saying so is better than quietly picking one.
          const note = document.createElement('span');
          note.className = 'also-skipped';
          note.textContent = ' also skipped';
          td.appendChild(note);
        }
      } else {
        td.textContent = overviewCell(column, row);
        if (column.key === 'answer') td.className = 'muted';
      }
      tr.appendChild(td);
    }

    // The pane is also how you get back to something: a list of your own work
    // you could not navigate would only be half useful.
    tr.addEventListener('click', async () => {
      await go(await request(`/api/goto/${row.order_index}`));
      toggleOverview(false);
    });
    tbody.appendChild(tr);
  }
  host.appendChild(table);
}

async function toggleOverview(show) {
  const pane = el('overview-pane');
  const next = show === undefined ? pane.hidden : show;
  pane.hidden = !next;
  el('overview').classList.toggle('active', next);
  if (next) await renderOverview();
}

function updateClipStatus() {
  const { clipped, total } = state.plot.clipInfo;
  el('clip').classList.toggle('active', state.plot.clipOutliers);
  el('clip-count').textContent =
    state.plot.clipOutliers && clipped > 0 ? `${clipped} of ${total} samples off-scale` : '';
}

// --------------------------------------------------------------------------
// keyboard
// --------------------------------------------------------------------------

// Input types whose keys are commands to the control, not text going into it.
const NON_TYPING_INPUTS = new Set([
  'radio', 'checkbox', 'button', 'submit', 'reset', 'file', 'image', 'color', 'range',
]);

/**
 * Whether a keystroke is going into a box the inspector is typing in.
 *
 * The question has to be about the *control*, never about which control it is.
 * This once asked `type === 'text'`, which is true of the object-id box and of
 * the form's own fields but not of the batch-size box — so typing `20` sources
 * answered a two-option radio on the way past, and with `auto_advance` on that
 * recorded a judgement nobody made.
 *
 * Duck-typed on `tagName`/`type` rather than `instanceof HTMLInputElement` so
 * the test runner can call it without a DOM.
 */
export function isTypingTarget(target) {
  if (!target) return false;
  if (target.isContentEditable) return true;
  const tag = String(target.tagName ?? '').toLowerCase();
  if (tag === 'textarea') return true;
  if (tag !== 'input') return false;
  // An input with no type, or one this browser does not know, is a text box.
  return !NON_TYPING_INPUTS.has(String(target.type ?? 'text').toLowerCase());
}

function onKeyDown(event) {
  if (isTypingTarget(event.target)) {
    // `Enter` and `Escape` mean "done here". What `Enter` then *does* belongs
    // to the box itself, and each one says so with its own listener in boot().
    if (event.key === 'Enter' || event.key === 'Escape') event.target.blur();
    return;
  }
  if (event.metaKey || event.ctrlKey || event.altKey) return;

  // Form shortcuts are checked first; vi/config.py refuses any that collide
  // with the keys below, so this order cannot hide a plot command.
  if (state.form?.handleKey(event.key)) {
    event.preventDefault();
    updateSubmitNote();
    return;
  }

  switch (event.key) {
    case 'ArrowLeft':
      event.preventDefault();
      state.plot.nudgeSelected(event.shiftKey ? -10 : -1);
      break;
    case 'ArrowRight':
      event.preventDefault();
      state.plot.nudgeSelected(event.shiftKey ? 10 : 1);
      break;
    case 'Enter':
      event.preventDefault();
      submit();
      break;
    case 's':
      skip();
      break;
    case 'u':
      undo();
      break;
    case 'r':
      state.plot.resetZoom();
      updateClipStatus();
      break;
    case 'y':
      el('ylock').classList.toggle('active', state.plot.toggleYLock());
      break;
    case 'c':
      state.plot.toggleClip();
      el('ylock').classList.remove('active');
      updateClipStatus();
      break;
    case 'g':
      cycleSelection();
      break;
    case 'b':
      toggleOverview();
      break;
    case '[':
      step(-1);
      break;
    case ']':
      step(1);
      break;
    default:
      break;
  }
}

/**
 * Jump to a source by the id typed in the header box.
 *
 * The server resolves the id, because only it knows where that source sits in
 * *this* inspector's batch. An earlier version fetched the whole campaign and
 * used the object's campaign rank as a batch position — two different numbers
 * that happen to have the same type, so it landed somewhere plausible and wrong.
 */
async function gotoId(objectId) {
  const note = el('goto-note');
  note.textContent = '';
  if (!objectId) return;
  try {
    await go(await request(`/api/goto-id/${encodeURIComponent(objectId)}`));
    el('goto').value = '';
  } catch (err) {
    if (err.status !== 404) throw err;
    // Not held is the ordinary outcome — a batch is a small part of a campaign.
    note.textContent = 'not in your batch';
  }
}

// --------------------------------------------------------------------------
// boot
// --------------------------------------------------------------------------

async function boot() {
  state.project = await request('/api/project');
  state.plot = new SpectrumPlot(el('plot'), el('readout'), state.project.plot_options);
  state.plot.onViewChange = updateClipStatus;
  state.plot.onLineMove = () => {
    refreshGroupPanel();
    if (!state.position?.recorded) state.form?.syncBound(state.plot);
    updateSubmitNote();
  };

  state.form = new AnnotationForm(el('form'), state.project.form, submit);
  el('form').addEventListener('vi-change', () => {
    updateSubmitNote();
    maybeAutoAdvance();
  });

  // Not dismissable: somebody joining a campaign half way through must not be
  // able to miss that their next click is final, and `[` then `u` is the
  // recovery they need to know about.
  el('auto-advance-warning').hidden = !state.project.auto_advance;

  el('project-name').textContent = state.project.name;
  document.title = `vitool — ${state.project.name}`;
  el('who').textContent = `${state.project.user} (${state.project.role})`;
  el('admin-link').hidden = state.project.role !== 'manager';
  el('next-batch-size').value = state.project.batch_defaults.size;
  el('next-batch-size').max = state.project.batch_defaults.max;

  const p = state.project.progress;
  el('phase-note').textContent =
    `${p.objects} objects, ${p.complete} complete at ${p.reachable} inspection`
    + `${p.reachable === 1 ? '' : 's'} each`
    + (p.target > p.users
      ? ` — the target of ${p.target} needs ${p.target} inspectors and this project has `
        + `${p.users}, so no object can reach it yet.`
      : '.');

  el('prev').addEventListener('click', () => step(-1));
  el('next').addEventListener('click', () => step(1));
  el('submit').addEventListener('click', submit);
  el('skip').addEventListener('click', skip);
  el('undo').addEventListener('click', undo);
  el('reset').addEventListener('click', () => {
    state.plot.resetZoom();
    updateClipStatus();
  });
  el('clip').addEventListener('click', () => {
    state.plot.toggleClip();
    el('ylock').classList.remove('active');
    updateClipStatus();
  });
  el('ylock').addEventListener('click', (event) => {
    event.target.classList.toggle('active', state.plot.toggleYLock());
  });
  el('error-skip').addEventListener('click', () => step(1));
  el('overview').addEventListener('click', () => toggleOverview());
  el('overview-close').addEventListener('click', () => toggleOverview(false));
  el('logout').addEventListener('click', signOut);
  el('logout-2').addEventListener('click', signOut);
  el('next-batch').addEventListener('click', () => takeBatch(el('next-batch-size').value));
  // Enter in the size box means "take that many". The global handler treats it
  // as a box to type in and so no longer reaches the form's `Enter`, and a
  // number typed with nowhere to send it would be a dead key.
  el('next-batch-size').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !el('next-batch').disabled) takeBatch(event.target.value);
  });
  el('goto').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') gotoId(event.target.value.trim());
  });
  window.addEventListener('keydown', onKeyDown);

  startHeartbeat();

  const position = await request('/api/resume');
  if (!position.object_id) {
    // Signed in but holding nothing: offer a batch rather than an empty plot.
    showNoBatch(position, 'You are not holding any sources.');
    return;
  }
  await go(position);
}

// Only in a browser: the test runner imports this module for its pure helpers,
// and starting the page from an import would fire requests at nothing.
if (typeof document !== 'undefined') boot();
