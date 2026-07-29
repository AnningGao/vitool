"""The declarative plot description a project's ``plotter.py`` returns.

This module is the most important public surface of vitool.  A project author
writes::

    from vi.spec import PlotSpec, Trace, VLine, Readout

    def plot(data: dict) -> PlotSpec:
        ...

and never touches anything else in the package.

A :class:`PlotSpec` is produced **once per object**, server-side.  Everything
the inspector then does in the browser — zooming, dragging a vertical line,
watching the readouts update — is a pure view-state operation on that one spec
and issues no further request.  See ``docs/adr/0001-client-owned-view-state.md``.

A spec may hold several :class:`Panel` objects laid out in a grid, in which case
one principle keeps the whole thing coherent: **a marker's position is a number
in data space, and a panel is only a window onto it.**  A marker still carries
one position (a :class:`VLine`) or one redshift (a :class:`VGroup`) however many
panels it is drawn in, so nothing downstream of a recorded judgement — form
binding, the event log, the export — knows that panels exist.

Serialization splits a spec in two: small metadata as JSON, and the trace arrays
as one raw little-endian float32 blob whose byte offsets the JSON records.  The
browser wraps the blob with ``new Float32Array(buffer, offset, length)``, which
costs nothing to parse.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import numpy.typing as npt

from vi.exprcheck import ExprError, parse, validate_fmt

__all__ = [
    "GroupLine",
    "Panel",
    "PlotSpec",
    "Readout",
    "SpecError",
    "Trace",
    "VGroup",
    "VLine",
    "serialize_plotspec",
]

TraceKind = Literal["line", "scatter", "step"]
LineStyle = Literal["solid", "dashed", "dotted", "dashdot"]
LINE_STYLES: tuple[LineStyle, ...] = ("solid", "dashed", "dotted", "dashdot")
Share = Literal["all", "row", "col", "none"]
SHARE_MODES: tuple[Share, ...] = ("all", "row", "col", "none")


class SpecError(ValueError):
    """Raised when a :class:`PlotSpec` returned by a plotter is not usable.

    Every message names the trace or vertical line at fault, because the reader
    is the project author debugging their own ``plotter.py``.
    """


@dataclass
class Trace:
    """One curve to draw.

    Args:
        x: Wavelengths (or whatever the x axis is), 1-D, ascending. Must be finite.
        y: Values, 1-D, same length as ``x``. Non-finite entries become gaps in
            the drawn line rather than breaking the plot.
        label: Legend text, and the key a :class:`Readout` uses in ``trace=``.
            Must be unique within a spec.
        color: Any CSS colour string.
        width: Line width in pixels.
        alpha: Opacity in ``[0, 1]``.
        kind: ``"line"``, ``"scatter"`` or ``"step"``.
    """

    x: npt.NDArray[Any]
    y: npt.NDArray[Any]
    label: str
    color: str = "#222222"
    width: float = 1.0
    alpha: float = 1.0
    kind: TraceKind = "line"


@dataclass
class Readout:
    """One live-updating number in the box beside a dragged vertical line.

    Exactly one of ``expr`` and ``trace`` may be omitted, not both.  With
    ``trace`` alone the readout shows that trace interpolated at the line's
    position.  With ``expr`` alone the expression sees the line position as
    ``x``.  With both, ``x`` is the position and ``y`` is the interpolated value.

    Args:
        label: Shown beside the number.
        expr: An expression in ``x`` (and ``y``). Authored here in Python but
            evaluated in the browser — see :mod:`vi.exprcheck` for the grammar.
        trace: The ``Trace.label`` to interpolate at the line position.
        fmt: A Python format spec, re-implemented in JavaScript. Supported
            subset: optional ``+``, optional ``.precision``, one of ``f g G e E %``.
    """

    label: str
    expr: str | None = None
    trace: str | None = None
    fmt: str = ".4g"


@dataclass
class VLine:
    """A vertical marker line, optionally draggable.

    Args:
        id: Unique within the spec; a form field binds to it as ``"vline:<id>"``.
        x: Initial position in data coordinates.
        label: Shown in the readout box.
        draggable: Whether the inspector may drag it.
        color: Any CSS colour string.
        readout: Numbers to show, recomputed continuously while dragging.
        panels: Indices of the panels to draw it in. ``None`` means every panel.
    """

    id: str
    x: float
    label: str = ""
    draggable: bool = False
    color: str = "#cc0000"
    readout: list[Readout] = field(default_factory=list)
    panels: list[int] | None = None


@dataclass
class GroupLine:
    """One spectral feature within a :class:`VGroup`, given at rest.

    Args:
        rest: Rest-frame wavelength, in the same units as the trace x axis.
        label: Shown on the line; defaults to the rest wavelength.
        panels: Indices of the panels to draw this one line in. ``None`` inherits
            the group's. Setting it per line is what makes a *gallery* possible:
            one panel zoomed on Ly-alpha and another on C IV, both still locked
            to the group's single redshift.
    """

    rest: float
    label: str = ""
    panels: list[int] | None = None


@dataclass
class VGroup:
    """Several lines locked to one redshift, dragged as a unit.

    A group is the natural instrument for identifying a system: you drag any one
    of its lines onto a feature, and every other line jumps to where that
    identification says it must be. If they all land on features, the
    identification is right; if they do not, it is not. That judgement is much
    harder to make one line at a time.

    Dragging any member solves ``z = x / rest - 1`` from *that member's* rest
    wavelength, then places every member at ``rest * (1 + z)``.

    The same rest wavelength may appear in more than one group — C IV in a
    quasar's own emission and again in an intervening absorber at a lower
    redshift — and the groups stay independent.

    Readout expressions for a group see ``z`` (the shared redshift), ``x`` (the
    observed wavelength of the anchor line) and, with ``trace=``, ``y``.

    Args:
        id: Unique across groups and vertical lines.
        z: Initial shared redshift.
        lines: The features, given at rest. At least one.
        label: Group name, shown in the readout box and the group list.
        draggable: Whether the inspector may drag the group.
        color: Shared by every line of the group; identifies the group.
        style: ``solid``, ``dashed``, ``dotted`` or ``dashdot``. Left unset, the
            browser assigns distinct styles in order, so several groups are
            still told apart when their colours are alike.
        anchor: Label of the line ``x`` refers to in readouts. Defaults to the
            first line.
        readout: Numbers to show, recomputed continuously while dragging.
        panels: Indices of the panels its lines are drawn in, unless a line
            overrides it. ``None`` means every panel.
    """

    id: str
    z: float
    lines: list[GroupLine]
    label: str = ""
    draggable: bool = True
    color: str = "#1f5fa9"
    style: LineStyle | None = None
    anchor: str | None = None
    readout: list[Readout] = field(default_factory=list)
    panels: list[int] | None = None


@dataclass
class Panel:
    """One cell of the figure: its own traces and its own y axis.

    Panels are laid out row-major into :attr:`PlotSpec.ncols` columns, in the
    order given.  ``height`` and ``width`` are relative weights of the row and
    the column the panel sits in, so two panels in one row cannot ask for
    different heights — that is a :class:`SpecError` rather than a guess.

    Args:
        traces: Curves to draw in this cell; at least one is required.
        ylabel: Y axis label. Falls back to :attr:`PlotSpec.ylabel`.
        xlabel: X axis label. Falls back to :attr:`PlotSpec.xlabel`.
        title: A caption for this cell alone, distinct from the figure title.
        xlim: Initial x range. Falls back to :attr:`PlotSpec.xlim`, then to the
            data range.
        ylim: If given, this panel's y axis is pinned and never auto-rescales.
            Falls back to :attr:`PlotSpec.ylim`.
        height: Weight of this panel's row. Default 1.
        width: Weight of this panel's column. Default 1.
    """

    traces: list[Trace]
    ylabel: str = ""
    xlabel: str = ""
    title: str = ""
    xlim: tuple[float, float] | None = None
    ylim: tuple[float, float] | None = None
    height: float | None = None
    width: float | None = None


@dataclass
class PlotSpec:
    """Everything needed to draw and interact with one object.

    A spec is either **one panel** — give ``traces`` — or a **grid** — give
    ``panels``.  Giving both is an error, because ``traces`` is precisely the
    one-panel shorthand for ``panels``.

    Args:
        traces: Curves to draw, as shorthand for a single panel.
        vlines: Vertical marker lines, each positioned and dragged on its own.
        groups: Sets of lines locked to a shared redshift and dragged together.
        xlabel: X axis label; the default for every panel.
        ylabel: Y axis label; the default for every panel.
        title: Figure title.
        xlim: Initial x range; the default for every panel, itself defaulting to
            the data range.
        ylim: The default for every panel's ``ylim``.
        panels: The cells of the figure, filled row-major into ``ncols``
            columns. A short last row simply leaves cells empty.
        ncols: How many columns the grid has.
        sharex: Which panels move together in x when one is zoomed: ``"all"``,
            ``"row"``, ``"col"`` or ``"none"``. Unlike matplotlib this defaults
            to ``"all"``, because in a spectrum tool x is the same quantity in
            every panel and a stack that silently drifts out of alignment is a
            worse failure than a gallery that obviously snapped together.
        sharey: The same for y, defaulting to ``"none"`` — panels almost always
            show different quantities on y.
    """

    traces: list[Trace] = field(default_factory=list)
    vlines: list[VLine] = field(default_factory=list)
    groups: list[VGroup] = field(default_factory=list)
    xlabel: str = ""
    ylabel: str = ""
    title: str = ""
    xlim: tuple[float, float] | None = None
    ylim: tuple[float, float] | None = None
    panels: list[Panel] = field(default_factory=list)
    ncols: int = 1
    sharex: Share = "all"
    sharey: Share = "none"


def _prepare(values: npt.NDArray[Any], where: str) -> npt.NDArray[np.float32]:
    """Copy to little-endian float32 and normalise every non-finite value to NaN."""
    try:
        arr = np.array(values, dtype="<f4")
    except (TypeError, ValueError) as exc:
        raise SpecError(f"{where}: cannot convert to float32 ({exc})") from exc
    if arr.ndim != 1:
        raise SpecError(f"{where}: expected a 1-D array, got shape {arr.shape}")
    if arr.size == 0:
        raise SpecError(f"{where}: array is empty")
    # +-inf would poison uPlot's scale computation, and a typed array cannot
    # carry the null that its gap logic keys on; NaN survives the float32 round
    # trip and the client turns it into null in one pass.
    np.putmask(arr, ~np.isfinite(arr), np.nan)
    return arr


def _validate_readouts(
    readouts: list[Readout], labels: set[str], where_prefix: str, *, has_z: bool
) -> None:
    for readout in readouts:
        where = f"{where_prefix} readout {readout.label!r}"
        if readout.expr is None and readout.trace is None:
            raise SpecError(f"{where}: needs at least one of expr= or trace=")
        if readout.trace is not None and readout.trace not in labels:
            raise SpecError(
                f"{where}: trace={readout.trace!r} does not match any trace label "
                f"({', '.join(sorted(labels))})"
            )
        if readout.expr is not None:
            try:
                parse(readout.expr)
            except ExprError as exc:
                raise SpecError(f"{where}: {exc}") from exc
            used = _variables(readout.expr)
            if readout.trace is None and "y" in used:
                raise SpecError(f"{where}: expression uses y but no trace= was given")
            if not has_z and "z" in used:
                raise SpecError(
                    f"{where}: expression uses z, which only exists inside a VGroup "
                    "(a single VLine has no redshift to share)"
                )
        try:
            validate_fmt(readout.fmt)
        except ExprError as exc:
            raise SpecError(f"{where}: {exc}") from exc


@dataclass(frozen=True)
class _Layout:
    """A :class:`PlotSpec` with every derivable thing worked out.

    The browser is handed this rather than the rules that produced it, so the
    grid arithmetic and the marker-inheritance rules exist in exactly one place
    and are tested once.
    """

    panels: list[Panel]
    cells: list[tuple[int, int]]
    heights: list[float]
    widths: list[float]
    share_x: list[int | None]
    share_y: list[int | None]
    vline_panels: list[list[int]]
    group_panels: list[list[int]]
    line_panels: list[list[list[int]]]


def _resolve_panels(spec: PlotSpec) -> list[Panel]:
    """The spec's panels, with figure-level defaults folded into each one."""
    if spec.traces and spec.panels:
        raise SpecError(
            "PlotSpec was given both traces= and panels=; traces= is the one-panel "
            "shorthand for panels=[Panel(traces=...)], so give one or the other"
        )
    raw = spec.panels or ([Panel(traces=spec.traces)] if spec.traces else [])
    if not raw:
        raise SpecError("PlotSpec has no traces")
    resolved = []
    for i, panel in enumerate(raw):
        if not panel.traces:
            raise SpecError(f"panel {i}: has no traces")
        resolved.append(
            Panel(
                traces=panel.traces,
                ylabel=panel.ylabel or spec.ylabel,
                xlabel=panel.xlabel or spec.xlabel,
                title=panel.title,
                xlim=panel.xlim if panel.xlim is not None else spec.xlim,
                ylim=panel.ylim if panel.ylim is not None else spec.ylim,
                height=panel.height,
                width=panel.width,
            )
        )
    return resolved


