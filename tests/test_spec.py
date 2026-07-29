"""Serialization: block layout, deduplication, gaps, and the malformed-spec guards."""

from __future__ import annotations

import hashlib
from typing import Any

import numpy as np
import pytest

from vi.spec import (
    GroupLine,
    Panel,
    PlotSpec,
    Readout,
    SpecError,
    Trace,
    VGroup,
    VLine,
    serialize_plotspec,
)


def _wave() -> np.ndarray:
    return np.linspace(3600.0, 9800.0, 500)


def _traces(meta: dict[str, Any]) -> list[dict[str, Any]]:
    """Every trace of a serialized spec, flat, in the order they were given.

    Traces nest inside panels on the wire, but most of what is checked here —
    block layout, deduplication, gap flags — is a property of the figure as a
    whole and reads better without the extra level.
    """
    return [trace for panel in meta["panels"] for trace in panel["traces"]]


def test_roundtrip_offsets_address_the_right_arrays() -> None:
    wave = _wave()
    flux = np.sin(wave / 100.0)
    meta, payload = serialize_plotspec(PlotSpec(traces=[Trace(x=wave, y=flux, label="flux")]))

    trace = _traces(meta)[0]
    x_block = meta["blocks"][trace["x_block"]]
    y_block = meta["blocks"][trace["y_block"]]
    got_x = np.frombuffer(payload, dtype="<f4", count=x_block["length"], offset=x_block["offset"])
    got_y = np.frombuffer(payload, dtype="<f4", count=y_block["length"], offset=y_block["offset"])

    assert np.allclose(got_x, wave, rtol=1e-6)
    assert np.allclose(got_y, flux, rtol=1e-6)
    assert len(payload) == meta["payload_bytes"]
    assert meta["payload_sha256"] == hashlib.sha256(payload).hexdigest()


def test_block_offsets_are_float32_aligned() -> None:
    wave = _wave()
    meta, _ = serialize_plotspec(
        PlotSpec(
            traces=[
                Trace(x=wave, y=wave * 2, label="a"),
                Trace(x=wave * 1.5, y=wave * 3, label="b"),
            ]
        )
    )
    assert all(block["offset"] % 4 == 0 for block in meta["blocks"])


def test_shared_wavelength_grid_is_sent_once() -> None:
    wave = _wave()
    meta, payload = serialize_plotspec(
        PlotSpec(
            traces=[
                Trace(x=wave, y=wave * 2, label="flux"),
                Trace(x=wave, y=wave * 3, label="sigma"),
                Trace(x=wave.copy(), y=wave * 4, label="model"),
            ]
        )
    )
    # Three traces, but only four blocks: one shared x and three distinct y.
    # The copy deduplicates too, because blocks are matched on content.
    assert len(meta["blocks"]) == 4
    assert len({t["x_block"] for t in _traces(meta)}) == 1
    assert len(payload) == 4 * 500 * 4


def test_non_finite_y_becomes_nan_and_flags_gaps() -> None:
    wave = _wave()
    ivar = np.ones_like(wave)
    ivar[10:20] = 0.0
    with np.errstate(divide="ignore"):
        sigma = np.where(ivar > 0, ivar**-0.5, np.inf)
    sigma[400] = np.nan

    meta, payload = serialize_plotspec(
        PlotSpec(traces=[Trace(x=wave, y=sigma, label="sigma")])
    )
    block = meta["blocks"][_traces(meta)[0]["y_block"]]
    got = np.frombuffer(payload, dtype="<f4", count=block["length"], offset=block["offset"])

    assert _traces(meta)[0]["has_gaps"] is True
    assert np.isnan(got[10:20]).all()
    assert np.isnan(got[400])
    assert np.isfinite(got[100])
    assert not np.isinf(got).any()


def test_clean_trace_is_not_flagged_as_having_gaps() -> None:
    wave = _wave()
    meta, _ = serialize_plotspec(PlotSpec(traces=[Trace(x=wave, y=wave * 2, label="flux")]))
    assert _traces(meta)[0]["has_gaps"] is False


