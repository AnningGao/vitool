// The manager's views: who recorded what, where inspectors disagreed, and how
// each of them is getting on.
//
// Everything shown here comes from /api/admin/*, which is manager-only. This
// page enforces nothing itself — it just renders what the server was willing to
// give it, and says so plainly when that is nothing.

const el = (id) => document.getElementById(id);

async function getJSON(url) {
  const response = await fetch(url, { headers: { accept: 'application/json' } });
  if (response.status === 401) {
    window.location.href = '/login';
    throw new Error('signed out');
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    const error = new Error(body.detail || `${response.status} ${response.statusText}`);
    error.status = response.status;
    throw error;
  }
  return response.json();
}

/** Whether a cell is a DOM element. Guarded, so the sort can be tested in node. */
function isNode(value) {
  return typeof Node !== 'undefined' && value instanceof Node;
}

/** A cell with nothing in it. `false` and `0` are answers, so they are not this. */
function isMissing(value) {
  return value == null || value === '';
}

/**
 * The value a column sorts on, which is not always the value it shows.
 *
 * A cell may be a DOM node — an object id in a `<code>`, a status dot, a revert
 * button — and a rendered timestamp is a locale string that sorts
 * alphabetically, which for dates is simply wrong. So a column may name its own
 * key, usually a raw value carried alongside the display one.
 */
function sortValue(column, row) {
  if (column.sort) return column.sort(row);
  const value = row[column.key];
  return isNode(value) ? value.textContent : value;
}

/**
 * Order two cell values, ascending, absent ones last.
 *
 * Text compares numerically-aware, so `obj2` precedes `obj10` and an identifier
 * that happens to be a long number orders as the number it looks like.
 */
export function compareValues(a, b) {
  if (isMissing(a) || isMissing(b)) {
    return isMissing(a) && isMissing(b) ? 0 : (isMissing(a) ? 1 : -1);
  }
  if (typeof a === 'boolean' || typeof b === 'boolean') return (a ? 1 : 0) - (b ? 1 : 0);
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true });
}

/**
 * Rows in the order a column asks for.
 *
 * A copy, and a stable sort, so rows the column cannot separate keep the order
 * the server sent — which is `(object_id, user)`. Sorting by inspector therefore
 * still lists each inspector's sources in order, rather than scrambling them.
 *
 * Absent values are held out of the direction flip and always sort **last**. A
 * blank is not the smallest value, it is the absence of one; reversing the
 * column to see the other end should not fill the top of it with gaps.
 */
export function sortRows(rows, column, direction) {
  if (!column) return rows.slice();
  const sign = direction === 'desc' ? -1 : 1;
  return rows.slice().sort((a, b) => {
    const left = sortValue(column, a);
    const right = sortValue(column, b);
    if (isMissing(left) || isMissing(right)) return compareValues(left, right);
    return sign * compareValues(left, right);
  });
}

// Which column each table is sorted by, kept across reloads: reverting a record
// re-renders the results table, and having it jump back to its default order
// under the manager's cursor would be its own small bug.
const sortState = new Map();

/** Whether a column can be sorted on. `sort: null` opts a column out. */
function isSortable(column) {
  return column.sort !== null;
}

/**
 * Render an array of objects as a table, sortable by clicking a header.
 *
 * `columns` is `[{key, label, cls, sort}]`. `sort` is a function from a row to
 * the value that column orders by; omit it to sort on the cell itself, or pass
 * `null` for a column that is not orderable — an action button has no order.
 */
