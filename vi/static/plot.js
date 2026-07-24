// uPlot setup, the draggable vertical-line plugin, and the readout box.
//
// Everything in this file is view state. Nothing here talks to the server: the
// PlotSpec and its float32 arrays arrive once per object and every subsequent
// gesture is arithmetic on data already in memory.
//
// Vertical lines are DOM elements rather than canvas drawings, so dragging one
// moves a div and rewrites a few text nodes. No canvas redraw, no uPlot state
// change, no layout thrash.

import { compile, formatValue } from './expr.js';

const GRAB_RADIUS_PX = 6;
const TAG_ROWS = 4;
const TAG_ROW_HEIGHT = 15;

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
 * 1500 random DESI spectra this shrank the worst y range by 10.5x and the
 * median one by 1.5x, while hiding a median-filtered feature in 0.0% of them.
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
 * Build uPlot's data array from the serialized traces.
 *
 * uPlot has a single x axis shared by every series. When all traces were drawn
 * against the same array — the usual case, and the one the block deduplication
 * makes visible — that array is used directly and every sample is exact. When
 * they differ (say a best-fit model on a coarser grid) the traces are
 * interpolated onto the union of their x values, which is the only way to show
 * them on one chart.
 */
export function buildData(meta, buffer) {
  const traces = meta.traces.map((t) => ({
    meta: t,
    xs: blockView(buffer, meta.blocks[t.x_block]),
    ys: blockView(buffer, meta.blocks[t.y_block]),
  }));

  const shared = traces.every((t) => t.meta.x_block === traces[0].meta.x_block);
  if (shared) {
    const xs = traces[0].xs;
    const series = traces.map((t) => (t.meta.has_gaps ? toNullable(t.ys) : t.ys));
    return { xs, series, traces };
  }

  const merged = Array.from(new Set(traces.flatMap((t) => Array.from(t.xs)))).sort((a, b) => a - b);
  const xs = Float64Array.from(merged);
  const series = traces.map((t) => {
    const out = new Array(xs.length);
    for (let i = 0; i < xs.length; i += 1) {
      const v = interpolateAt(t.xs, t.ys, xs[i]);
      out[i] = Number.isNaN(v) ? null : v;
    }
    return out;
  });
  return { xs, series, traces };
}

export class SpectrumPlot {
  /**
   * @param {HTMLElement} plotEl      container the chart is drawn into
   * @param {HTMLElement} readoutEl   container the readout box is built in
   */
  constructor(plotEl, readoutEl, plotOptions) {
    this.plotEl = plotEl;
    this.readoutEl = readoutEl;
    this.uplot = null;
    this.vlines = [];
    this.selected = null;
    this.dragging = null;
    this.yLock = null;
    this.initialX = null;
    this.data = null;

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
    this._onResize = this._onResize.bind(this);

    this.plotEl.addEventListener('pointerdown', this._onPointerDown, true);
    this.plotEl.addEventListener('mousedown', this._onMouseDownCapture, true);
    window.addEventListener('resize', this._onResize);
  }

