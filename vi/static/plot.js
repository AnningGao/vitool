// uPlot setup, the draggable vertical-line plugin, and the readout box.
//
// Everything in this file is view state. Nothing here talks to the server: the
// PlotSpec and its float32 arrays arrive once per object and every subsequent
// gesture is arithmetic on data already in memory.
//
// A figure is a grid of panels, each its own uPlot instance. One idea keeps
// that from multiplying the complexity: a marker's position is a number in data
// space and a panel is only a window onto it. A marker holds one position (or
// one redshift) however many panels it is drawn in, so dragging it in any window
// and reading it back anywhere else give the same number.
//
// Vertical lines are DOM elements rather than canvas drawings, so dragging one
// moves a div and rewrites a few text nodes. No canvas redraw, no uPlot state
// change, no layout thrash.

import { compile, formatValue } from './expr.js';

const GRAB_RADIUS_PX = 6;
const TAG_ROWS = 4;
const TAG_ROW_HEIGHT = 15;

// What a panel costs beyond its plot area, split by who takes it out of what.
//
// uPlot's `height` is the *canvas*: the plot area plus whatever axes sit inside
// it. The legend and the title are rendered outside that again. So a panel's
// footprint is `height + LEGEND + CAPTION`, and its plot area is `height` less
// the axes — two different subtractions that are easy to conflate, and
// conflating them gives the bottom panel of a stack a two-pixel chart.
//
// The axis sizes are pinned rather than left to uPlot for the same reason the y
// axis always was: panels whose insets differ do not line up, and a marker line
// that is one line down a column has to be at the same pixel in every panel.
const LEGEND_PX = 30;
const CAPTION_PX = 22;
const XAXIS_PX = 32;
const XLABEL_PX = 30; // uPlot's own default labelSize, added when a label is set
const YAXIS_PX = 70;
// Explicit padding, because uPlot's automatic padding depends on which sides
// carry an axis — so a panel with hidden x ticks would otherwise be inset
// differently from the one below it, and their right edges would not agree.
const PAD_TOP_PX = 10;
const PAD_RIGHT_PX = 12;
const MIN_CHART_PX = 80;
const GAP_PX = 10;

// Assigned in order to groups that did not ask for a style, so several groups
// stay distinguishable even when their colours are alike.
const AUTO_STYLES = ['solid', 'dashed', 'dotted', 'dashdot'];

let figureSerial = 0;

/**
 * Paint a marker line in one of the four styles.
 *
 * The line is a 1-px div rather than a canvas drawing, so "dashed" has to be a
 * repeating gradient. That is the price of moving a line by a transform instead
 * of redrawing the chart.
 */
function applyLineStyle(el, color, style) {
  if (style === 'dashed') {
    el.style.background =
      `repeating-linear-gradient(to bottom, ${color} 0 7px, transparent 7px 13px)`;
  } else if (style === 'dotted') {
    el.style.background =
      `repeating-linear-gradient(to bottom, ${color} 0 2px, transparent 2px 6px)`;
  } else if (style === 'dashdot') {
    el.style.background =
      `repeating-linear-gradient(to bottom, ${color} 0 9px, transparent 9px 14px, `
      + `${color} 14px 16px, transparent 16px 21px)`;
  } else {
    el.style.background = color;
  }
}

/**
 * The style a group is drawn in: its own choice, or the next one in rotation.
 *
 * A lone group stays solid — dashes would only imply a distinction that is not
 * there. With several, style carries the distinction that colour alone may not.
 */
export function groupStyle(spec, index, groupCount) {
  if (spec.style) return spec.style;
  return groupCount > 1 ? AUTO_STYLES[index % AUTO_STYLES.length] : 'solid';
}

/** A short horizontal sample of a group's line style, for the group panel. */
export function styleSwatch(el, color, style) {
  if (style === 'solid') {
    el.style.background = color;
    return;
  }
  const vertical = {
    dashed: `repeating-linear-gradient(to right, ${color} 0 7px, transparent 7px 13px)`,
    dotted: `repeating-linear-gradient(to right, ${color} 0 2px, transparent 2px 6px)`,
    dashdot:
      `repeating-linear-gradient(to right, ${color} 0 9px, transparent 9px 14px, `
      + `${color} 14px 16px, transparent 16px 21px)`,
  };
  el.style.background = vertical[style] || color;
}

/** The redshift that puts a rest wavelength at an observed one. */
export function redshiftFor(observed, rest) {
  return observed / rest - 1;
}

/** Where a rest wavelength lands at a given redshift. */
export function observedAt(rest, z) {
  return rest * (1 + z);
}