export function renderTable(host, columns, rows, emptyMessage) {
  host.textContent = '';
  if (!rows.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = emptyMessage;
    host.appendChild(empty);
    return;
  }

  const state = sortState.get(host.id) || { key: null, direction: 'asc' };
  const active = columns.find((column) => column.key === state.key && isSortable(column));

  const table = document.createElement('table');
  const head = document.createElement('tr');
  for (const column of columns) {
    const th = document.createElement('th');
    th.textContent = column.label;
    if (column.cls) th.className = column.cls;
    if (isSortable(column)) {
      th.classList.add('sortable');
      const on = column === active;
      th.setAttribute('aria-sort', on ? (state.direction === 'asc' ? 'ascending' : 'descending') : 'none');
      if (on) {
        const arrow = document.createElement('span');
        arrow.className = 'arrow';
        arrow.textContent = state.direction === 'asc' ? '▲' : '▼';
        th.appendChild(arrow);
      }
      th.title = `Sort by ${column.label || column.key}`;
      th.addEventListener('click', () => {
        // Same column again reverses; a different column starts ascending,
        // because "which is largest" is the question a fresh column is asked.
        sortState.set(host.id, {
          key: column.key,
          direction: on && state.direction === 'asc' ? 'desc' : 'asc',
        });
        renderTable(host, columns, rows, emptyMessage);
      });
    }
    head.appendChild(th);
  }
  table.createTHead().appendChild(head);

  const body = table.createTBody();
  for (const row of sortRows(rows, active, state.direction)) {
    const tr = document.createElement('tr');
    for (const column of columns) {
      const td = document.createElement('td');
      if (column.cls) td.className = column.cls;
      const value = row[column.key];
      if (isNode(value)) td.appendChild(value);
      else td.textContent = value == null ? '—' : String(value);
      tr.appendChild(td);
    }
    body.appendChild(tr);
  }
  host.appendChild(table);
}

/** One-line summary of a recorded answer, for a table cell. */
export function summariseForm(form) {
  return Object.entries(form)
    .map(([key, value]) => `${key}: ${value == null ? '—' : value}`)
    .join('   ');
}

/** How a disagreement on one field reads: the answers, and the gap if numeric. */
export function describeDisagreement(field) {
  const answers = Object.entries(field.values)
    .map(([user, value]) => `${user}: ${value == null ? '—' : value}`)
    .join('   vs   ');
  if (field.spread === undefined) return answers;
  // The size of the gap is what separates "rounding" from "different object".
  return `${answers}   (${Number(field.spread.toPrecision(4))} apart)`;
}

// --------------------------------------------------------------------------

async function loadResults() {
  const params = new URLSearchParams();
  if (el('filter-user').value) params.set('user', el('filter-user').value);
  if (el('filter-object').value.trim()) params.set('object_id', el('filter-object').value.trim());
  const body = await getJSON(`/api/admin/results?${params}`);

  const select = el('filter-user');
  if (select.options.length <= 1) {
    for (const name of body.users) {
      const option = document.createElement('option');
      option.value = name;
      option.textContent = name;
      select.appendChild(option);
    }
  }
  el('results-count').textContent = `${body.results.length} record${body.results.length === 1 ? '' : 's'}`;

  const rows = body.results.map((result) => {
    const button = document.createElement('button');
    button.className = 'act';
    button.textContent = 'revert';
    button.addEventListener('click', async () => {
      if (!window.confirm(
        `Withdraw ${result.user}'s record for ${result.object_id}?\n\n`
        + `${summariseForm(result.form)}\n\n`
        + 'Their judgement stays in the log; the current answer is removed.',
      )) return;
      await fetch('/api/admin/revert', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ user: result.user, object_id: result.object_id }),
      });
      await loadResults();
    });
    const code = document.createElement('code');
    code.textContent = result.object_id;
    return {
      object_id: code,
      user: result.user,
      ts: new Date(result.ts).toLocaleString(),
      form: summariseForm(result.form),
      action: button,
      // Raw values for sorting. `ts` in particular: the cell shows a locale
      // string, and ordering those alphabetically puts April before January.
      ts_raw: result.ts,
      object_id_raw: result.object_id,
    };
  });
  renderTable(
    el('results-table'),
    [
      { key: 'object_id', label: 'Source', sort: (row) => row.object_id_raw },
      { key: 'user', label: 'Inspector' },
      { key: 'ts', label: 'Recorded', sort: (row) => row.ts_raw },
      { key: 'form', label: 'Answer' },
      { key: 'action', label: '', sort: null },
    ],
    rows,
    'Nothing recorded yet.',
  );
}

