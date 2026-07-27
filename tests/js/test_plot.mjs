// The client-side maths behind the readout box, run without a browser.
//
//     node tests/js/test_plot.mjs
//
// buildData and interpolateAt are what turn the float32 payload into the numbers
// an inspector reads off a dragged line, so they are worth checking directly.
// The DOM and uPlot parts of plot.js are covered by the manual pass in docs/contributing/manual-checks.md.

import { buildData, interpolateAt } from '../../vi/static/plot.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

/** Build a payload the way vi/spec.py serialize_plotspec does. */
function makePayload(arrays) {
  const total = arrays.reduce((sum, a) => sum + a.length, 0);
  const buffer = new ArrayBuffer(total * 4);
  const view = new Float32Array(buffer);
  const blocks = [];
  let offset = 0;
  for (const a of arrays) {
    view.set(a, offset);
    blocks.push({ offset: offset * 4, length: a.length });
    offset += a.length;
  }
  return { buffer, blocks };
}

const wave = Float32Array.from([4000, 4001, 4002, 4003, 4004]);
const flux = Float32Array.from([1, 2, 3, 4, 5]);
const sigma = Float32Array.from([0.1, NaN, NaN, 0.4, 0.5]);

// -- shared x grid ---------------------------------------------------------
{
  const { buffer, blocks } = makePayload([wave, flux, sigma]);
  const meta = {
    blocks,
    traces: [
      { label: 'flux', x_block: 0, y_block: 1, has_gaps: false },
      { label: 'sigma', x_block: 0, y_block: 2, has_gaps: true },
    ],
  };
  const data = buildData(meta, buffer);

  check('shared grid keeps the x array as-is', data.xs === data.traces[0].xs);
  check('clean series stays a typed array', data.series[0] instanceof Float32Array);
  check('gappy series becomes a plain array', Array.isArray(data.series[1]));
  check('NaN becomes null for uPlot gap logic', data.series[1][1] === null && data.series[1][2] === null);
  check('finite values survive the conversion', Math.abs(data.series[1][0] - 0.1) < 1e-6);
  check('zero-copy view addresses the right block', Math.abs(data.series[0][4] - 5) < 1e-6);
}

// -- interpolation, which is what a readout reports -------------------------
check('exact grid point', interpolateAt(wave, flux, 4002) === 3);
check('midpoint interpolates', Math.abs(interpolateAt(wave, flux, 4002.5) - 3.5) < 1e-6);
check('first sample', interpolateAt(wave, flux, 4000) === 1);
check('last sample', interpolateAt(wave, flux, 4004) === 5);
check('below range is NaN', Number.isNaN(interpolateAt(wave, flux, 3999)));
check('above range is NaN', Number.isNaN(interpolateAt(wave, flux, 4005)));
check('inside a gap is NaN', Number.isNaN(interpolateAt(wave, sigma, 4001.5)));
check('adjacent to a gap is NaN', Number.isNaN(interpolateAt(wave, sigma, 4000.5)));
check('clear of the gap interpolates', Math.abs(interpolateAt(wave, sigma, 4003.5) - 0.45) < 1e-6);

// A 7781-pixel DESI spectrum is the real size; binary search must not degrade.
{
  const n = 7781;
  const bigX = new Float32Array(n);
  const bigY = new Float32Array(n);
  for (let i = 0; i < n; i += 1) {
    bigX[i] = 3600 + i * 0.8;
    bigY[i] = i;
  }
  check('binary search finds a mid-array sample', interpolateAt(bigX, bigY, bigX[5000]) === 5000);
  const start = process.hrtime.bigint();
  for (let i = 0; i < 20000; i += 1) interpolateAt(bigX, bigY, 3600 + (i % n) * 0.8);
  const perCall = Number(process.hrtime.bigint() - start) / 20000 / 1e6;
  check(`20k lookups average ${perCall.toFixed(5)} ms each`, perCall < 0.01);
}

// -- traces on different grids ---------------------------------------------
{
  const coarse = Float32Array.from([4000, 4002, 4004]);
  const model = Float32Array.from([10, 30, 50]);
  const { buffer, blocks } = makePayload([wave, flux, coarse, model]);
  const meta = {
    blocks,
    traces: [
      { label: 'flux', x_block: 0, y_block: 1, has_gaps: false },
      { label: 'model', x_block: 2, y_block: 3, has_gaps: false },
    ],
  };
  const data = buildData(meta, buffer);
  check('union grid covers every sample', data.xs.length === 5);
  check('coarse trace is interpolated onto it', Math.abs(data.series[1][1] - 20) < 1e-6);
  check('fine trace is unchanged on it', Math.abs(data.series[0][1] - 2) < 1e-6);
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
