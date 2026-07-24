// Runs tests/expr_cases.json through vi/static/expr.js.
//
//     node tests/js/test_expr.mjs
//
// Kept dependency-free and outside pytest deliberately: expr.js has to work in a
// browser, and the cheapest honest check is to run it in a JavaScript engine.

import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

import { ExprError, evaluate, formatValue, parse } from '../../vi/static/expr.js';

const here = dirname(fileURLToPath(import.meta.url));
const cases = JSON.parse(readFileSync(join(here, '..', 'expr_cases.json'), 'utf8'));

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

function close(a, b) {
  if (a === b) return true;
  return Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b));
}

for (const c of cases.valid) {
  let got;
  try {
    got = evaluate(parse(c.expr), c.x, c.y, c.z === undefined ? NaN : c.z);
  } catch (err) {
    check(`valid: ${c.expr}`, false, `threw ${err.message}`);
    continue;
  }
  check(`valid: ${c.expr}`, close(got, c.expect), `got ${got}, expected ${c.expect}`);
}

for (const source of cases.invalid) {
  let threw = false;
  try {
    parse(source);
  } catch (err) {
    threw = err instanceof ExprError;
  }
  check(`invalid: ${JSON.stringify(source)}`, threw, 'expected an ExprError');
}

for (const c of cases.format) {
  let got;
  try {
    got = formatValue(c.value, c.fmt);
  } catch (err) {
    check(`format: ${c.value} ${c.fmt}`, false, `threw ${err.message}`);
    continue;
  }
  check(`format: ${c.value} ${c.fmt}`, got === c.expect, `got '${got}', expected '${c.expect}'`);
}

for (const fmt of cases.bad_format) {
  let threw = false;
  try {
    formatValue(1.5, fmt);
  } catch (err) {
    threw = err instanceof ExprError;
  }
  check(`bad format: ${JSON.stringify(fmt)}`, threw, 'expected an ExprError');
}

// Non-finite readouts happen constantly in real data (ivar == 0 means an
// infinite uncertainty), so the formatter must render them rather than throw.
check('nan renders', formatValue(NaN, '.3f') === 'nan');
check('inf renders', formatValue(Infinity, '.3f') === 'inf');
check('-inf renders', formatValue(-Infinity, '.3f') === '-inf');

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
