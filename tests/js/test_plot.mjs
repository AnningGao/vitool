// The client-side maths behind the readout box, run without a browser.
//
//     node tests/js/test_plot.mjs
//
// buildData and interpolateAt are what turn the float32 payload into the numbers
// an inspector reads off a dragged line, so they are worth checking directly.
// The DOM and uPlot parts of plot.js are covered by the manual pass in docs/contributing/manual-checks.md.

import { buildData, gridSizes, interpolateAt, xAxisVisible } from '../../vi/static/plot.js';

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

/** A panel as vi/spec.py serializes one, with the defaults filled in. */
function panel(traces, extra = {}) {
  return {
    row: 0, col: 0, height: 1, width: 1, title: '', xlabel: '', ylabel: '',
    xlim: null, ylim: null, share_x: null, share_y: null, traces, ...extra,
  };
}

// -- shared x grid ---------------------------------------------------------
{
  const { buffer, blocks } = makePayload([wave, flux, sigma]);
  const meta = {
    ncols: 1,
    blocks,
    panels: [panel([
      { label: 'flux', x_block: 0, y_block: 1, has_gaps: false },
      { label: 'sigma', x_block: 0, y_block: 2, has_gaps: true },
    ])],
  };
  const data = buildData(meta, buffer);
  const p = data.panels[0];

  check('shared grid keeps the x array as-is', p.xs === data.traces[0].xs);
  check('clean series stays a typed array', p.series[0] instanceof Float32Array);
  check('gappy series becomes a plain array', Array.isArray(p.series[1]));
  check('NaN becomes null for uPlot gap logic', p.series[1][1] === null && p.series[1][2] === null);
  check('finite values survive the conversion', Math.abs(p.series[1][0] - 0.1) < 1e-6);
  check('zero-copy view addresses the right block', Math.abs(p.series[0][4] - 5) < 1e-6);
}

// -- several panels --------------------------------------------------------
//
// The flat trace list is what a Readout resolves `trace=` against, so it has to
// span the whole figure however the panels are arranged.
{
  const resid = Float32Array.from([0, 0.5, -0.5, 0.2, 0]);
  const { buffer, blocks } = makePayload([wave, flux, resid]);
  const meta = {
    ncols: 1,
    blocks,
    panels: [
      panel([{ label: 'flux', x_block: 0, y_block: 1, has_gaps: false }],
        { row: 0, share_x: 0, ylabel: 'Flux' }),
      panel([{ label: 'resid', x_block: 0, y_block: 2, has_gaps: false }],
        { row: 1, share_x: 0, ylabel: 'Residual', height: 0.4 }),
    ],
  };
  const data = buildData(meta, buffer);

  check('one entry per panel', data.panels.length === 2);
  check('traces are flat across the figure', data.traces.length === 2);
  check('each trace remembers its panel',
    data.traces[0].panel === 0 && data.traces[1].panel === 1);
  check('a readout can find a trace in the second panel',
    data.traces.findIndex((t) => t.meta.label === 'resid') === 1);
  // The wavelength grid is one block however many panels draw against it, so
  // the second panel is a second *view* of the same bytes and not a copy.
  check('panels sharing a block are views of the same bytes',
    data.panels[0].xs.buffer === data.panels[1].xs.buffer
    && data.panels[0].xs.byteOffset === data.panels[1].xs.byteOffset);
  check('each panel gets only its own series',
    data.panels[0].series.length === 1 && data.panels[1].series.length === 1);
  check('the second panel plots its own values', Math.abs(data.panels[1].series[0][1] - 0.5) < 1e-6);
}