def test_plotter_arrays_are_not_mutated() -> None:
    wave = _wave()
    flux = np.array([1.0, np.inf, 3.0, 4.0, 5.0])
    x = wave[:5].copy()
    before = flux.copy()
    serialize_plotspec(PlotSpec(traces=[Trace(x=x, y=flux, label="flux")]))
    assert np.array_equal(flux, before, equal_nan=True)


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (PlotSpec(traces=[]), "no traces"),
        (
            PlotSpec(
                traces=[
                    Trace(x=np.arange(5.0), y=np.arange(5.0), label="a"),
                    Trace(x=np.arange(5.0), y=np.arange(5.0), label="a"),
                ]
            ),
            "duplicate trace label",
        ),
        (
            PlotSpec(traces=[Trace(x=np.arange(5.0), y=np.arange(4.0), label="a")]),
            "x has 5 points but y has 4",
        ),
        (
            PlotSpec(traces=[Trace(x=np.array([3.0, 1.0, 2.0]), y=np.arange(3.0), label="a")]),
            "ascending order",
        ),
        (
            PlotSpec(traces=[Trace(x=np.array([1.0, np.nan, 2.0]), y=np.arange(3.0), label="a")]),
            "x contains non-finite",
        ),
        (
            PlotSpec(traces=[Trace(x=np.zeros((2, 2)), y=np.arange(4.0), label="a")]),
            "expected a 1-D array",
        ),
        (
            PlotSpec(traces=[Trace(x=np.array([]), y=np.array([]), label="a")]),
            "array is empty",
        ),
        (
            PlotSpec(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a", alpha=2.0)]),
            "alpha",
        ),
    ],
)
def test_malformed_specs_are_rejected(spec: PlotSpec, message: str) -> None:
    with pytest.raises(SpecError, match=message):
        serialize_plotspec(spec)


def _with_readout(readout: Readout) -> PlotSpec:
    wave = _wave()
    return PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        vlines=[VLine(id="lya", x=4000.0, readout=[readout])],
    )


@pytest.mark.parametrize(
    ("readout", "message"),
    [
        (Readout(label="bad", expr="__import__(x)"), "unknown name"),
        (Readout(label="bad", expr="__import__('os')"), "unexpected character"),
        (Readout(label="bad", expr="x", fmt=".4q"), "unsupported format spec"),
        (Readout(label="bad", trace="nope"), "does not match any trace label"),
        (Readout(label="bad"), "needs at least one of"),
        (Readout(label="bad", expr="y"), "uses y but no trace"),
    ],
)
def test_malformed_readouts_are_rejected(readout: Readout, message: str) -> None:
    with pytest.raises(SpecError, match=message):
        serialize_plotspec(_with_readout(readout))


def _group_spec(**kwargs: Any) -> PlotSpec:
    wave = _wave()
    group = VGroup(
        id="qso",
        z=2.5,
        lines=[GroupLine(rest=1215.67, label="Ly-alpha"), GroupLine(rest=1549.48, label="C IV")],
        **kwargs,
    )
    return PlotSpec(traces=[Trace(x=wave, y=wave, label="flux")], groups=[group])


def test_groups_serialize_rest_wavelengths_not_positions() -> None:
    meta, _ = serialize_plotspec(_group_spec(readout=[Readout(label="z", expr="z", fmt=".4f")]))
    group = meta["groups"][0]
    # Positions are the browser's to derive: sending them would let the group
    # drift out of step with its own redshift.
    assert group["z"] == 2.5
    assert [line["rest"] for line in group["lines"]] == [1215.67, 1549.48]
    assert all("x" not in line for line in group["lines"])
    assert group["style"] is None  # the browser assigns one per group


def test_a_line_may_belong_to_several_groups() -> None:
    wave = _wave()
    civ = GroupLine(rest=1549.48, label="C IV")
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        groups=[
            VGroup(id="qso", z=2.5, lines=[civ, GroupLine(rest=1215.67, label="Ly-alpha")]),
            VGroup(id="absorber", z=1.1, lines=[civ, GroupLine(rest=2798.75, label="Mg II")]),
        ],
    )
    meta, _ = serialize_plotspec(spec)
    assert [g["z"] for g in meta["groups"]] == [2.5, 1.1]
    assert all(any(line["rest"] == 1549.48 for line in g["lines"]) for g in meta["groups"])


