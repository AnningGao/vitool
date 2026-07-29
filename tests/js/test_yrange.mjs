// Outlier clipping for the y axis.
//
//     node tests/js/test_yrange.mjs
//
// The property that matters is the safety one: a feature resolved across the
// filter window is never pushed off the axis, however aggressive the clip. A
// one-pixel sky residual is exactly what should go.

import { SpectrumPlot, robustYRange, visibleIndexRange } from '../../vi/static/plot.js';

let failures = 0;
let checks = 0;

function check(name, condition, detail) {
  checks += 1;
  if (!condition) {
    failures += 1;
    console.error(`FAIL  ${name}${detail ? `\n      ${detail}` : ''}`);
  }
}

const OPTS = { percentile: 0.5, headroom: 0.5, window: 5 };

/** Flat continuum at 1.0 with mild noise, deterministic. */
function continuum(n, seed = 1) {
  const y = new Float64Array(n);
  let s = seed;
  for (let i = 0; i < n; i += 1) {
    s = (s * 1103515245 + 12345) % 2147483648;
    y[i] = 1 + ((s / 2147483648) - 0.5) * 0.2;
  }
  return y;
}

function gaussian(y, centre, width, amplitude) {
  const out = Float64Array.from(y);
  for (let i = 0; i < out.length; i += 1) {
    out[i] += amplitude * Math.exp(-0.5 * ((i - centre) / width) ** 2);
  }
  return out;
}

// -- a single-pixel sky residual is clipped away ---------------------------
{
  const y = continuum(2000);
  y[900] = 800;
  const r = robustYRange([y], 0, y.length - 1, OPTS);
  check('spike does not set the top of the axis', r.max < 50, `max = ${r.max}`);
  check('spike is counted as off-scale', r.clipped >= 1, `clipped = ${r.clipped}`);
  check('continuum still fits', r.max >= 1.05 && r.min <= 0.95, `[${r.min}, ${r.max}]`);
}

// -- a resolved emission line is never clipped -----------------------------
{
  const y = gaussian(continuum(2000), 900, 12, 40);
  const peak = Math.max(...y);
  const r = robustYRange([y], 0, y.length - 1, OPTS);
  check('broad line stays fully on screen', r.max >= peak - 1e-9, `max ${r.max} < peak ${peak}`);
  check('nothing reported off-scale', r.clipped === 0, `clipped = ${r.clipped}`);
}

// -- both at once: keep the line, drop the spike ---------------------------
{
  const y = gaussian(continuum(2000), 900, 12, 40);
  const peak = Math.max(...y);
  y[1500] = 5000;
  const r = robustYRange([y], 0, y.length - 1, OPTS);
  check('line survives alongside a spike', r.max >= peak - 1e-9, `max = ${r.max}, peak = ${peak}`);
  check('spike still excluded', r.max < 1000, `max = ${r.max}`);
  check('exactly the spike is off-scale', r.clipped === 1, `clipped = ${r.clipped}`);
}

// -- a two-pixel residual is still narrower than a 5-pixel filter ----------
{
  const y = continuum(2000);
  y[900] = 600;
  y[901] = 620;
  const r = robustYRange([y], 0, y.length - 1, OPTS);
  check('two-pixel residual is clipped', r.max < 50, `max = ${r.max}`);
}

// -- ... but a 5-pixel one is treated as real -----------------------------
{
  const y = continuum(2000);
  for (let i = 898; i <= 904; i += 1) y[i] = 600;
  const r = robustYRange([y], 0, y.length - 1, OPTS);
  check('feature as wide as the window is kept', r.max >= 600 - 1e-9, `max = ${r.max}`);
}

// -- clipping is symmetric --------------------------------------------------
{
  const y = continuum(2000);
  y[900] = -800;
  const r = robustYRange([y], 0, y.length - 1, OPTS);
  check('negative spike is clipped too', r.min > -50, `min = ${r.min}`);
}

// -- generous headroom disables it in practice -----------------------------
{
  const y = continuum(2000);
  y[900] = 4;
  const loose = robustYRange([y], 0, y.length - 1, { ...OPTS, headroom: 100 });
  check('large headroom keeps everything', loose.clipped === 0, `clipped = ${loose.clipped}`);
}

// -- only the visible window counts ----------------------------------------
{
  const y = continuum(2000);
  y[1500] = 900;
  const zoomed = robustYRange([y], 0, 999, OPTS);
  check('a spike outside the window is irrelevant', zoomed.clipped === 0);
  check('and does not inflate the range', zoomed.max < 3, `max = ${zoomed.max}`);
}