def _share_groups(mode: Share, keys: list[int]) -> list[int | None]:
    """Group id per panel, or ``None`` where a panel shares with nobody.

    ``keys`` is the row of each panel for ``"row"``, its column for ``"col"``.
    A group that ends up with one member is not a group: it becomes ``None``, so
    the client's rule stays the single sentence "same id means move together".
    """
    if mode == "none":
        return [None] * len(keys)
    if mode == "all":
        keys = [0] * len(keys)
    counts = Counter(keys)
    numbering: dict[int, int] = {}
    out: list[int | None] = []
    for key in keys:
        if counts[key] < 2:
            out.append(None)
            continue
        out.append(numbering.setdefault(key, len(numbering)))
    return out


def _axis_weights(
    values: list[float | None], keys: list[int], *, what: str, along: str
) -> dict[int, float]:
    """One weight per row (or column), refusing to guess between two answers."""
    weights: dict[int, float] = {}
    source: dict[int, int] = {}
    for i, (value, key) in enumerate(zip(values, keys, strict=True)):
        if value is None:
            continue
        if not value > 0:
            raise SpecError(f"panel {i}: {what} must be positive, got {value}")
        previous = weights.get(key)
        if previous is not None and previous != float(value):
            raise SpecError(
                f"panel {i} asks for {what}={value} but panel {source[key]} in the same "
                f"{along} asks for {what}={previous}; one {along} has one {what}"
            )
        weights[key] = float(value)
        source[key] = i
    return weights


