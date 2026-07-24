// Page state machine: fetch one object, hand it to the plot, wire the keyboard.
//
// Phase 1 navigation is stateless on purpose. The order comes from the index and
// nothing is written anywhere; the resumable per-user cursor arrives in Phase 2,
// at which point ?id= and the arrow buttons become views onto that cursor
// instead of onto the raw index.

import { SpectrumPlot, styleSwatch } from './plot.js';
import { formatValue } from './expr.js';

const el = (id) => document.getElementById(id);

const state = {
  project: null,
  id: null,
  orderIndex: 0,
  total: 0,
  plot: null,
  busy: false,
};

async function getJSON(url) {
  const response = await fetch(url, { headers: { accept: 'application/json' } });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`${response.status} ${response.statusText}: ${detail}`);
  }
  return response.json();
}

function showError(payload) {
  el('plot').style.display = 'none';
  el('readout').style.display = 'none';
  el('error').style.display = 'block';
  el('error-title').textContent = `${payload.type} in ${payload.stage}()`;
  el('error-message').textContent = payload.message;
  el('error-traceback').textContent = payload.traceback;
}

function hideError() {
  el('error').style.display = 'none';
  el('plot').style.display = '';
  el('readout').style.display = '';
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

async function loadObject(objectId) {
  if (state.busy) return;
  state.busy = true;
  try {
    const object = await getJSON(`/api/object/${encodeURIComponent(objectId)}`);
    state.id = object.id;
    state.orderIndex = object.order_index;
    state.total = object.total;
    el('position').textContent = `${object.order_index + 1} / ${object.total}`;
    el('goto').value = object.id;
    el('prev').disabled = object.order_index === 0;
    el('next').disabled = object.order_index >= object.total - 1;
    renderMeta(object);

    if (object.error) {
      showError(object.error);
      return;
    }
    hideError();

    // The digest ties these bytes to the offsets in the metadata just fetched.
    const digest = object.plot.payload_sha256;
    const response = await fetch(
      `/api/object/${encodeURIComponent(objectId)}/data?v=${digest}`,
    );
    if (!response.ok) throw new Error(`payload fetch failed: ${response.status}`);
    const buffer = await response.arrayBuffer();
    state.plot.render(object.plot, buffer);
    renderGroupPanel();
    updateClipStatus();

    const url = new URL(window.location);
    url.searchParams.set('id', object.id);
    window.history.replaceState({}, '', url);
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

/**
 * The group panel: one chip per redshift-locked group.
 *
 * The checkbox shows or hides a group; clicking the chip makes it the one the
 * arrow keys nudge. The swatch repeats the group's colour and dash pattern so a
 * chip and its lines in the plot are obviously the same thing.
 */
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

/** Update the parts of the panel that change as groups are dragged or selected. */
function refreshGroupPanel() {
  for (const group of state.plot.groups) {
    if (!group.chip) continue;
    group.chip.classList.toggle('vi-group-active', state.plot.selected === group);
    group.chip.classList.toggle('vi-group-hidden', !group.visible);
    group.zCell.textContent = `z = ${formatValue(group.z, '.4f')}`;
  }
}

/** Move selection to the next draggable marker, so the keyboard can reach every group. */
function cycleSelection() {
  const candidates = state.plot.markers().filter((m) => m.spec.draggable && m.visible !== false);
  if (!candidates.length) return;
  const at = candidates.indexOf(state.plot.selected);
  state.plot.select(candidates[(at + 1) % candidates.length]);
  refreshGroupPanel();
}

function updateClipStatus() {
  const { clipped, total } = state.plot.clipInfo;
  el('clip').classList.toggle('active', state.plot.clipOutliers);
  el('clip-count').textContent =
    state.plot.clipOutliers && clipped > 0
      ? `${clipped} of ${total} samples off-scale`
      : '';
}

async function step(delta) {
  const target = state.orderIndex + delta;
  if (target < 0 || target >= state.total) return;
  const page = await getJSON(`/api/objects?offset=${target}&limit=1`);
  if (page.objects.length) await loadObject(page.objects[0].id);
}

function onKeyDown(event) {
  if (event.target instanceof HTMLInputElement) {
    if (event.key === 'Enter') loadObject(event.target.value.trim());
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

async function boot() {
  state.project = await getJSON('/api/project');
  state.plot = new SpectrumPlot(el('plot'), el('readout'), state.project.plot_options);
  state.plot.onViewChange = updateClipStatus;
  state.plot.onLineMove = refreshGroupPanel;

  el('project-name').textContent = state.project.name;
  document.title = `vitool — ${state.project.name}`;
  el('phase-note').textContent =
    `Phase 1: ${state.project.count} objects indexed. Nothing is recorded yet — the `
    + `annotation form (${state.project.form.length} field`
    + `${state.project.form.length === 1 ? '' : 's'} defined in project.toml) and the `
    + 'resumable cursor arrive in Phase 2.';

  el('prev').addEventListener('click', () => step(-1));
  el('next').addEventListener('click', () => step(1));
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
  el('goto').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') loadObject(event.target.value.trim());
  });
  window.addEventListener('keydown', onKeyDown);

  const requested = new URL(window.location).searchParams.get('id');
  if (requested) {
    await loadObject(requested);
  } else {
    const page = await getJSON('/api/objects?offset=0&limit=1');
    if (page.objects.length) await loadObject(page.objects[0].id);
  }
}

boot();