// -- gaps and multiple series ---------------------------------------------
{
  const flux = continuum(500);
  const sigma = new Array(500).fill(0.1);
  for (let i = 100; i < 120; i += 1) sigma[i] = null;
  const r = robustYRange([flux, sigma], 0, 499, OPTS);
  check('nulls are skipped, not read as zero', Number.isFinite(r.min) && Number.isFinite(r.max));
  check('both series are covered', r.min <= 0.1 && r.max >= 1.0, `[${r.min}, ${r.max}]`);
}

// -- degenerate inputs ------------------------------------------------------
{
  const tiny = robustYRange([[1, 2, 3]], 0, 2, OPTS);
  check('too few samples falls back safely', tiny.max > tiny.min);
  const flat = robustYRange([new Array(100).fill(5)], 0, 99, OPTS);
  check('a constant series does not collapse the axis', flat.max >= flat.min);
  const allNull = robustYRange([new Array(100).fill(null)], 0, 99, OPTS);
  check('an all-null series does not throw', Number.isFinite(allNull.min));
}

// -- cost, at a realistic array size ---------------------------------------
{
  const y = gaussian(continuum(8000), 3000, 20, 30);
  const start = process.hrtime.bigint();
  for (let i = 0; i < 200; i += 1) robustYRange([y, y], 0, 7999, OPTS);
  const per = Number(process.hrtime.bigint() - start) / 200 / 1e6;
  check(`two 8000-px series cost ${per.toFixed(2)} ms per zoom`, per < 20);
}

// -- the window uPlot is moving to, not the one it is still on ------------
//
// uPlot builds new scales in a pending object and commits them to u.scales only
// after every range callback has run. Reading u.scales.x inside the y callback
// therefore gave the *previous* window, so the clip lagged one interaction
// behind and a zoom followed by a reset did not return to where it started.
{
  const xs = Float64Array.from({ length: 1000 }, (_, i) => 3600 + i * 6.2);
  const plot = Object.create(SpectrumPlot.prototype);

  // The panel's uplot.scales.x is stale: it still holds the zoomed-in window.
  const panel = { xs, viewX: null, uplot: { scales: { x: { min: 5000, max: 5100 } } } };

  panel.viewX = [xs[0], xs[xs.length - 1]];
  const reset = plot._visibleIndices(panel);
  check('the pending full window wins over the stale zoomed one',
    reset[0] === 0 && reset[1] === xs.length - 1, `got [${reset}]`);

  panel.viewX = [5000, 5100];
  panel.uplot.scales.x = { min: xs[0], max: xs[xs.length - 1] };
  const zoomed = plot._visibleIndices(panel);
  check('and the pending zoomed window wins over the stale full one',
    zoomed[1] - zoomed[0] < 40, `got [${zoomed}] spanning ${zoomed[1] - zoomed[0]}`);

  // Round trip: zoom in, then back out, must land on the original window.
  panel.viewX = [xs[0], xs[xs.length - 1]];
  const back = plot._visibleIndices(panel);
  check('zoom then reset returns the identical window',
    back[0] === reset[0] && back[1] === reset[1], `${back} vs ${reset}`);

  panel.viewX = null;
  panel.uplot.scales.x = { min: 5000, max: 5100 };
  const fallback = plot._visibleIndices(panel);
  check('with nothing pending it falls back to u.scales', fallback[1] - fallback[0] < 40);
}

// -- and the y range that follows from it round-trips exactly --------------
{
  const y = continuum(2000);
  y[900] = 700;
  const full = robustYRange([y], 0, 1999, OPTS);
  const zoomed = robustYRange([y], 1200, 1600, OPTS);
  const backAgain = robustYRange([y], 0, 1999, OPTS);
  check('the same window always gives the same range',
    full.min === backAgain.min && full.max === backAgain.max);
  check('a spike-free window really is different', zoomed.max !== full.max);
}

// -- index window edges -----------------------------------------------------
{
  const xs = Float64Array.from([10, 20, 30, 40, 50]);
  check('exact bounds', JSON.stringify(visibleIndexRange(xs, 10, 50)) === '[0,4]');
  // [22,38] is covered by samples 20, 30 and 40 — one either side of the
  // window, and no further, so the clip sees exactly what is on screen.
  check('interior widens by one sample either side',
    JSON.stringify(visibleIndexRange(xs, 22, 38)) === '[1,3]',
    JSON.stringify(visibleIndexRange(xs, 22, 38)));
  check('a window past the data falls back to everything',
    JSON.stringify(visibleIndexRange(xs, 100, 200)) === '[0,4]');
}

console.log(`${checks - failures}/${checks} checks passed`);
process.exit(failures === 0 ? 0 : 1);