def _check_shared_limits(
    panels: list[Panel], groups: list[int | None], *, attr: str, axis: str
) -> None:
    """Two panels that move together cannot start at two different ranges."""
    seen: dict[int, tuple[int, tuple[float, float]]] = {}
    for i, (panel, group) in enumerate(zip(panels, groups, strict=True)):
        limit = getattr(panel, attr)
        if group is None or limit is None:
            continue
        previous = seen.get(group)
        if previous is not None and tuple(previous[1]) != tuple(limit):
            raise SpecError(
                f"panel {i} sets {attr}={tuple(limit)} but panel {previous[0]} sets "
                f"{attr}={tuple(previous[1])}, and share{axis} makes them one axis"
            )
        seen[group] = (i, tuple(limit))


def _marker_panels(
    panels: list[int] | None, count: int, where: str, inherit: list[int] | None = None
) -> list[int]:
    """Which panels a marker is drawn in, with ``None`` resolved to a real list."""
    if panels is None:
        return list(inherit) if inherit is not None else list(range(count))
    if not panels:
        raise SpecError(
            f"{where}: panels=[] would draw it nowhere; use panels=None to draw it "
            "in every panel"
        )
    seen: set[int] = set()
    for index in panels:
        if isinstance(index, bool) or not isinstance(index, int):
            raise SpecError(f"{where}: panel index {index!r} is not an integer")
        if not 0 <= index < count:
            raise SpecError(
                f"{where}: panel index {index} is out of range; this plot has "
                f"{count} panel{'' if count == 1 else 's'} (0 to {count - 1})"
            )
        if index in seen:
            raise SpecError(f"{where}: panel index {index} is given twice")
        seen.add(index)
    return list(panels)