def test_group_line_labels_default_to_the_rest_wavelength() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        groups=[VGroup(id="g", z=1.0, lines=[GroupLine(rest=1215.67)])],
    )
    meta, _ = serialize_plotspec(spec)
    assert meta["groups"][0]["lines"][0]["label"] == "1215.67"


def test_z_is_available_in_a_group_readout() -> None:
    serialize_plotspec(
        _group_spec(readout=[Readout(label="lambda", expr="1215.67*(1 + z)", fmt=".2f")])
    )


def test_z_is_rejected_outside_a_group() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        vlines=[VLine(id="lya", x=4000.0, readout=[Readout(label="bad", expr="z")])],
    )
    with pytest.raises(SpecError, match="uses z, which only exists inside a VGroup"):
        serialize_plotspec(spec)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"style": "wiggly"}, "unknown style"),
        ({"anchor": "O VI"}, "anchor='O VI' is not one of its lines"),
        ({"readout": [Readout(label="bad", expr="sin(z)")]}, "unknown name"),
    ],
)
def test_malformed_groups_are_rejected(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(SpecError, match=message):
        serialize_plotspec(_group_spec(**kwargs))


def test_empty_group_is_rejected() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        groups=[VGroup(id="g", z=1.0, lines=[])],
    )
    with pytest.raises(SpecError, match="has no lines"):
        serialize_plotspec(spec)


@pytest.mark.parametrize(("z", "rest"), [(-1.0, 1215.67), (-2.0, 1215.67), (1.0, 0.0)])
def test_unphysical_group_values_are_rejected(z: float, rest: float) -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        groups=[VGroup(id="g", z=z, lines=[GroupLine(rest=rest)])],
    )
    with pytest.raises(SpecError, match="must be"):
        serialize_plotspec(spec)


def test_a_group_may_not_reuse_a_vline_id() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        vlines=[VLine(id="lya", x=4000.0)],
        groups=[VGroup(id="lya", z=1.0, lines=[GroupLine(rest=1215.67)])],
    )
    with pytest.raises(SpecError, match="vlines and groups share one id namespace"):
        serialize_plotspec(spec)


def test_duplicate_line_labels_within_a_group_are_rejected() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        groups=[
            VGroup(
                id="g",
                z=1.0,
                lines=[GroupLine(rest=1215.67, label="Ly"), GroupLine(rest=1216.0, label="Ly")],
            )
        ],
    )
    with pytest.raises(SpecError, match="duplicate line label"):
        serialize_plotspec(spec)


def test_duplicate_vline_ids_are_rejected() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        vlines=[VLine(id="lya", x=4000.0), VLine(id="lya", x=5000.0)],
    )
    with pytest.raises(SpecError, match="duplicate vline id"):
        serialize_plotspec(spec)


# --------------------------------------------------------------------------
# panels
#
# A figure may be a grid of panels. The invariant worth pinning is that nothing
# about a *marker* changes when it is: a marker still carries one position, and
# a panel is only a window onto it.
# --------------------------------------------------------------------------


def _panel(label: str, **kwargs: Any) -> Panel:
    wave = _wave()
    return Panel(traces=[Trace(x=wave, y=wave, label=label)], **kwargs)


def test_traces_shorthand_is_exactly_one_panel() -> None:
    wave = _wave()
    meta, _ = serialize_plotspec(
        PlotSpec(
            traces=[Trace(x=wave, y=wave, label="flux")],
            ylabel="Flux",
            xlabel="wavelength",
            ylim=(0.0, 5.0),
        )
    )
    assert len(meta["panels"]) == 1
    panel = meta["panels"][0]
    assert (panel["row"], panel["col"]) == (0, 0)
    # Figure-level labels and limits are the panel's defaults, so the one-panel
    # spelling and the explicit one describe the same figure.
    assert panel["ylabel"] == "Flux"
    assert panel["xlabel"] == "wavelength"
    assert panel["ylim"] == [0.0, 5.0]
    # A single panel shares with nobody, whatever sharex says.
    assert panel["share_x"] is None