/** Wrap a hex colour in an alpha channel; pass anything else through unchanged. */
function withAlpha(color, alpha) {
  if (alpha >= 1) return color;
  let hex = color.trim();
  if (hex[0] !== '#') return color;
  hex = hex.slice(1);
  if (hex.length === 3) hex = hex.split('').map((c) => c + c).join('');
  if (hex.length !== 6) return color;
  const r = parseInt(hex.slice(0, 2), 16);
  const g = parseInt(hex.slice(2, 4), 16);
  const b = parseInt(hex.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

/** Float32Array view over one serialized block. Zero copy, zero parsing. */
function blockView(buffer, block) {
  return new Float32Array(buffer, block.offset, block.length);
}

/** Copy a typed array into a plain array, turning NaN into null for uPlot's gap logic. */
function toNullable(values) {
  const out = new Array(values.length);
  for (let i = 0; i < values.length; i += 1) {
    const v = values[i];
    out[i] = Number.isNaN(v) ? null : v;
  }
  return out;
}

/** Index of the last sample at or before `target`, or -1 if `target` precedes the array. */
function lastAtOrBefore(xs, target) {
  let lo = 0;
  let hi = xs.length - 1;
  if (target < xs[0]) return -1;
  if (target >= xs[hi]) return hi;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (xs[mid] <= target) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}

/** Linear interpolation of a trace at an arbitrary x. NaN outside the range or across a gap. */
export function interpolateAt(xs, ys, target) {
  const i = lastAtOrBefore(xs, target);
  if (i < 0 || i >= xs.length) return NaN;
  if (i === xs.length - 1) return xs[i] === target ? ys[i] : NaN;
  const x0 = xs[i];
  const x1 = xs[i + 1];
  const y0 = ys[i];
  const y1 = ys[i + 1];
  if (Number.isNaN(y0) || Number.isNaN(y1)) return NaN;
  if (x1 === x0) return y0;
  return y0 + ((y1 - y0) * (target - x0)) / (x1 - x0);
}

/** Inclusive index range of the samples inside `[min, max]`, widened to cover the edges. */
export function visibleIndexRange(xs, min, max) {
  const first = Math.max(0, lastAtOrBefore(xs, min));
  const last = Math.min(xs.length - 1, lastAtOrBefore(xs, max) + 1);
  return last > first ? [first, last] : [0, xs.length - 1];
}

/**
 * A y range that ignores sky-subtraction spikes but never hides real structure.
 *
 * Badly subtracted sky lines leave spikes one or two pixels wide and tens to
 * hundreds of times the continuum. Scaling y to the raw extremes then flattens
 * the entire spectrum into the bottom row of pixels.
 *
 * The bound comes from a percentile of the visible samples, padded by a
 * fraction of that range — but it is never allowed to fall inside the extremes
 * of the *median-filtered* data. That is the whole idea: a sky residual is
 * narrower than the filter and vanishes from it, while any feature resolved
 * across `window` pixels survives and therefore stays on screen. Measured over
 * a sample of some 1500 survey spectra this shrank the worst y range by 10.5x
 * and the median one by 1.5x, while hiding a median-filtered feature in none.
 *
 * @returns {{min: number, max: number, clipped: number, total: number}}
 */
export function robustYRange(seriesList, i0, i1, opts) {
  const { percentile = 0.5, headroom = 0.5, window: win = 5 } = opts || {};
  const half = (win - 1) >> 1;

  const values = [];
  let smoothMin = Infinity;
  let smoothMax = -Infinity;
  const buf = new Float64Array(win);

  for (const ys of seriesList) {
    for (let i = i0; i <= i1; i += 1) {
      const v = ys[i];
      if (v == null || !Number.isFinite(v)) continue;
      values.push(v);

      let n = 0;
      for (let j = i - half; j <= i + half; j += 1) {
        if (j < i0 || j > i1) continue;
        const w = ys[j];
        if (w == null || !Number.isFinite(w)) continue;
        // insertion sort: win is 5 or so, and this runs per sample
        let k = n - 1;
        while (k >= 0 && buf[k] > w) {
          buf[k + 1] = buf[k];
          k -= 1;
        }
        buf[k + 1] = w;
        n += 1;
      }
      if (n === 0) continue;
      const med = n % 2 ? buf[(n - 1) >> 1] : (buf[n / 2 - 1] + buf[n / 2]) / 2;
      if (med < smoothMin) smoothMin = med;
      if (med > smoothMax) smoothMax = med;
    }
  }

  if (values.length < 8) return { min: 0, max: 1, clipped: 0, total: values.length };

  const sorted = Float64Array.from(values).sort();
  const dataMin = sorted[0];
  const dataMax = sorted[sorted.length - 1];
  const at = (p) => {
    const idx = Math.min(sorted.length - 1, Math.max(0, Math.round((p / 100) * (sorted.length - 1))));
    return sorted[idx];
  };
  const lo = at(percentile);
  const hi = at(100 - percentile);
  const span = hi - lo;

  let min = Math.max(dataMin, Math.min(lo - headroom * span, smoothMin));
  let max = Math.min(dataMax, Math.max(hi + headroom * span, smoothMax));
  if (!(max > min)) {
    min = dataMin;
    max = dataMax;
  }

  let clipped = 0;
  for (let i = 0; i < sorted.length; i += 1) {
    if (sorted[i] < min || sorted[i] > max) clipped += 1;
  }
  return { min, max, clipped, total: sorted.length };
}

/**
 * Which panels draw their own x axis.
 *
 * A panel whose x scale is shared with one *below it in the same column* hands
 * the tick labels down to that one, exactly as matplotlib's `sharex` does. The
 * saving is not cosmetic: an axis row is ~33 px that a three-panel stack would
 * otherwise spend twice over on numbers that are already on screen.
 */
export function xAxisVisible(panels) {
  return panels.map((panel, i) => {
    if (panel.share_x == null) return true;
    return !panels.some(
      (other, j) => j !== i
        && other.col === panel.col
        && other.row > panel.row
        && other.share_x === panel.share_x,
    );
  });
}

/**
 * Pixel box of every panel, from the grid weights.
 *
 * `totalHeight` is the budget for the whole figure. Everything that is not plot
 * area — legends, captions, axis rows, padding — comes off it first, and only
 * the remainder is divided by the row weights. So `height=0.4` means the *plot
 * area* is four tenths as tall, which is what a matplotlib `height_ratios` user
 * expects and what somebody comparing two panels is actually reading.
 *
 * Returns, per panel: `width` and `height` to hand uPlot (a canvas, axes
 * included), `plot` — the resulting plot area — and `chrome`, what the row adds
 * around the canvas. `height + chrome` is the panel's footprint on the page.
 */
export function gridSizes(panels, ncols, totalWidth, totalHeight, showAxis) {
  const axis = showAxis || xAxisVisible(panels);
  const nrows = panels.reduce((n, p) => Math.max(n, p.row + 1), 0);

  const colWeight = new Array(ncols).fill(1);
  const rowWeight = new Array(nrows).fill(1);
  const rowInside = new Array(nrows).fill(0);
  const rowOutside = new Array(nrows).fill(0);
  panels.forEach((panel, i) => {
    colWeight[panel.col] = panel.width;
    rowWeight[panel.row] = panel.height;
    // A row is as tall as its most decorated panel, so this is a row property
    // even though every part of it belongs to one panel.
    const inside = PAD_TOP_PX + (axis[i] ? XAXIS_PX + (panel.xlabel ? XLABEL_PX : 0) : 0);
    const outside = LEGEND_PX + (panel.title ? CAPTION_PX : 0);
    rowInside[panel.row] = Math.max(rowInside[panel.row], inside);
    rowOutside[panel.row] = Math.max(rowOutside[panel.row], outside);
  });

  const colTotal = colWeight.reduce((a, b) => a + b, 0);
  const rowTotal = rowWeight.reduce((a, b) => a + b, 0);
  const sum = (xs) => xs.reduce((a, b) => a + b, 0);
  const widthBudget = totalWidth - GAP_PX * (ncols - 1);
  const heightBudget = totalHeight
    - GAP_PX * (nrows - 1)
    - sum(rowInside)
    - sum(rowOutside);

  return panels.map((panel, i) => {
    const plot = Math.max(
      MIN_CHART_PX,
      Math.floor((heightBudget * rowWeight[panel.row]) / rowTotal),
    );
    return {
      width: Math.max(120, Math.floor((widthBudget * colWeight[panel.col]) / colTotal)),
      height: plot + rowInside[panel.row],
      plot,
      chrome: rowOutside[panel.row],
      axis: axis[i],
    };
  });
}

/**
 * Build each panel's uPlot data array from the serialized traces.
 *
 * uPlot has a single x axis shared by every series *of one chart*. When all of a
 * panel's traces were drawn against the same array — the usual case, and the one
 * the block deduplication makes visible — that array is used directly and every
 * sample is exact. When they differ (say a best-fit model on a coarser grid) the
 * traces are interpolated onto the union of their x values, which is the only
 * way to show them on one chart.
 *
 * `traces` is returned flat, in serialization order, because a Readout names a
 * trace by label wherever in the figure that trace happens to be drawn.
 */
export function buildData(meta, buffer) {
  const traces = [];
  const panels = meta.panels.map((panelMeta, panelIndex) => {
    const local = panelMeta.traces.map((t) => {
      const entry = {
        meta: t,
        panel: panelIndex,
        xs: blockView(buffer, meta.blocks[t.x_block]),
        ys: blockView(buffer, meta.blocks[t.y_block]),
      };
      traces.push(entry);
      return entry;
    });

    const shared = local.every((t) => t.meta.x_block === local[0].meta.x_block);
    if (shared) {
      return {
        xs: local[0].xs,
        series: local.map((t) => (t.meta.has_gaps ? toNullable(t.ys) : t.ys)),
        traces: local,
      };
    }

    const merged = Array.from(new Set(local.flatMap((t) => Array.from(t.xs)))).sort((a, b) => a - b);
    const xs = Float64Array.from(merged);
    const series = local.map((t) => {
      const out = new Array(xs.length);
      for (let i = 0; i < xs.length; i += 1) {
        const v = interpolateAt(t.xs, t.ys, xs[i]);
        out[i] = Number.isNaN(v) ? null : v;
      }
      return out;
    });
    return { xs, series, traces: local };
  });

  return { panels, traces };
}

export class SpectrumPlot {
  /**
   * @param {HTMLElement} plotEl      container the figure is drawn into
   * @param {HTMLElement} readoutEl   container the readout box is built in
   */
  constructor(plotEl, readoutEl, plotOptions) {
    this.plotEl = plotEl;
    this.readoutEl = readoutEl;
    this.panels = [];
    this.gridEl = null;
    this.titleEl = null;
    this.vlines = [];
    this.groups = [];
    this.selected = null;
    this.dragging = null;
    this.data = null;
    this.meta = null;
    this.syncing = false;
    figureSerial += 1;
    this.syncKey = `vi-fig-${figureSerial}`;

    const options = plotOptions || {};
    this.clipOutliers = options.clip_outliers !== false;
    this.clipOptions = {
      percentile: options.clip_percentile ?? 0.5,
      headroom: options.clip_headroom ?? 0.5,
      window: options.clip_window ?? 5,
    };
    this.clipInfo = { clipped: 0, total: 0 };

    this._onPointerMove = this._onPointerMove.bind(this);
    this._onPointerUp = this._onPointerUp.bind(this);
    this._onPointerDown = this._onPointerDown.bind(this);
    this._onMouseDownCapture = this._onMouseDownCapture.bind(this);
    this._onDoubleClick = this._onDoubleClick.bind(this);
    this._onResize = this._onResize.bind(this);

    this.plotEl.addEventListener('pointerdown', this._onPointerDown, true);
    this.plotEl.addEventListener('mousedown', this._onMouseDownCapture, true);
    this.plotEl.addEventListener('dblclick', this._onDoubleClick, true);
    window.addEventListener('resize', this._onResize);
  }

  /** Replace the figure with a new object's plot. */
  render(meta, buffer) {
    this.destroyChart();
    this.data = buildData(meta, buffer);
    this.meta = meta;

    if (meta.title) {
      this.titleEl = document.createElement('div');
      this.titleEl.className = 'vi-figure-title';
      this.titleEl.textContent = meta.title;
      this.plotEl.appendChild(this.titleEl);
    }

    this.gridEl = document.createElement('div');
    this.gridEl.className = 'vi-grid';
    this.gridEl.style.gridTemplateColumns = this._columnTemplate(meta);
    this.plotEl.appendChild(this.gridEl);

    const sizes = gridSizes(meta.panels, meta.ncols, this._availableWidth(), this._availableHeight());
    this.panels = meta.panels.map((panelMeta, i) => this._buildPanel(panelMeta, i, sizes[i]));

    this.buildVLines(meta.vlines || []);
    this.buildGroups(meta.groups || []);
    this.buildReadoutBox();
    this.positionAll();
    this.updateReadouts();
    this._recomputeClipInfo();
  }

  _columnTemplate(meta) {
    const weights = new Array(meta.ncols).fill(1);
    for (const panel of meta.panels) weights[panel.col] = panel.width;
    return weights.map((w) => `${w}fr`).join(' ');
  }

  /** One panel: its wrapper cell, its uPlot instance and its view state. */
  _buildPanel(panelMeta, index, size) {
    const cell = document.createElement('div');
    cell.className = 'vi-panel';
    cell.style.gridRow = String(panelMeta.row + 1);
    cell.style.gridColumn = String(panelMeta.col + 1);
    this.gridEl.appendChild(cell);

    const { xs, series, traces } = this.data.panels[index];
    const xmin = panelMeta.xlim ? panelMeta.xlim[0] : xs[0];
    const xmax = panelMeta.xlim ? panelMeta.xlim[1] : xs[xs.length - 1];

    const panel = {
      index,
      meta: panelMeta,
      cell,
      uplot: null,
      xs,
      series,
      initialX: [xmin, xmax],
      viewX: null,
      yLock: null,
      clipInfo: { clipped: 0, total: 0 },
    };

    const opts = {
      title: panelMeta.title || undefined,
      width: size.width,
      height: size.height,
      legend: { live: false },
      cursor: {
        drag: { x: true, y: false, setScale: true },
        y: false,
        // Only panels that move together should share a crosshair; in a gallery
        // the same pixel is a different wavelength in every cell.
        ...(panelMeta.share_x == null ? {} : { sync: { key: `${this.syncKey}-x${panelMeta.share_x}` } }),
      },
      scales: {
        x: {
          time: false,
          // uPlot builds the new scales in a pending object and only commits
          // them to u.scales after every range callback has run, so by the time
          // it asks the y scale for its range, u.scales.x still holds the
          // *previous* window. The x callback runs first and receives the new
          // one, so this is where the visible window is captured. Reading
          // u.scales.x in _yRange instead left the clip a zoom behind, and a
          // zoom followed by a reset did not return to where it started.
          range: (u, min, max) => {
            panel.viewX = [min, max];
            return [min, max];
          },
        },
        y: panelMeta.ylim
          ? { range: () => [panelMeta.ylim[0], panelMeta.ylim[1]] }
          : { range: (u, dataMin, dataMax) => this._yRange(panel, dataMin, dataMax) },
      },
      // Sizes are pinned, not measured, so every panel is inset identically and
      // the plot areas share their left and right edges exactly. These must
      // stay in step with the constants gridSizes budgets with.
      padding: [PAD_TOP_PX, PAD_RIGHT_PX, 0, 0],
      axes: [
        {
          label: size.axis ? panelMeta.xlabel || undefined : undefined,
          labelSize: XLABEL_PX,
          size: XAXIS_PX,
          show: size.axis,
        },
        { label: panelMeta.ylabel || undefined, size: YAXIS_PX },
      ],
      series: [
        {},
        ...traces.map((t) => this._seriesOpts(t.meta)),
      ],
      hooks: {
        setScale: [(u, key) => this._afterScale(panel, key)],
        setSize: [() => this._afterViewChange()],
      },
    };

    panel.uplot = new uPlot(opts, [xs, ...series], cell);
    // xlim is applied after construction rather than as a range callback, so
    // that drag-zoom is free to move the scale afterwards.
    panel.uplot.setScale('x', { min: xmin, max: xmax });
    return panel;
  }

  _seriesOpts(traceMeta) {
    const stroke = withAlpha(traceMeta.color, traceMeta.alpha);
    const opts = {
      label: traceMeta.label,
      stroke,
      width: traceMeta.width,
      spanGaps: false,
      points: { show: false },
    };
    if (traceMeta.kind === 'step') {
      opts.paths = uPlot.paths.stepped({ align: 1 });
    } else if (traceMeta.kind === 'scatter') {
      opts.paths = () => null;
      opts.points = { show: true, size: 3, stroke, fill: stroke };
    }
    return opts;
  }

  /** Panels that move together with this one, itself included. */
  _shareGroup(panel, key) {
    const id = panel.meta[key];
    if (id == null) return [panel];
    return this.panels.filter((p) => p.meta[key] === id);
  }

  /**
   * Push a panel's new x window onto every panel sharing that scale.
   *
   * Guarded against re-entry rather than against equality alone: setScale on a
   * peer fires this hook again, and without the flag two shared panels would
   * bounce the same range between them.
   */
  _afterScale(panel, key) {
    if (!this.syncing && key === 'x' && panel.meta.share_x != null) {
      const { min, max } = panel.uplot.scales.x;
      this.syncing = true;
      try {
        for (const peer of this._shareGroup(panel, 'share_x')) {
          if (peer === panel) continue;
          const scale = peer.uplot.scales.x;
          if (scale.min === min && scale.max === max) continue;
          peer.uplot.setScale('x', { min, max });
        }
      } finally {
        this.syncing = false;
      }
    }
    this._afterViewChange();
  }

  /**
   * The y range for one panel.
   *
   * Panels that share y are ranged over the union of their samples, so they
   * agree by construction rather than by one pushing its answer onto the other.
   */
  _yRange(panel, dataMin, dataMax) {
    if (panel.yLock) return panel.yLock;
    if (dataMin == null || dataMax == null) return [0, 1];
    if (!this.clipOutliers || !this.data) {
      panel.clipInfo = { clipped: 0, total: 0 };
      return uPlot.rangeNum(dataMin, dataMax, 0.1, true);
    }
    const peers = this._shareGroup(panel, 'share_y');
    let clipped = 0;
    let total = 0;
    let min = Infinity;
    let max = -Infinity;
    for (const peer of peers) {
      const [i0, i1] = this._visibleIndices(peer);
      const range = robustYRange(peer.series, i0, i1, this.clipOptions);
      clipped += range.clipped;
      total += range.total;
      min = Math.min(min, range.min);
      max = Math.max(max, range.max);
    }
    panel.clipInfo = { clipped, total };
    return uPlot.rangeNum(min, max, 0.1, true);
  }

  /** Index range of the samples inside the window a panel is currently applying. */
  _visibleIndices(panel) {
    const xs = panel.xs;
    // viewX is the range uPlot is moving to; u.scales.x is where it still is.
    const [min, max] = panel.viewX ?? [panel.uplot?.scales.x?.min, panel.uplot?.scales.x?.max];
    if (min == null || max == null) return [0, xs.length - 1];
    return visibleIndexRange(xs, min, max);
  }

  /** Off-scale samples across the whole figure, for the header count. */
  _recomputeClipInfo() {
    let clipped = 0;
    let total = 0;
    for (const panel of this.panels) {
      clipped += panel.clipInfo.clipped;
      total += panel.clipInfo.total;
    }
    this.clipInfo = { clipped, total };
  }

  /**
   * Turn outlier clipping on or off for the whole figure. Returns the new state.
   *
   * Pure view state: the clipped samples are still drawn and still under the
   * cursor, only the axis range ignores them.
   */
  toggleClip() {
    this.clipOutliers = !this.clipOutliers;
    for (const panel of this.panels) {
      panel.yLock = null;
      panel.uplot.redraw();
    }
    this._recomputeClipInfo();
    return this.clipOutliers;
  }

  /** Freeze or release every panel's y range. Returns the new lock state. */
  toggleYLock() {
    // A panel with an explicit ylim is already pinned; if every panel is, there
    // is nothing for a lock to do and reporting one would be a lie.
    const lockable = this.panels.filter((panel) => !panel.meta.ylim);
    if (!lockable.length) return false;
    const locking = !lockable.some((panel) => panel.yLock);
    for (const panel of lockable) {
      const scale = panel.uplot.scales.y;
      panel.yLock = locking ? [scale.min, scale.max] : null;
    }
    for (const panel of this.panels) panel.uplot.redraw();
    return locking;
  }

  /** Return every panel to its initial x range. */
  resetZoom() {
    for (const panel of this.panels) {
      panel.uplot.setScale('x', { min: panel.initialX[0], max: panel.initialX[1] });
    }
  }

  // -- vertical lines ----------------------------------------------------

  /**
   * Stagger label rows by position along the axis, not by declaration order:
   * neighbouring lines are the ones whose labels collide, and Ly-alpha and N V
   * sit a few pixels apart however the plotter happens to list them. Rows are
   * counted per panel, since only labels in the same panel can overlap.
   */
  _tagRows(entries) {
    const byPanel = new Map();
    for (const entry of entries) {
      if (!byPanel.has(entry.panel)) byPanel.set(entry.panel, []);
      byPanel.get(entry.panel).push(entry);
    }
    const rows = new Map();
    for (const group of byPanel.values()) {
      group
        .slice()
        .sort((a, b) => a.x - b.x)
        .forEach((entry, rank) => rows.set(entry.key, rank % TAG_ROWS));
    }
    return rows;
  }

  /**
   * One line element per panel the marker is drawn in.
   *
   * The label goes on the first of them only — the panels are in row-major
   * order, so that is the topmost — because repeating it down a shared-x column
   * labels the same wavelength three times.
   */
  _lineElements(panelIndices, { color, style, draggable, title, label, tagRow }) {
    return panelIndices.map((panelIndex, position) => {
      const panel = this.panels[panelIndex];
      const el = document.createElement('div');
      el.className = 'vi-vline' + (draggable ? ' vi-vline-draggable' : '');
      el.title = title;
      applyLineStyle(el, color, style);
      panel.uplot.over.appendChild(el);

      let tag = null;
      if (position === 0 && label) {
        tag = document.createElement('div');
        tag.className = 'vi-vline-tag';
        tag.style.color = color;
        tag.style.top = `${2 + (tagRow || 0) * TAG_ROW_HEIGHT}px`;
        tag.textContent = label;
        el.appendChild(tag);
      }
      return { panel: panelIndex, el, tag };
    });
  }

  buildVLines(specs) {
    const rows = this._tagRows(
      specs.map((spec, i) => ({ key: i, panel: spec.panels[0], x: spec.x })),
    );

    this.vlines = specs.map((spec, i) => ({
      spec,
      x: spec.x,
      readouts: this._compileReadouts(spec.readout),
      els: this._lineElements(spec.panels, {
        color: spec.color,
        style: 'solid',
        draggable: spec.draggable,
        title: spec.label || spec.id,
        label: spec.label || spec.id,
        tagRow: rows.get(i),
      }),
    }));
    const firstDraggable = this.vlines.find((v) => v.spec.draggable);
    this.select(firstDraggable || null);
  }

  _compileReadouts(specs) {
    return (specs || []).map((r) => ({
      ...r,
      fn: r.expr ? compile(r.expr) : null,
      traceIndex: r.trace ? this.data.traces.findIndex((t) => t.meta.label === r.trace) : -1,
    }));
  }

  /**
   * Build the redshift-locked line groups.
   *
   * A group holds one redshift and a list of rest wavelengths. Its lines are
   * derived, never stored: every position is `rest * (1 + z)`, so the whole set
   * moves the instant `z` changes and can never drift out of step — including
   * when its members are drawn in different panels, which is what makes a
   * gallery of per-transition zooms answer one question at a time.
   */
  buildGroups(specs) {
    this.groups = specs.map((spec, gi) => {
      const style = groupStyle(spec, gi, specs.length);
      const rows = this._tagRows(
        spec.lines.map((line, i) => ({ key: i, panel: line.panels[0], x: line.rest })),
      );

      const lines = spec.lines.map((line, li) => ({
        rest: line.rest,
        label: line.label,
        els: this._lineElements(line.panels, {
          color: spec.color,
          style,
          draggable: spec.draggable,
          title: `${spec.label} — ${line.label}`,
          label: line.label,
          tagRow: rows.get(li),
        }),
      }));

      const anchorIndex = spec.anchor
        ? Math.max(0, lines.findIndex((line) => line.label === spec.anchor))
        : 0;
      return {
        spec,
        style,
        lines,
        anchorIndex,
        z: spec.z,
        visible: true,
        readouts: this._compileReadouts(spec.readout),
      };
    });

    if (!this.selected) {
      const firstDraggable = this.groups.find((g) => g.spec.draggable);
      this.select(firstDraggable || null);
    }
  }

  /** Move a whole group so that one of its lines sits at an observed wavelength. */
  setGroupZ(group, z) {
    group.z = Math.max(-0.999, z);
    this.positionGroup(group);
    this.updateReadouts(group);
    if (this.onLineMove) this.onLineMove(group);
  }

  /** Place one line element, or hide it when its panel's window excludes it. */
  _placeLine(instance, x) {
    const panel = this.panels[instance.panel];
    const u = panel.uplot;
    const { min, max } = u.scales.x;
    if (x < min || x > max) {
      instance.el.style.display = 'none';
      return false;
    }
    const pos = u.valToPos(x, 'x');
    instance.el.style.display = '';
    instance.el.style.transform = `translateX(${Math.round(pos)}px)`;
    if (instance.tag) {
      instance.tag.classList.toggle('vi-vline-tag-left', pos > u.over.clientWidth - 70);
    }
    return true;
  }

  positionGroup(group) {
    let anyVisible = false;
    for (const line of group.lines) {
      const x = observedAt(line.rest, group.z);
      for (const instance of line.els) {
        if (!group.visible) {
          instance.el.style.display = 'none';
          continue;
        }
        if (this._placeLine(instance, x)) anyVisible = true;
      }
    }
    if (group.box) group.box.style.display = anyVisible ? '' : 'none';
  }

  /** Show or hide a group without losing its redshift. */
  setGroupVisible(group, visible) {
    group.visible = visible;
    if (!visible && this.selected === group) this.select(null);
    this.positionGroup(group);
  }

  /** Every line element of a marker, across every panel it is drawn in. */
  _elementsOf(marker) {
    if (marker.lines) return marker.lines.flatMap((line) => line.els);
    return marker.els;
  }

  select(marker) {
    this.selected = marker || null;
    for (const m of this.markers()) {
      const on = m === this.selected;
      for (const instance of this._elementsOf(m)) {
        instance.el.classList.toggle('vi-vline-selected', on);
      }
    }
    if (this.onSelectionChange) this.onSelectionChange(this.selected);
  }

  /** Every marker the inspector can act on, groups included. */
  markers() {
    return [...this.vlines, ...this.groups];
  }

  _afterViewChange() {
    this.positionAll();
    // Zooming changes which samples are visible, so the clipped count changes
    // with it and the status line has to follow.
    this._recomputeClipInfo();
    if (this.onViewChange) this.onViewChange();
  }

  positionAll() {
    if (!this.panels.length) return;
    for (const v of this.vlines) {
      let anyVisible = false;
      for (const instance of v.els) {
        // A line outside a panel's visible range cannot be seen or dragged
        // there, so its readouts would be numbers about a position nobody can
        // point at — but only if no panel shows it at all.
        if (this._placeLine(instance, v.x)) anyVisible = true;
      }
      if (v.box) v.box.style.display = anyVisible ? '' : 'none';
    }
    for (const g of this.groups) this.positionGroup(g);
  }

  /**
   * Move one line to a data-space position, clamped to the window it was
   * dragged in. The other panels showing it follow, each on its own scale.
   */
  moveTo(vline, x, panel) {
    const { min, max } = (panel || this.panels[vline.els[0].panel]).uplot.scales.x;
    vline.x = Math.min(max, Math.max(min, x));
    for (const instance of vline.els) this._placeLine(instance, vline.x);
    this.updateReadouts(vline);
    if (this.onLineMove) this.onLineMove(vline);
  }

  // -- readout box -------------------------------------------------------

  buildReadoutBox() {
    this.readoutEl.textContent = '';
    for (const v of this.markers()) {
      if (!v.readouts.length) continue;
      const box = document.createElement('div');
      box.className = 'vi-readout';
      if (v.lines) box.classList.add(`vi-readout-${v.style}`);

      const head = document.createElement('span');
      head.className = 'vi-readout-name';
      head.style.color = v.spec.color;
      head.textContent = v.spec.label || v.spec.id;
      box.appendChild(head);

      v.box = box;
      v.cells = v.readouts.map((r) => {
        const cell = document.createElement('span');
        cell.className = 'vi-readout-cell';
        const label = document.createElement('span');
        label.className = 'vi-readout-label';
        label.textContent = r.label;
        const value = document.createElement('span');
        value.className = 'vi-readout-value';
        cell.append(label, value);
        box.appendChild(cell);
        return value;
      });
      this.readoutEl.appendChild(box);
    }
  }

  /**
   * Bindings a readout sees: the marker position as `x`, the named trace there
   * as `y`, and for a group its shared redshift as `z`. A group's `x` is its
   * anchor line, so the value does not depend on which line was grabbed — or on
   * which panel that line happens to be drawn in.
   */
  _bindings(marker) {
    if (marker.lines) {
      const anchor = marker.lines[marker.anchorIndex];
      return { x: observedAt(anchor.rest, marker.z), z: marker.z };
    }
    return { x: marker.x, z: NaN };
  }

  updateReadouts(only) {
    for (const v of this.markers()) {
      if (only && v !== only) continue;
      if (!v.cells) continue;
      const { x, z } = this._bindings(v);
      for (let i = 0; i < v.readouts.length; i += 1) {
        const r = v.readouts[i];
        let y = NaN;
        if (r.traceIndex >= 0) {
          const t = this.data.traces[r.traceIndex];
          y = interpolateAt(t.xs, t.ys, x);
        }
        const value = r.fn ? r.fn(x, y, z) : y;
        v.cells[i].textContent = formatValue(value, r.fmt);
      }
    }
  }

  /** Live state of every marker, keyed by id. Form binding reads this. */
  markerState() {
    const state = {};
    for (const v of this.vlines) state[v.spec.id] = { x: v.x };
    for (const g of this.groups) {
      state[g.spec.id] = { z: g.z, x: this._bindings(g).x };
    }
    return state;
  }

  /** The value a form field bound to `vline:<id>` or `group:<id>` would take. */
  boundValue(markerId) {
    const marker = this.markers().find((m) => m.spec.id === markerId);
    if (!marker) return null;
    const r = marker.readouts.find((readout) => readout.fn);
    if (!r) return null;
    const { x, z } = this._bindings(marker);
    let y = NaN;
    if (r.traceIndex >= 0) {
      const t = this.data.traces[r.traceIndex];
      y = interpolateAt(t.xs, t.ys, x);
    }
    return r.fn(x, y, z);
  }

  // -- pointer handling --------------------------------------------------

  /** The panel whose plot area contains a point, or null between them. */
  _panelAt(clientX, clientY) {
    for (const panel of this.panels) {
      const rect = panel.uplot.over.getBoundingClientRect();
      if (clientX >= rect.left && clientX <= rect.right
        && clientY >= rect.top && clientY <= rect.bottom) return panel;
    }
    return null;
  }

  /**
   * Nearest grabbable marker within the grab radius of a point, considering only
   * lines drawn in the panel under the pointer.
   *
   * The panel's own scale does the pixel conversion. With a shared x that is the
   * same answer everywhere; without one it is the only correct answer, since the
   * same pixel is a different wavelength in each cell.
   */
  _hitTest(clientX, clientY) {
    const panel = this._panelAt(clientX, clientY);
    if (!panel) return null;
    const rect = panel.uplot.over.getBoundingClientRect();
    const px = clientX - rect.left;
    const at = (x) => Math.abs(panel.uplot.valToPos(x, 'x') - px);
    let best = null;
    let bestDist = GRAB_RADIUS_PX;

    for (const v of this.vlines) {
      if (!v.spec.draggable) continue;
      const instance = v.els.find((e) => e.panel === panel.index);
      if (!instance || instance.el.style.display === 'none') continue;
      const dist = at(v.x);
      if (dist <= bestDist) {
        best = { marker: v, rest: null, panel };
        bestDist = dist;
      }
    }
    for (const g of this.groups) {
      if (!g.spec.draggable || !g.visible) continue;
      for (const line of g.lines) {
        const instance = line.els.find((e) => e.panel === panel.index);
        if (!instance || instance.el.style.display === 'none') continue;
        const dist = at(observedAt(line.rest, g.z));
        if (dist <= bestDist) {
          // Remember which line was grabbed: the redshift is solved from that
          // line's rest wavelength, so grabbing C IV and grabbing Ly-alpha put
          // the group in different places for the same pointer position.
          best = { marker: g, rest: line.rest, panel };
          bestDist = dist;
        }
      }
    }
    return best;
  }

  _onPointerDown(event) {
    if (event.button !== 0) return;
    const hit = this._hitTest(event.clientX, event.clientY);
    if (!hit) return;
    // Claim the gesture before uPlot can read it as the start of a zoom drag.
    event.stopPropagation();
    event.preventDefault();
    this.dragging = hit;
    this.select(hit.marker);
    document.body.classList.add('vi-dragging');
    window.addEventListener('pointermove', this._onPointerMove);
    window.addEventListener('pointerup', this._onPointerUp);
  }

  // pointerdown's stopPropagation does not suppress the mousedown that follows,
  // and mousedown is what uPlot listens to.
  _onMouseDownCapture(event) {
    if (this.dragging) {
      event.stopPropagation();
      event.preventDefault();
    }
  }

  // uPlot's own double-click resets x to the *data* range, which is not the
  // initial view whenever a PlotSpec sets xlim — a wavelength grid commonly
  // runs past it. Taking the gesture ourselves makes double-click and `r`
  // do the same thing, so a zoom and its undo agree.
  _onDoubleClick(event) {
    if (!this.panels.length) return;
    event.stopPropagation();
    event.preventDefault();
    this.resetZoom();
  }

  _onPointerMove(event) {
    if (!this.dragging) return;
    // The panel the drag started in keeps the gesture even once the pointer
    // leaves it, so a line does not jump scales mid-drag.
    const { marker, rest, panel } = this.dragging;
    const rect = panel.uplot.over.getBoundingClientRect();
    const x = panel.uplot.posToVal(event.clientX - rect.left, 'x');
    if (rest === null) {
      this.moveTo(marker, x, panel);
    } else {
      const { min, max } = panel.uplot.scales.x;
      this.setGroupZ(marker, redshiftFor(Math.min(max, Math.max(min, x)), rest));
    }
  }

  _onPointerUp() {
    this.dragging = null;
    document.body.classList.remove('vi-dragging');
    window.removeEventListener('pointermove', this._onPointerMove);
    window.removeEventListener('pointerup', this._onPointerUp);
  }

  /** Nudge the selected marker by whole pixels; the keyboard path to a precise position. */
  nudgeSelected(pixels) {
    if (!this.selected || !this.panels.length) return;
    const marker = this.selected;
    if (marker.lines) {
      const anchor = marker.lines[marker.anchorIndex];
      const panel = this.panels[anchor.els[0].panel];
      const px = panel.uplot.valToPos(observedAt(anchor.rest, marker.z), 'x') + pixels;
      this.setGroupZ(marker, redshiftFor(panel.uplot.posToVal(px, 'x'), anchor.rest));
      return;
    }
    const panel = this.panels[marker.els[0].panel];
    const px = panel.uplot.valToPos(marker.x, 'x') + pixels;
    this.moveTo(marker, panel.uplot.posToVal(px, 'x'), panel);
  }

  _availableWidth() {
    return this.plotEl.clientWidth || 900;
  }

  /**
   * The figure's height budget, shared by every panel.
   *
   * Deriving it from the viewport rather than from the container lets the
   * container grow to hold the titles, axes and legends uPlot renders outside
   * its chart areas, instead of those rows overflowing onto whatever follows.
   */
  _availableHeight() {
    return Math.max(300, Math.round(window.innerHeight * 0.55));
  }

  _onResize() {
    if (!this.panels.length) return;
    const sizes = gridSizes(
      this.meta.panels, this.meta.ncols, this._availableWidth(), this._availableHeight(),
    );
    this.panels.forEach((panel, i) => {
      panel.uplot.setSize({ width: sizes[i].width, height: sizes[i].height });
    });
  }

  destroyChart() {
    for (const panel of this.panels) panel.uplot.destroy();
    this.panels = [];
    this.plotEl.textContent = '';
    this.gridEl = null;
    this.titleEl = null;
    this.vlines = [];
    this.groups = [];
    this.selected = null;
    this.data = null;
    this.meta = null;
    this.clipInfo = { clipped: 0, total: 0 };
    this.readoutEl.textContent = '';
  }

  destroy() {
    this.destroyChart();
    this.plotEl.removeEventListener('pointerdown', this._onPointerDown, true);
    this.plotEl.removeEventListener('mousedown', this._onMouseDownCapture, true);
    this.plotEl.removeEventListener('dblclick', this._onDoubleClick, true);
    window.removeEventListener('resize', this._onResize);
  }
}
