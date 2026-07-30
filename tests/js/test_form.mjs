// The annotation form's pure logic, run without a DOM.
//
//     node tests/js/test_form.mjs
//
// The DOM-building half of form.js is covered by the manual pass in docs/contributing/manual-checks.md;
// what is worth machine-checking is the part that decides what gets recorded.

import { collectValues, boundFields, missingRequired, resolveShortcut } from '../../vi/static/form.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

// `required` is what /api/project sends for every field: true for a radio,
// false otherwise, unless the project says so itself.
const DEFINITION = [
  { name: 'quality', type: 'radio', options: ['good', 'uncertain', 'bad'], shortcut: ['1', '2', '3'], required: true },
  { name: 'line_id', type: 'radio', options: ['lya', 'civ'], shortcut: ['q', 'w'], required: true },
  { name: 'z_vi', type: 'number', source: 'group:qso', fmt: '.4f', shortcut: ['z'], required: false },
  { name: 'note', type: 'text', shortcut: [], required: false },
  { name: 'flagged', type: 'checkbox', shortcut: [], required: false },
];

/** Minimal stand-ins for the elements collectValues reads. */
function radio(selected) {
  return {
    querySelector: () => (selected == null ? null : { value: selected }),
  };
}

function elements({ quality = null, line_id = null, z = '', note = '', flagged = false } = {}) {
  return {
    quality: radio(quality),
    line_id: radio(line_id),
    z_vi: { value: z },
    note: { value: note },
    flagged: { checked: flagged },
  };
}

// -- reading values ---------------------------------------------------------
{
  const values = collectValues(DEFINITION, elements({
    quality: 'good', line_id: 'civ', z: '2.3558', note: 'nice', flagged: true,
  }));
  check('radio value read', values.quality === 'good');
  check('second radio read', values.line_id === 'civ');
  check('number parsed', values.z_vi === 2.3558);
  check('text read', values.note === 'nice');
  check('checkbox read', values.flagged === true);
}

// -- the empty-number distinction ------------------------------------------
{
  const values = collectValues(DEFINITION, elements({ z: '' }));
  // "not measured" and "measured as zero" are different answers; a redshift of
  // 0 is a real one, so an empty box must not become 0.
  check('empty number is null, not 0', values.z_vi === null);
  const zero = collectValues(DEFINITION, elements({ z: '0' }));
  check('an explicit zero is kept', zero.z_vi === 0);
  const negative = collectValues(DEFINITION, elements({ z: '-1.5' }));
  check('negative numbers parse', negative.z_vi === -1.5);
}

// -- unanswered fields ------------------------------------------------------
{
  const none = missingRequired(DEFINITION, collectValues(DEFINITION, elements()));
  check('both radios reported unanswered', none.join(',') === 'quality,line_id', none.join(','));

  const partial = collectValues(DEFINITION, elements({ quality: 'bad' }));
  check('one answered leaves the other', missingRequired(DEFINITION, partial).join(',') === 'line_id');

  const full = collectValues(DEFINITION, elements({ quality: 'bad', line_id: 'lya' }));
  check('nothing missing when both answered', missingRequired(DEFINITION, full).length === 0);
  // Free text and numbers are optional by default: an unmeasurable redshift is
  // a result, not an omission.
  check('an empty number is not "missing"', missingRequired(DEFINITION, full).length === 0);
}

// -- a project marking other field types required ---------------------------
//
// This is the predicate auto-advance waits on, so what counts as answered has
// to be exactly right: recording early is not recoverable by looking harder.
{
  const withRequired = DEFINITION.map(
    (f) => (f.name === 'z_vi' || f.name === 'note' ? { ...f, required: true } : f),
  );
  const answered = { quality: 'bad', line_id: 'lya' };

  const blank = collectValues(withRequired, elements(answered));
  check('a required number left empty is missing',
    missingRequired(withRequired, blank).includes('z_vi'));
  check('and so is required text left empty',
    missingRequired(withRequired, blank).includes('note'));

  // 0 is a measurement and false is a decision. Treating either as "unanswered"
  // would refuse to record a real answer.
  const zero = collectValues(withRequired, elements({ ...answered, z: '0', note: 'x' }));
  check('a required number answered zero is answered',
    missingRequired(withRequired, zero).length === 0,
    missingRequired(withRequired, zero).join(','));

  // Whitespace is not an answer; a note of three spaces is an empty note.
  const spaces = collectValues(withRequired, elements({ ...answered, z: '1', note: '   ' }));
  check('whitespace-only text is still missing',
    missingRequired(withRequired, spaces).join(',') === 'note',
    missingRequired(withRequired, spaces).join(','));

  const done = collectValues(withRequired, elements({ ...answered, z: '2.5', note: 'ok' }));
  check('everything filled leaves nothing missing',
    missingRequired(withRequired, done).length === 0);

  // A checkbox always carries a value, so it can never hold the form up. The
  // config refuses `required` on one for that reason; this pins the client half.
  const optional = DEFINITION.map((f) => (f.name === 'flagged' ? { ...f, required: true } : f));
  check('an unticked checkbox is an answer, not an absence',
    !missingRequired(optional, collectValues(optional, elements(answered))).includes('flagged'));
}

// -- shortcuts --------------------------------------------------------------
{
  check('first option', JSON.stringify(resolveShortcut(DEFINITION, '1')) === '{"field":"quality","value":"good"}');
  check('third option', resolveShortcut(DEFINITION, '3').value === 'bad');
  check('second field', resolveShortcut(DEFINITION, 'w').value === 'civ');
  check('non-radio focuses', resolveShortcut(DEFINITION, 'z').focus === true);
  check('unknown key ignored', resolveShortcut(DEFINITION, 'k') === null);
  check('empty shortcut list ignored', resolveShortcut(DEFINITION, '') === null);

  // vi/config.py rejects a shortcut colliding with a plot key, so these keys
  // must never resolve to a form action.
  for (const reserved of ['r', 'y', 'c', 'g', 'u', 's', 'b', '[', ']', 'Enter']) {
    check(`reserved key ${reserved} is not a form shortcut`, resolveShortcut(DEFINITION, reserved) === null);
  }
}

// -- bound fields -----------------------------------------------------------
{
  const bound = boundFields(DEFINITION);
  check('one bound field found', bound.length === 1 && bound[0].name === 'z_vi');
  check('its source is parsed as a marker id', bound[0].source.split(':', 2)[1] === 'qso');
  check('unbound fields are not included', !boundFields(DEFINITION.filter((f) => !f.source)).length);
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