def test_panels_fill_row_major_into_the_column_count() -> None:
    meta, _ = serialize_plotspec(
        PlotSpec(panels=[_panel("a"), _panel("b"), _panel("c")], ncols=2)
    )
    assert [(p["row"], p["col"]) for p in meta["panels"]] == [(0, 0), (0, 1), (1, 0)]


def test_a_panel_may_set_its_row_height_and_column_width() -> None:
    meta, _ = serialize_plotspec(
        PlotSpec(panels=[_panel("a", height=3.0, width=2.0), _panel("b")], ncols=1)
    )
    assert [p["height"] for p in meta["panels"]] == [3.0, 1.0]
    assert [p["width"] for p in meta["panels"]] == [2.0, 2.0]


def test_two_panels_in_one_row_cannot_ask_for_different_heights() -> None:
    spec = PlotSpec(panels=[_panel("a", height=1.0), _panel("b", height=2.0)], ncols=2)
    with pytest.raises(SpecError, match="one row has one height"):
        serialize_plotspec(spec)


def test_two_panels_in_one_column_cannot_ask_for_different_widths() -> None:
    spec = PlotSpec(panels=[_panel("a", width=1.0), _panel("b", width=2.0)], ncols=1)
    with pytest.raises(SpecError, match="one column has one width"):
        serialize_plotspec(spec)


@pytest.mark.parametrize(
    ("mode", "ncols", "expected"),
    [
        # Four panels in a 2x2 grid, in row-major order.
        ("all", 2, [0, 0, 0, 0]),
        ("row", 2, [0, 0, 1, 1]),
        ("col", 2, [0, 1, 0, 1]),
        ("none", 2, [None, None, None, None]),
        # One column: rows are singletons, so "row" sharing groups nobody.
        ("row", 1, [None, None, None, None]),
        ("col", 1, [0, 0, 0, 0]),
    ],
)
def test_share_groups_follow_the_grid(
    mode: str, ncols: int, expected: list[int | None]
) -> None:
    meta, _ = serialize_plotspec(
        PlotSpec(
            panels=[_panel("a"), _panel("b"), _panel("c"), _panel("d")],
            ncols=ncols,
            sharex=mode,  # type: ignore[arg-type]
        )
    )
    assert [p["share_x"] for p in meta["panels"]] == expected


def test_sharing_defaults_to_x_together_and_y_apart() -> None:
    meta, _ = serialize_plotspec(PlotSpec(panels=[_panel("a"), _panel("b")]))
    assert [p["share_x"] for p in meta["panels"]] == [0, 0]
    assert [p["share_y"] for p in meta["panels"]] == [None, None]


def test_panels_that_move_together_cannot_start_at_different_ranges() -> None:
    spec = PlotSpec(
        panels=[_panel("a", xlim=(4000.0, 5000.0)), _panel("b", xlim=(6000.0, 7000.0))]
    )
    with pytest.raises(SpecError, match="sharex makes them one axis"):
        serialize_plotspec(spec)


def test_unshared_panels_may_show_different_ranges() -> None:
    meta, _ = serialize_plotspec(
        PlotSpec(
            panels=[_panel("a", xlim=(4000.0, 5000.0)), _panel("b", xlim=(6000.0, 7000.0))],
            ncols=2,
            sharex="none",
        )
    )
    assert [p["xlim"] for p in meta["panels"]] == [[4000.0, 5000.0], [6000.0, 7000.0]]


def test_a_marker_is_drawn_in_every_panel_unless_it_says_otherwise() -> None:
    meta, _ = serialize_plotspec(
        PlotSpec(
            panels=[_panel("a"), _panel("b"), _panel("c")],
            vlines=[VLine(id="all", x=4000.0), VLine(id="one", x=4000.0, panels=[1])],
        )
    )
    assert meta["vlines"][0]["panels"] == [0, 1, 2]
    assert meta["vlines"][1]["panels"] == [1]