  /** Replace the chart with a new object's plot. */
  render(meta, buffer) {
    this.destroyChart();
    this.data = buildData(meta, buffer);
    this.meta = meta;
    this.yLock = null;

    const { xs, series, traces } = this.data;
    const xmin = meta.xlim ? meta.xlim[0] : xs[0];
    const xmax = meta.xlim ? meta.xlim[1] : xs[xs.length - 1];
    this.initialX = [xmin, xmax];

    const opts = {
      title: meta.title || undefined,
      ...this._size(),
      legend: { live: false },
      cursor: {
        drag: { x: true, y: false, setScale: true },
        y: false,
      },
      scales: {
        x: { time: false },
        y: meta.ylim
          ? { range: () => [meta.ylim[0], meta.ylim[1]] }
          : { range: (u, dataMin, dataMax) => this._yRange(u, dataMin, dataMax) },
      },
      axes: [
        { label: meta.xlabel || undefined },
        { label: meta.ylabel || undefined, size: 70 },
      ],
      series: [
        {},
        ...traces.map((t) => this._seriesOpts(t.meta)),
      ],
      hooks: {
        setScale: [() => this._afterViewChange()],
        setSize: [() => this._afterViewChange()],
      },
    };

    this.uplot = new uPlot(opts, [xs, ...series], this.plotEl);
    // xlim is applied after construction rather than as a range callback, so
    // that drag-zoom is free to move the scale afterwards.
    this.uplot.setScale('x', { min: xmin, max: xmax });

    this.buildVLines(meta.vlines || []);
    this.buildReadoutBox();
    this.positionAll();
    this.updateReadouts();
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

  _yRange(u, dataMin, dataMax) {
    if (this.yLock) return this.yLock;
    if (dataMin == null || dataMax == null) return [0, 1];
    if (!this.clipOutliers || !this.data) {
      this.clipInfo = { clipped: 0, total: 0 };
      return uPlot.rangeNum(dataMin, dataMax, 0.1, true);
    }
    const [i0, i1] = this._visibleIndices(u);
    const range = robustYRange(this.data.series, i0, i1, this.clipOptions);
    this.clipInfo = { clipped: range.clipped, total: range.total };
    return uPlot.rangeNum(range.min, range.max, 0.1, true);
  }

  /** Index range of the samples inside the current x window, inclusive. */
  _visibleIndices(u) {
    const xs = this.data.xs;
    const scale = u.scales.x;
    if (scale == null || scale.min == null) return [0, xs.length - 1];
    const first = Math.max(0, lastAtOrBefore(xs, scale.min));
    const last = Math.min(xs.length - 1, lastAtOrBefore(xs, scale.max) + 1);
    return last > first ? [first, last] : [0, xs.length - 1];
  }

  /**
   * Turn outlier clipping on or off. Returns the new state.
   *
   * Pure view state: the clipped samples are still drawn and still under the
   * cursor, only the axis range ignores them.
   */
  toggleClip() {
    this.clipOutliers = !this.clipOutliers;
    if (this.uplot) {
      this.yLock = null;
      this.uplot.redraw();
    }
    return this.clipOutliers;
  }

  /** Freeze or release the y range. Returns the new lock state. */
  toggleYLock() {
    // An explicit ylim in the PlotSpec already pins the axis; there is nothing
    // for a lock to do, and reporting one would be a lie about the state.
    if (this.meta && this.meta.ylim) return false;
    if (this.yLock) {
      this.yLock = null;
    } else if (this.uplot) {
      const scale = this.uplot.scales.y;
      this.yLock = [scale.min, scale.max];
    }
    if (this.uplot) this.uplot.redraw();
    return this.yLock !== null;
  }

  /** Return to the initial wavelength range. */
  resetZoom() {
    if (!this.uplot || !this.initialX) return;
    this.uplot.setScale('x', { min: this.initialX[0], max: this.initialX[1] });
  }

  // -- vertical lines ----------------------------------------------------

  buildVLines(specs) {
    const over = this.uplot.over;
    // Stagger label rows by position along the axis, not by declaration order:
    // neighbouring lines are the ones whose labels collide, and Ly-alpha and N V
    // sit a few pixels apart however the plotter happens to list them.
    const tagRow = new Map();
    specs
      .map((spec, i) => [spec.x, i])
      .sort((a, b) => a[0] - b[0])
      .forEach(([, i], rank) => tagRow.set(i, rank % TAG_ROWS));

    this.vlines = specs.map((spec, i) => {
      const el = document.createElement('div');
      el.className = 'vi-vline' + (spec.draggable ? ' vi-vline-draggable' : '');
      el.style.background = spec.color;
      el.title = spec.label || spec.id;
      over.appendChild(el);

      const tag = document.createElement('div');
      tag.className = 'vi-vline-tag';
      tag.style.color = spec.color;
      tag.style.top = `${2 + tagRow.get(i) * TAG_ROW_HEIGHT}px`;
      tag.textContent = spec.label || spec.id;
      el.appendChild(tag);

      const readouts = (spec.readout || []).map((r) => ({
        ...r,
        fn: r.expr ? compile(r.expr) : null,
        traceIndex: r.trace ? this.data.traces.findIndex((t) => t.meta.label === r.trace) : -1,
      }));
      return { spec, el, tag, x: spec.x, readouts };
    });
    const firstDraggable = this.vlines.find((v) => v.spec.draggable);
    this.select(firstDraggable || null);
  }

  select(vline) {
    this.selected = vline || null;
    for (const v of this.vlines) {
      v.el.classList.toggle('vi-vline-selected', v === this.selected);
    }
  }

  _afterViewChange() {
    this.positionAll();
    // Zooming changes which samples are visible, so the clipped count changes
    // with it and the status line has to follow.
    if (this.onViewChange) this.onViewChange();
  }

  positionAll() {
    if (!this.uplot) return;
    const u = this.uplot;
    const { min, max } = u.scales.x;
    const width = u.over.clientWidth;
    for (const v of this.vlines) {
      if (v.x < min || v.x > max) {
        // A line outside the visible range cannot be seen or dragged, so its
        // readouts would be numbers about a position nobody can point at.
        v.el.style.display = 'none';
        if (v.box) v.box.style.display = 'none';
        continue;
      }
      if (v.box) v.box.style.display = '';
      const pos = u.valToPos(v.x, 'x');
      v.el.style.display = '';
      v.el.style.transform = `translateX(${Math.round(pos)}px)`;
      v.tag.classList.toggle('vi-vline-tag-left', pos > width - 70);
    }
  }

  /** Move one line to a data-space position, clamped to the visible range. */
  moveTo(vline, x) {
    const { min, max } = this.uplot.scales.x;
    vline.x = Math.min(max, Math.max(min, x));
    const pos = this.uplot.valToPos(vline.x, 'x');
    vline.el.style.transform = `translateX(${Math.round(pos)}px)`;
    vline.tag.classList.toggle('vi-vline-tag-left', pos > this.uplot.over.clientWidth - 70);
    this.updateReadouts(vline);
    if (this.onLineMove) this.onLineMove(vline);
  }

  // -- readout box -------------------------------------------------------

  buildReadoutBox() {
    this.readoutEl.textContent = '';
    for (const v of this.vlines) {
      if (!v.readouts.length) continue;
      const box = document.createElement('div');
      box.className = 'vi-readout';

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

  updateReadouts(only) {
    for (const v of this.vlines) {
      if (only && v !== only) continue;
      if (!v.cells) continue;
      for (let i = 0; i < v.readouts.length; i += 1) {
        const r = v.readouts[i];
        let y = NaN;
        if (r.traceIndex >= 0) {
          const t = this.data.traces[r.traceIndex];
          y = interpolateAt(t.xs, t.ys, v.x);
        }
        const value = r.fn ? r.fn(v.x, y) : y;
        v.cells[i].textContent = formatValue(value, r.fmt);
      }
    }
  }

  /** Current position of each vertical line, keyed by id. Phase 2 form binding reads this. */
  linePositions() {
    return Object.fromEntries(this.vlines.map((v) => [v.spec.id, v.x]));
  }

  /** The value a form field bound to `vline:<id>` would take: its first expr readout. */
  boundValue(vlineId) {
    const v = this.vlines.find((line) => line.spec.id === vlineId);
    if (!v) return null;
    const r = v.readouts.find((readout) => readout.fn);
    if (!r) return null;
    let y = NaN;
    if (r.traceIndex >= 0) {
      const t = this.data.traces[r.traceIndex];
      y = interpolateAt(t.xs, t.ys, v.x);
    }
    return r.fn(v.x, y);
  }

  // -- pointer handling --------------------------------------------------

  _hitTest(clientX) {
    if (!this.uplot) return null;
    const rect = this.uplot.over.getBoundingClientRect();
    const px = clientX - rect.left;
    let best = null;
    let bestDist = GRAB_RADIUS_PX;
    for (const v of this.vlines) {
      if (!v.spec.draggable || v.el.style.display === 'none') continue;
      const dist = Math.abs(this.uplot.valToPos(v.x, 'x') - px);
      if (dist <= bestDist) {
        best = v;
        bestDist = dist;
      }
    }
    return best;
  }

  _onPointerDown(event) {
    if (event.button !== 0) return;
    const hit = this._hitTest(event.clientX);
    if (!hit) return;
    // Claim the gesture before uPlot can read it as the start of a zoom drag.
    event.stopPropagation();
    event.preventDefault();
    this.dragging = hit;
    this.select(hit);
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

  _onPointerMove(event) {
    if (!this.dragging) return;
    const rect = this.uplot.over.getBoundingClientRect();
    this.moveTo(this.dragging, this.uplot.posToVal(event.clientX - rect.left, 'x'));
  }

  _onPointerUp() {
    this.dragging = null;
    document.body.classList.remove('vi-dragging');
    window.removeEventListener('pointermove', this._onPointerMove);
    window.removeEventListener('pointerup', this._onPointerUp);
  }

  /** Nudge the selected line by whole pixels; the keyboard path to a precise position. */
  nudgeSelected(pixels) {
    if (!this.selected || !this.uplot) return;
    const px = this.uplot.valToPos(this.selected.x, 'x') + pixels;
    this.moveTo(this.selected, this.uplot.posToVal(px, 'x'));
  }

  /**
   * uPlot's `height` is the chart area alone; it renders its title and legend
   * outside that. Deriving the height from the viewport rather than from the
   * container lets the container grow to hold all three, instead of the extra
   * rows overflowing onto whatever follows.
   */
  _size() {
    return {
      width: this.plotEl.clientWidth || 900,
      height: Math.max(300, Math.round(window.innerHeight * 0.55)),
    };
  }

  _onResize() {
    if (!this.uplot) return;
    this.uplot.setSize(this._size());
  }

  destroyChart() {
    if (this.uplot) {
      this.uplot.destroy();
      this.uplot = null;
    }
    this.vlines = [];
    this.selected = null;
    this.readoutEl.textContent = '';
  }

  destroy() {
    this.destroyChart();
    this.plotEl.removeEventListener('pointerdown', this._onPointerDown, true);
    this.plotEl.removeEventListener('mousedown', this._onMouseDownCapture, true);
    window.removeEventListener('resize', this._onResize);
  }
}