def _layout(spec: PlotSpec) -> _Layout:
    """Resolve and check everything that is not about the arrays themselves."""
    if isinstance(spec.ncols, bool) or not isinstance(spec.ncols, int) or spec.ncols < 1:
        raise SpecError(f"ncols must be a positive integer, got {spec.ncols!r}")
    for name in ("sharex", "sharey"):
        mode = getattr(spec, name)
        if mode not in SHARE_MODES:
            raise SpecError(
                f"unknown {name}={mode!r}; allowed: {', '.join(repr(m) for m in SHARE_MODES)}"
            )

    panels = _resolve_panels(spec)
    count = len(panels)
    cells = [(i // spec.ncols, i % spec.ncols) for i in range(count)]
    rows = [row for row, _ in cells]
    cols = [col for _, col in cells]

    row_weights = _axis_weights(
        [p.height for p in panels], rows, what="height", along="row"
    )
    col_weights = _axis_weights([p.width for p in panels], cols, what="width", along="column")

    share_x = _share_groups(spec.sharex, rows if spec.sharex == "row" else cols)
    share_y = _share_groups(spec.sharey, rows if spec.sharey == "row" else cols)
    _check_shared_limits(panels, share_x, attr="xlim", axis="x")
    _check_shared_limits(panels, share_y, attr="ylim", axis="y")

    vline_panels = [
        _marker_panels(v.panels, count, f"vline {v.id!r}") for v in spec.vlines
    ]
    group_panels = [_marker_panels(g.panels, count, f"group {g.id!r}") for g in spec.groups]
    line_panels = [
        [
            _marker_panels(
                line.panels,
                count,
                f"group {group.id!r} line {line.label or f'{line.rest:g}'!r}",
                inherit=inherited,
            )
            for line in group.lines
        ]
        for group, inherited in zip(spec.groups, group_panels, strict=True)
    ]

    return _Layout(
        panels=panels,
        cells=cells,
        heights=[row_weights.get(row, 1.0) for row in rows],
        widths=[col_weights.get(col, 1.0) for col in cols],
        share_x=share_x,
        share_y=share_y,
        vline_panels=vline_panels,
        group_panels=group_panels,
        line_panels=line_panels,
    )


def _validate(spec: PlotSpec, layout: _Layout) -> None:
    labels: set[str] = set()
    # Trace labels are unique across the whole figure, not per panel: a Readout
    # names a trace by label wherever that trace is drawn, and the payload
    # deduplicates blocks across panels.
    for panel in layout.panels:
        for trace in panel.traces:
            if trace.label in labels:
                raise SpecError(f"duplicate trace label {trace.label!r}")
            labels.add(trace.label)
            if not 0.0 <= trace.alpha <= 1.0:
                raise SpecError(f"trace {trace.label!r}: alpha {trace.alpha} is outside [0, 1]")
            if trace.kind not in ("line", "scatter", "step"):
                raise SpecError(f"trace {trace.label!r}: unknown kind {trace.kind!r}")

    seen_ids: set[str] = set()
    for vline in spec.vlines:
        if vline.id in seen_ids:
            raise SpecError(f"duplicate vline id {vline.id!r}")
        seen_ids.add(vline.id)
        _validate_readouts(vline.readout, labels, f"vline {vline.id!r}", has_z=False)

    for group in spec.groups:
        if group.id in seen_ids:
            raise SpecError(
                f"duplicate marker id {group.id!r}: vlines and groups share one id namespace"
            )
        seen_ids.add(group.id)
        if not group.lines:
            raise SpecError(f"group {group.id!r}: has no lines")
        if group.z <= -1.0:
            raise SpecError(f"group {group.id!r}: z must be greater than -1, got {group.z}")
        if group.style is not None and group.style not in LINE_STYLES:
            raise SpecError(
                f"group {group.id!r}: unknown style {group.style!r}; "
                f"allowed: {', '.join(LINE_STYLES)}"
            )
        line_labels: set[str] = set()
        for line in group.lines:
            if not line.rest > 0:
                raise SpecError(
                    f"group {group.id!r}: rest wavelength must be positive, got {line.rest}"
                )
            label = line.label or f"{line.rest:g}"
            if label in line_labels:
                raise SpecError(f"group {group.id!r}: duplicate line label {label!r}")
            line_labels.add(label)
        if group.anchor is not None and group.anchor not in line_labels:
            raise SpecError(
                f"group {group.id!r}: anchor={group.anchor!r} is not one of its lines "
                f"({', '.join(sorted(line_labels))})"
            )
        _validate_readouts(group.readout, labels, f"group {group.id!r}", has_z=True)


def _variables(expression: str) -> set[str]:
    """Variable names actually referenced by an expression."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if node.op == "var":
            found.add(str(node.value))
        for child in node.args:
            walk(child)

    walk(parse(expression))
    return found


def serialize_plotspec(spec: PlotSpec) -> tuple[dict[str, Any], bytes]:
    """Split a spec into JSON-ready metadata and one float32 payload.

    Arrays are appended to a single buffer as *blocks* and deduplicated by
    content, so the common case of every trace sharing one wavelength grid sends
    that grid once — across panels as well as within one, which is what makes a
    flux/residual stack cost one wavelength array rather than two.  Each trace
    records the index of its x and y block; block offsets are byte offsets into
    the payload, always 4-byte aligned.

    The metadata carries ``payload_sha256``.  The client passes it back when
    fetching the payload, so a cache eviction can never pair one object's
    offsets with another object's bytes — a silently wrong plot would mean a
    silently wrong recorded measurement.

    Args:
        spec: The spec returned by a project's ``plot()``.

    Returns:
        ``(metadata, payload)``.

    Raises:
        SpecError: If the spec is malformed — bad array shapes, duplicate
            labels, unparseable readout expressions, unsupported format specs.
    """
    layout = _layout(spec)
    _validate(spec, layout)

    blocks: list[dict[str, int]] = []
    chunks: list[bytes] = []
    by_digest: dict[bytes, int] = {}
    offset = 0

    def add_block(values: npt.NDArray[Any], where: str) -> tuple[int, npt.NDArray[np.float32]]:
        nonlocal offset
        arr = _prepare(values, where)
        raw = arr.tobytes()
        digest = hashlib.sha256(raw).digest()
        existing = by_digest.get(digest)
        if existing is not None:
            return existing, arr
        index = len(blocks)
        by_digest[digest] = index
        blocks.append({"offset": offset, "length": int(arr.size)})
        chunks.append(raw)
        offset += len(raw)
        return index, arr

    panel_meta: list[dict[str, Any]] = []
    for index, panel in enumerate(layout.panels):
        trace_meta: list[dict[str, Any]] = []
        for trace in panel.traces:
            x_index, x_arr = add_block(trace.x, f"trace {trace.label!r} x")
            y_index, y_arr = add_block(trace.y, f"trace {trace.label!r} y")
            if x_arr.size != y_arr.size:
                raise SpecError(
                    f"trace {trace.label!r}: x has {x_arr.size} points but y has {y_arr.size}"
                )
            if np.isnan(x_arr).any():
                raise SpecError(f"trace {trace.label!r}: x contains non-finite values")
            if np.any(np.diff(x_arr) < 0):
                raise SpecError(f"trace {trace.label!r}: x must be in ascending order")
            trace_meta.append(
                {
                    "label": trace.label,
                    "color": trace.color,
                    "width": float(trace.width),
                    "alpha": float(trace.alpha),
                    "kind": trace.kind,
                    "x_block": x_index,
                    "y_block": y_index,
                    "n": int(x_arr.size),
                    "has_gaps": bool(np.isnan(y_arr).any()),
                }
            )
        row, col = layout.cells[index]
        panel_meta.append(
            {
                "row": row,
                "col": col,
                "height": layout.heights[index],
                "width": layout.widths[index],
                "title": panel.title,
                "xlabel": panel.xlabel,
                "ylabel": panel.ylabel,
                "xlim": list(panel.xlim) if panel.xlim is not None else None,
                "ylim": list(panel.ylim) if panel.ylim is not None else None,
                "share_x": layout.share_x[index],
                "share_y": layout.share_y[index],
                "traces": trace_meta,
            }
        )

    payload = b"".join(chunks)
    meta: dict[str, Any] = {
        "title": spec.title,
        "xlabel": spec.xlabel,
        "ncols": int(spec.ncols),
        "blocks": blocks,
        "panels": panel_meta,
        "vlines": [
            {
                "id": vline.id,
                "x": float(vline.x),
                "label": vline.label,
                "draggable": bool(vline.draggable),
                "color": vline.color,
                "panels": layout.vline_panels[i],
                "readout": [
                    {
                        "label": readout.label,
                        "expr": readout.expr,
                        "trace": readout.trace,
                        "fmt": readout.fmt,
                    }
                    for readout in vline.readout
                ],
            }
            for i, vline in enumerate(spec.vlines)
        ],
        "groups": [
            {
                "id": group.id,
                "z": float(group.z),
                "label": group.label or group.id,
                "draggable": bool(group.draggable),
                "color": group.color,
                "style": group.style,
                "anchor": group.anchor,
                "panels": layout.group_panels[i],
                "lines": [
                    {
                        "rest": float(line.rest),
                        "label": line.label or f"{line.rest:g}",
                        "panels": layout.line_panels[i][j],
                    }
                    for j, line in enumerate(group.lines)
                ],
                "readout": [
                    {
                        "label": readout.label,
                        "expr": readout.expr,
                        "trace": readout.trace,
                        "fmt": readout.fmt,
                    }
                    for readout in group.readout
                ],
            }
            for i, group in enumerate(spec.groups)
        ],
        "payload_bytes": len(payload),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
    }
    return meta, payload