def test_a_group_line_inherits_its_groups_panels_and_may_override_them() -> None:
    """The gallery: one redshift, one line per cell.

    Each line names the cell it is drawn in, and the group still stores only z —
    so dragging Ly-alpha in its own zoom moves C IV in the next cell along.
    """
    meta, _ = serialize_plotspec(
        PlotSpec(
            panels=[_panel("a"), _panel("b"), _panel("c")],
            ncols=3,
            sharex="none",
            groups=[
                VGroup(
                    id="qso",
                    z=2.0,
                    panels=[0, 1],
                    lines=[
                        GroupLine(rest=1215.67, label="Ly-alpha", panels=[0]),
                        GroupLine(rest=1549.48, label="C IV", panels=[1]),
                        GroupLine(rest=2798.75, label="Mg II"),
                    ],
                )
            ],
        )
    )
    group = meta["groups"][0]
    assert group["panels"] == [0, 1]
    assert [line["panels"] for line in group["lines"]] == [[0], [1], [0, 1]]


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        (PlotSpec(), "no traces"),
        (
            PlotSpec(
                traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")],
                panels=[Panel(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="b")])],
            ),
            "both traces= and panels=",
        ),
        (PlotSpec(panels=[Panel(traces=[])]), "panel 0: has no traces"),
        (
            PlotSpec(
                panels=[Panel(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")])],
                vlines=[VLine(id="v", x=1.0, panels=[2])],
            ),
            "out of range",
        ),
        (
            PlotSpec(
                panels=[Panel(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")])],
                vlines=[VLine(id="v", x=1.0, panels=[0, 0])],
            ),
            "given twice",
        ),
        (
            PlotSpec(
                panels=[Panel(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")])],
                vlines=[VLine(id="v", x=1.0, panels=[])],
            ),
            "would draw it nowhere",
        ),
        (
            PlotSpec(
                panels=[Panel(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")])],
                groups=[VGroup(id="g", z=1.0, lines=[GroupLine(rest=1215.67, panels=[7])])],
            ),
            "out of range",
        ),
        (
            PlotSpec(traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")], ncols=0),
            "ncols must be a positive integer",
        ),
        (
            PlotSpec(
                traces=[Trace(x=np.arange(5.0), y=np.arange(5.0), label="a")],
                sharey="diagonal",  # type: ignore[arg-type]
            ),
            "unknown sharey",
        ),
    ],
)
def test_malformed_panel_layouts_are_rejected(spec: PlotSpec, message: str) -> None:
    with pytest.raises(SpecError, match=message):
        serialize_plotspec(spec)


def test_trace_labels_stay_unique_across_panels() -> None:
    """A Readout names a trace by label wherever in the figure it is drawn."""
    spec = PlotSpec(panels=[_panel("flux"), _panel("flux")])
    with pytest.raises(SpecError, match="duplicate trace label"):
        serialize_plotspec(spec)


def test_a_readout_may_name_a_trace_in_another_panel() -> None:
    wave = _wave()
    meta, _ = serialize_plotspec(
        PlotSpec(
            panels=[
                Panel(traces=[Trace(x=wave, y=wave, label="flux")]),
                Panel(traces=[Trace(x=wave, y=wave * 0, label="resid")]),
            ],
            vlines=[
                VLine(id="v", x=4000.0, panels=[0], readout=[Readout(label="r", trace="resid")])
            ],
        )
    )
    assert meta["vlines"][0]["readout"][0]["trace"] == "resid"


def test_one_wavelength_grid_is_sent_once_across_panels() -> None:
    """The stack that motivated this: flux above, residual below, one x array."""
    wave = _wave()
    meta, payload = serialize_plotspec(
        PlotSpec(
            panels=[
                Panel(traces=[Trace(x=wave, y=wave * 2, label="flux")]),
                Panel(traces=[Trace(x=wave, y=wave * 3, label="resid")]),
            ]
        )
    )
    assert len(meta["blocks"]) == 3
    assert len({t["x_block"] for t in _traces(meta)}) == 1
    assert len(payload) == 3 * 500 * 4