// -- which panels draw an x axis ------------------------------------------
//
// A panel hands its tick labels to the lowest panel it shares x with, which is
// what stops a three-high stack spending three axis rows on the same numbers.
{
  const stack = [
    { row: 0, col: 0, share_x: 0 },
    { row: 1, col: 0, share_x: 0 },
    { row: 2, col: 0, share_x: 0 },
  ];
  check('a shared stack shows one x axis, at the bottom',
    JSON.stringify(xAxisVisible(stack)) === JSON.stringify([false, false, true]));

  const gallery = [
    { row: 0, col: 0, share_x: null },
    { row: 0, col: 1, share_x: null },
    { row: 1, col: 0, share_x: null },
  ];
  check('unshared panels each keep their own x axis',
    xAxisVisible(gallery).every((v) => v === true));

  const columns = [
    { row: 0, col: 0, share_x: 0 },
    { row: 0, col: 1, share_x: 1 },
    { row: 1, col: 0, share_x: 0 },
    { row: 1, col: 1, share_x: 1 },
  ];
  check('sharing by column hides only the upper row',
    JSON.stringify(xAxisVisible(columns)) === JSON.stringify([false, false, true, true]));

  check('one panel keeps its axis', xAxisVisible([{ row: 0, col: 0, share_x: null }])[0] === true);
}

// -- splitting the height budget ------------------------------------------
{
  const stack = [
    panel([], { row: 0, share_x: 0, height: 3 }),
    panel([], { row: 1, share_x: 0, height: 1, xlabel: 'wavelength' }),
  ];
  const sizes = gridSizes(stack, 1, 900, 600);

  // The weight governs the *plot area*, not the canvas. uPlot's `height` is the
  // canvas — plot area plus the axes inside it — so weighting that instead would
  // make the bottom panel of a stack short by a whole axis row, and at a 3:1
  // ratio on a laptop it left a chart two pixels tall.
  check('a heavier row gets more plot area', sizes[0].plot > sizes[1].plot);
  check('the 3:1 weighting is honoured by the plot areas',
    Math.abs(sizes[0].plot / sizes[1].plot - 3) < 0.05,
    `got ${sizes[0].plot}/${sizes[1].plot}`);
  check('the canvas is the plot area plus the axis row it carries',
    sizes[1].height - sizes[1].plot > sizes[0].height - sizes[0].plot,
    `${sizes[0].height}-${sizes[0].plot} vs ${sizes[1].height}-${sizes[1].plot}`);

  // The property that matters: what the figure *occupies* — every canvas plus
  // the legend and caption rows uPlot draws outside them, plus the gap — must
  // fit the budget. Checking only the plot areas would pass even if the chrome
  // were never subtracted, and the form would be pushed off the screen.
  const occupied = sizes.reduce((total, s) => total + s.height + s.chrome, 0) + 10;
  check(`the whole figure fits its budget (occupies ${occupied} of 600)`, occupied <= 600);
  check('and does not waste it either', occupied > 600 - 8);
  check('one column, so both panels are the full width',
    sizes[0].width === 900 && sizes[1].width === 900);
  check('only the bottom panel pays for an axis row', sizes[0].axis === false && sizes[1].axis === true);

  // A budget too small to divide must not produce a chart of negative height:
  // an inspector with a short window should get a scrollbar, not nothing.
  const cramped = gridSizes(
    [panel([], { row: 0 }), panel([], { row: 1 }), panel([], { row: 2 })], 1, 900, 120,
  );
  check('every panel keeps a usable minimum plot area', cramped.every((s) => s.plot >= 80));
}

{
  const side = [panel([], { row: 0, col: 0, width: 2 }), panel([], { row: 0, col: 1, width: 1 })];
  const sizes = gridSizes(side, 2, 910, 600);
  check('columns split the width by weight, less the gap',
    sizes[0].width === 600 && sizes[1].width === 300,
    `got ${sizes[0].width} and ${sizes[1].width}`);
  check('side-by-side panels are the same height', sizes[0].height === sizes[1].height);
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

// A few thousand pixels is a realistic size; binary search must not degrade.
{
  const n = 8000;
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
    ncols: 1,
    blocks,
    panels: [panel([
      { label: 'flux', x_block: 0, y_block: 1, has_gaps: false },
      { label: 'model', x_block: 2, y_block: 3, has_gaps: false },
    ])],
  };
  const data = buildData(meta, buffer);
  const p = data.panels[0];
  check('union grid covers every sample', p.xs.length === 5);
  check('coarse trace is interpolated onto it', Math.abs(p.series[1][1] - 20) < 1e-6);
  check('fine trace is unchanged on it', Math.abs(p.series[0][1] - 2) < 1e-6);
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
