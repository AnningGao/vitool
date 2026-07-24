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

Serialization splits a spec in two: small metadata as JSON, and the trace arrays
as one raw little-endian float32 blob whose byte offsets the JSON records.  The
browser wraps the blob with ``new Float32Array(buffer, offset, length)``, which
costs nothing to parse.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
import numpy.typing as npt

from vi.exprcheck import ExprError, parse, validate_fmt

__all__ = [
    "GroupLine",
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
    """

    id: str
    x: float
    label: str = ""
    draggable: bool = False
    color: str = "#cc0000"
    readout: list[Readout] = field(default_factory=list)


@dataclass
class GroupLine:
    """One spectral feature within a :class:`VGroup`, given at rest.

    Args:
        rest: Rest-frame wavelength, in the same units as the trace x axis.
        label: Shown on the line; defaults to the rest wavelength.
    """

    rest: float
    label: str = ""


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


@dataclass
class PlotSpec:
    """Everything needed to draw and interact with one object.

    Args:
        traces: Curves to draw; at least one is required.
        vlines: Vertical marker lines, each positioned and dragged on its own.
        groups: Sets of lines locked to a shared redshift and dragged together.
        xlabel: X axis label.
        ylabel: Y axis label.
        title: Plot title.
        xlim: Initial x range; defaults to the data range.
        ylim: If given, the y axis is pinned to it and never auto-rescales on
            zoom. If omitted, y refits to whatever is inside the visible x window.
    """

    traces: list[Trace]
    vlines: list[VLine] = field(default_factory=list)
    groups: list[VGroup] = field(default_factory=list)
    xlabel: str = ""
    ylabel: str = ""
    title: str = ""
    xlim: tuple[float, float] | None = None
    ylim: tuple[float, float] | None = None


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


def _validate(spec: PlotSpec) -> None:
    if not spec.traces:
        raise SpecError("PlotSpec has no traces")

    labels: set[str] = set()
    for trace in spec.traces:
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
    that grid once.  Each trace records the index of its x and y block; block
    offsets are byte offsets into the payload, always 4-byte aligned.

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
    _validate(spec)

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

    trace_meta: list[dict[str, Any]] = []
    for trace in spec.traces:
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

    payload = b"".join(chunks)
    meta: dict[str, Any] = {
        "title": spec.title,
        "xlabel": spec.xlabel,
        "ylabel": spec.ylabel,
        "xlim": list(spec.xlim) if spec.xlim is not None else None,
        "ylim": list(spec.ylim) if spec.ylim is not None else None,
        "blocks": blocks,
        "traces": trace_meta,
        "vlines": [
            {
                "id": vline.id,
                "x": float(vline.x),
                "label": vline.label,
                "draggable": bool(vline.draggable),
                "color": vline.color,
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
            for vline in spec.vlines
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
                "lines": [
                    {"rest": float(line.rest), "label": line.label or f"{line.rest:g}"}
                    for line in group.lines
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
            for group in spec.groups
        ],
        "payload_bytes": len(payload),
        "payload_sha256": hashlib.sha256(payload).hexdigest(),
    }
    return meta, payload