async function loadAgreement() {
  const body = await getJSON('/api/admin/agreement');
  el('agreement-summary').textContent =
    `${body.disagreeing} of ${body.compared} source${body.compared === 1 ? '' : 's'} `
    + 'inspected more than once have answers that differ.';

  // Every row carries its own source id, rather than blanking the repeats of a
  // group: under any sort but the default, the groups are no longer adjacent and
  // a blank would name the wrong object.
  const rows = body.disagreements.flatMap((entry) =>
    entry.fields.map((field) => {
      const code = document.createElement('code');
      code.textContent = entry.object_id;
      const detail = document.createElement('span');
      detail.textContent = describeDisagreement(field);
      if (field.spread !== undefined) detail.className = 'spread';
      return {
        object_id: code,
        field: field.field,
        values: detail,
        object_id_raw: entry.object_id,
        // Ordering by the size of the gap is the point of the view: "2.35 vs
        // 2.36" and "2.35 vs 1.81" need different amounts of a manager's
        // attention. Fields with no numeric spread sort last, as absent values.
        spread: field.spread,
      };
    }));
  renderTable(
    el('agreement-table'),
    [
      { key: 'object_id', label: 'Source', sort: (row) => row.object_id_raw },
      { key: 'field', label: 'Field' },
      { key: 'values', label: 'Answers', sort: (row) => row.spread },
    ],
    rows,
    'No disagreements — either nothing has been inspected twice yet, or everyone agreed.',
  );

  renderTable(
    el('skipped-table'),
    [
      { key: 'object_id', label: 'Source', sort: (row) => row.object_id_raw },
      { key: 'inspectors', label: 'Inspectors', cls: 'num' },
      { key: 'times', label: 'Skips', cls: 'num' },
    ],
    body.repeatedly_skipped.map((row) => {
      const code = document.createElement('code');
      code.textContent = row.object_id;
      return { ...row, object_id: code, object_id_raw: row.object_id };
    }),
    'No source has been skipped by more than one inspector.',
  );
}

async function loadInspectors() {
  const body = await getJSON('/api/admin/inspectors');
  renderTable(
    el('inspectors-table'),
    [
      { key: 'signed_in', label: '', sort: (row) => row.online },
      { key: 'name', label: 'Inspector' },
      { key: 'role', label: 'Role' },
      { key: 'recorded', label: 'Recorded', cls: 'num' },
      { key: 'skipped', label: 'Skipped', cls: 'num' },
      { key: 'holding', label: 'Holding now', cls: 'num' },
    ],
    body.inspectors.map((row) => {
      const dot = document.createElement('span');
      dot.className = row.signed_in ? 'dot on' : 'dot';
      dot.title = row.signed_in ? 'signed in' : 'not signed in';
      return { ...row, signed_in: dot, online: row.signed_in };
    }),
    'No accounts yet.',
  );
}

const LOADERS = { results: loadResults, agreement: loadAgreement, inspectors: loadInspectors };

function show(view) {
  for (const button of document.querySelectorAll('nav button')) {
    button.classList.toggle('active', button.dataset.view === view);
  }
  for (const section of document.querySelectorAll('section')) {
    section.classList.toggle('active', section.id === `view-${view}`);
  }
  LOADERS[view]();
}

async function boot() {
  try {
    const project = await getJSON('/api/project');
    el('project').textContent = `${project.name} — admin`;
    el('who').textContent = `${project.user} (${project.role})`;
    await loadResults();
  } catch (err) {
    if (err.status !== 403) throw err;
    // An inspector who follows a link here should be told why, not shown an
    // empty page that looks broken.
    document.querySelector('nav').hidden = true;
    for (const section of document.querySelectorAll('section')) section.hidden = true;
    const denied = el('denied');
    denied.hidden = false;
    denied.textContent = 'This view is for managers. '
      + 'Your account can inspect, but not see or change other people’s records.';
    return;
  }
  for (const button of document.querySelectorAll('nav button')) {
    button.addEventListener('click', () => show(button.dataset.view));
  }
  el('filter-user').addEventListener('change', loadResults);
  el('filter-object').addEventListener('input', loadResults);
}

boot();
