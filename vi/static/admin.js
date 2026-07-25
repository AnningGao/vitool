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

/** Render an array of objects as a table. `columns` is [key, label, className]. */
export function renderTable(host, columns, rows, emptyMessage) {
  host.textContent = '';
  if (!rows.length) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = emptyMessage;
    host.appendChild(empty);
    return;
  }
  const table = document.createElement('table');
  const head = document.createElement('tr');
  for (const [, label, cls] of columns) {
    const th = document.createElement('th');
    th.textContent = label;
    if (cls) th.className = cls;
    head.appendChild(th);
  }
  table.createTHead().appendChild(head);

  const body = table.createTBody();
  for (const row of rows) {
    const tr = document.createElement('tr');
    for (const [key, , cls] of columns) {
      const td = document.createElement('td');
      if (cls) td.className = cls;
      const value = row[key];
      if (value instanceof Node) td.appendChild(value);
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
    };
  });
  renderTable(
    el('results-table'),
    [['object_id', 'Source'], ['user', 'Inspector'], ['ts', 'Recorded'],
      ['form', 'Answer'], ['action', '']],
    rows,
    'Nothing recorded yet.',
  );
}

async function loadAgreement() {
  const body = await getJSON('/api/admin/agreement');
  el('agreement-summary').textContent =
    `${body.disagreeing} of ${body.compared} source${body.compared === 1 ? '' : 's'} `
    + 'inspected more than once have answers that differ.';

  const rows = body.disagreements.flatMap((entry) =>
    entry.fields.map((field, i) => {
      const code = document.createElement('code');
      code.textContent = i === 0 ? entry.object_id : '';
      const detail = document.createElement('span');
      detail.textContent = describeDisagreement(field);
      if (field.spread !== undefined) detail.className = 'spread';
      return { object_id: code, field: field.field, values: detail };
    }));
  renderTable(
    el('agreement-table'),
    [['object_id', 'Source'], ['field', 'Field'], ['values', 'Answers']],
    rows,
    'No disagreements — either nothing has been inspected twice yet, or everyone agreed.',
  );

  renderTable(
    el('skipped-table'),
    [['object_id', 'Source'], ['inspectors', 'Inspectors', 'num'], ['times', 'Skips', 'num']],
    body.repeatedly_skipped.map((row) => {
      const code = document.createElement('code');
      code.textContent = row.object_id;
      return { ...row, object_id: code };
    }),
    'No source has been skipped by more than one inspector.',
  );
}

async function loadInspectors() {
  const body = await getJSON('/api/admin/inspectors');
  renderTable(
    el('inspectors-table'),
    [['signed_in', ''], ['name', 'Inspector'], ['role', 'Role'],
      ['recorded', 'Recorded', 'num'], ['skipped', 'Skipped', 'num'],
      ['holding', 'Holding now', 'num']],
    body.inspectors.map((row) => {
      const dot = document.createElement('span');
      dot.className = row.signed_in ? 'dot on' : 'dot';
      dot.title = row.signed_in ? 'signed in' : 'not signed in';
      return { ...row, signed_in: dot };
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
