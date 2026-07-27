// The batch overview's summary line.
//
//     node tests/js/test_overview.mjs
//
// The table itself is DOM and is covered by the manual pass in docs/contributing/manual-checks.md; what
// is worth machine-checking is the counting, because a summary that disagrees
// with the rows beneath it is worse than no summary.

import {
  batchCounts, overviewCell, overviewColumns, summariseBatch,
} from '../../vi/static/app.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

const rows = (...statuses) => statuses.map((status, i) => ({ status, object_id: `o${i}` }));

// -- counting ---------------------------------------------------------------
{
  const counts = batchCounts(rows('inspected', 'inspected', 'skipped', 'pending', 'pending'));
  check('inspected counted', counts.inspected === 2);
  check('skipped counted', counts.skipped === 1);
  check('pending counted', counts.pending === 2);

  const empty = batchCounts([]);
  check('an empty batch counts zero of each',
    empty.inspected === 0 && empty.skipped === 0 && empty.pending === 0);
}

// -- the summary line -------------------------------------------------------
{
  check('all three states',
    summariseBatch(rows('inspected', 'skipped', 'pending')) === '1 inspected · 1 skipped · 1 to do',
    summariseBatch(rows('inspected', 'skipped', 'pending')));

  // Zeroes are left out rather than shown as "0 skipped", which reads as a
  // fact about the batch instead of the absence of one.
  check('a zero state is omitted',
    summariseBatch(rows('inspected', 'pending')) === '1 inspected · 1 to do',
    summariseBatch(rows('inspected', 'pending')));
  check('only pending', summariseBatch(rows('pending', 'pending')) === '2 to do');
  check('a finished batch', summariseBatch(rows('inspected', 'inspected')) === '2 inspected');
  check('nothing held', summariseBatch([]) === 'nothing in this batch');
}

// -- the order matches how the pane reads ----------------------------------
{
  const line = summariseBatch(rows('pending', 'skipped', 'inspected'));
  check('done first, still-to-do last',
    line.indexOf('inspected') < line.indexOf('skipped')
    && line.indexOf('skipped') < line.indexOf('to do'), line);
}

// -- columns: labels and values must line up -------------------------------
//
// The header row and the body cells were once built in two separate loops, so
// the numeric columns ended up with left-aligned headings over right-aligned
// numbers. Both now come from this one list.
{
  const columns = overviewColumns(['Z', 'SNR']);
  check('one column per field', columns.length === 6);
  check('labels in order',
    columns.map((c) => c.label).join(',') === '#,Source,Status,Z,SNR,Answer',
    columns.map((c) => c.label).join(','));

  // Every column whose values are numbers must carry the alignment class, and
  // every column whose values are text must not.
  const alignment = Object.fromEntries(columns.map((c) => [c.label, c.cls ?? null]));
  check('# is right-aligned', alignment['#'] === 'num');
  check('Z is right-aligned', alignment.Z === 'num');
  check('SNR is right-aligned', alignment.SNR === 'num');
  check('Source is not', alignment.Source === null);
  check('Status is not', alignment.Status === null);
  check('Answer is not', alignment.Answer === null);

  const row = {
    order_index: 4,
    object_id: '39627612208763765',
    status: 'inspected',
    meta: { Z: 3.0719283, SNR: 12.5 },
    form: { quality: 'good', z_vi: 2.4 },
  };
  const cells = columns.map((c) => overviewCell(c, row));
  check('one cell per column', cells.length === columns.length);
  check('position is 1-based', cells[0] === '5');
  check('source id verbatim', cells[1] === '39627612208763765');
  check('status as written', cells[2] === 'inspected');
  check('long floats are shortened', cells[3] === '3.0719', cells[3]);
  check('SNR from the right column', cells[4] === '12.5', cells[4]);
  check('answer summarised', cells[5] === 'quality: good  z_vi: 2.4', cells[5]);
}

// -- cells for the states that have no answer ------------------------------
{
  const columns = overviewColumns(['Z']);
  const pending = { order_index: 0, object_id: 'o', status: 'pending', meta: {}, form: null };
  const cells = columns.map((c) => overviewCell(c, pending));
  // "pending" is a word for the code, not for the inspector.
  check('pending reads as not inspected', cells[2] === 'not inspected');
  check('a missing catalog value is a dash', cells[3] === '—');
  check('no answer is blank, not "null"', cells[4] === '');
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
