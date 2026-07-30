// The manager view's ordering and its one-line summaries.
//
//     node tests/js/test_admin.mjs
//
// Sorting a table of judgements is not the neutral operation it looks like: the
// column a manager most wants to order by is the recorded time, which the page
// shows as a locale string that sorts alphabetically. These checks pin what the
// ordering actually promises. The DOM half — clicking a header, the arrow, the
// sort surviving a revert — is covered by the browser pass in
// docs/contributing/manual-checks.md.

import { compareValues, describeDisagreement, sortRows, summariseForm } from '../../vi/static/admin.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

const order = (rows, column, direction) => sortRows(rows, column, direction).map((r) => r.id);

// -- the comparator --------------------------------------------------------

check('numbers order as numbers', compareValues(2, 10) < 0);
check('and not as their text', compareValues(2, 10) < 0 && compareValues(10, 2) > 0);
check('equal numbers tie', compareValues(3, 3) === 0);
check('negatives order below positives', compareValues(-5, 3) < 0);

// The case that makes the numeric branch necessary rather than decorative: the
// digit-aware *text* collator reads "0.9" and "0.15" as 0 then 9 versus 0 then
// 15, and calls 0.9 the smaller. A disagreement spread is exactly this shape —
// two redshifts 0.9 apart matter more than two 0.15 apart, not less.
check('floats order as floats, not as digit runs', compareValues(0.9, 0.15) > 0,
  `got ${compareValues(0.9, 0.15)}`);
check('and the text collator really would get that wrong',
  String(0.9).localeCompare(String(0.15), undefined, { numeric: true }) < 0);

check('text orders alphabetically', compareValues('ana', 'ben') < 0);

// An object id is often a long number in a string. Codepoint order would put
// "10" before "9"; a manager reading a target list will not expect that.
check('digits inside text order numerically', compareValues('obj9', 'obj10') < 0);
check('bare numeric strings too', compareValues('9', '10') < 0);

check('booleans order false before true', compareValues(false, true) < 0);

// -- absent values ---------------------------------------------------------
//
// A blank is not the smallest value, it is the absence of one. Sorting it to the
// top would bury the answers a manager is actually looking for, and it would do
// it at whichever end they looked.
{
  check('null sorts after a value', compareValues(null, 1) > 0);
  check('and after text', compareValues(null, 'a') > 0);
  check('empty string counts as absent', compareValues('', 'a') > 0);
  check('two absent values tie', compareValues(null, undefined) === 0);

  const rows = [
    { id: 'a', n: 3 },
    { id: 'b', n: null },
    { id: 'c', n: 1 },
  ];
  const column = { key: 'n' };
  check('ascending puts the blank last',
    order(rows, column, 'asc').join('') === 'cab', order(rows, column, 'asc').join(''));
  check('and descending puts it last as well, not first',
    order(rows, column, 'desc').join('') === 'acb', order(rows, column, 'desc').join(''));
}

// -- a column that sorts on something other than what it shows -------------
//
// This is the case the feature exists for. The cell reads "1/2/2026, 9:00:00 AM";
// ordering those strings puts December before February.
{
  const rows = [
    { id: 'dec', ts: '2025-12-31T23:00:00Z', shown: '12/31/2025, 11:00:00 PM' },
    { id: 'jan', ts: '2026-01-01T09:00:00Z', shown: '1/1/2026, 9:00:00 AM' },
    { id: 'feb', ts: '2026-02-02T09:00:00Z', shown: '2/2/2026, 9:00:00 AM' },
  ];
  const byShown = { key: 'shown' };
  const byRaw = { key: 'shown', sort: (row) => row.ts };

  check('sorting the rendered string really does get it wrong',
    order(rows, byShown, 'asc').join(',') !== 'dec,jan,feb',
    order(rows, byShown, 'asc').join(','));
  check('sorting the raw timestamp gets it right',
    order(rows, byRaw, 'asc').join(',') === 'dec,jan,feb',
    order(rows, byRaw, 'asc').join(','));
  check('and reverses exactly',
    order(rows, byRaw, 'desc').join(',') === 'feb,jan,dec');
}

// -- stability -------------------------------------------------------------
//
// The server sends results ordered by (object_id, user). Sorting by inspector
// must therefore still list each inspector's sources in order rather than
// scrambling them, which is what an unstable sort would do.
{
  const rows = [
    { id: '1', user: 'ana', object: 'A' },
    { id: '2', user: 'ben', object: 'B' },
    { id: '3', user: 'ana', object: 'C' },
    { id: '4', user: 'ben', object: 'D' },
    { id: '5', user: 'ana', object: 'E' },
  ];
  const column = { key: 'user' };
  check('rows the column cannot separate keep the order they arrived in',
    order(rows, column, 'asc').join('') === '13524', order(rows, column, 'asc').join(''));
  // Reversed, the *groups* reverse but the ties within one must not.
  check('and keep it when reversed, rather than mirroring',
    order(rows, column, 'desc').join('') === '24135', order(rows, column, 'desc').join(''));
}

// -- sortRows does not disturb its input -----------------------------------
{
  const rows = [{ id: 'b', n: 2 }, { id: 'a', n: 1 }];
  const before = rows.map((r) => r.id).join('');
  sortRows(rows, { key: 'n' }, 'asc');
  check('the caller\'s array is left alone', rows.map((r) => r.id).join('') === before);
  check('no column means no reordering',
    sortRows(rows, null, 'asc').map((r) => r.id).join('') === before);
}

// -- summaries -------------------------------------------------------------

check('an answer reads as field: value',
  summariseForm({ quality: 'good', z_vi: 2.35 }) === 'quality: good   z_vi: 2.35');
check('a missing answer is shown as a dash, not as "null"',
  summariseForm({ quality: null }) === 'quality: —');
check('an empty answer summarises to nothing', summariseForm({}) === '');
// `false` is an answer — a checkbox nobody ticked still means "no".
check('false is a value, not an absence', summariseForm({ flag: false }) === 'flag: false');

check('a disagreement lists who said what',
  describeDisagreement({ field: 'quality', values: { ana: 'good', ben: 'bad' } })
  === 'ana: good   vs   ben: bad');
check('a numeric one also says how far apart',
  describeDisagreement({ field: 'z', values: { ana: 2.35, ben: 1.81 }, spread: 0.54 })
  === 'ana: 2.35   vs   ben: 1.81   (0.54 apart)');
check('the gap is rounded for width, not for meaning',
  describeDisagreement({ field: 'z', values: { a: 1, b: 2 }, spread: 0.5400000000000001 })
    .endsWith('(0.54 apart)'));

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
