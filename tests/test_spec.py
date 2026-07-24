"""Serialization: block layout, deduplication, gaps, and the malformed-spec guards."""

from __future__ import annotations

import hashlib

import numpy as np
import pytest

from vi.spec import PlotSpec, Readout, SpecError, Trace, VLine, serialize_plotspec


def _wave() -> np.ndarray:
    return np.linspace(3600.0, 9800.0, 500)


def test_roundtrip_offsets_address_the_right_arrays() -> None:
    wave = _wave()
    flux = np.sin(wave / 100.0)
    meta, payload = serialize_plotspec(PlotSpec(traces=[Trace(x=wave, y=flux, label="flux")]))

    trace = meta["traces"][0]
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
    assert len({t["x_block"] for t in meta["traces"]}) == 1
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
    block = meta["blocks"][meta["traces"][0]["y_block"]]
    got = np.frombuffer(payload, dtype="<f4", count=block["length"], offset=block["offset"])

    assert meta["traces"][0]["has_gaps"] is True
    assert np.isnan(got[10:20]).all()
    assert np.isnan(got[400])
    assert np.isfinite(got[100])
    assert not np.isinf(got).any()


def test_clean_trace_is_not_flagged_as_having_gaps() -> None:
    wave = _wave()
    meta, _ = serialize_plotspec(PlotSpec(traces=[Trace(x=wave, y=wave * 2, label="flux")]))
    assert meta["traces"][0]["has_gaps"] is False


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


def test_duplicate_vline_ids_are_rejected() -> None:
    wave = _wave()
    spec = PlotSpec(
        traces=[Trace(x=wave, y=wave, label="flux")],
        vlines=[VLine(id="lya", x=4000.0), VLine(id="lya", x=5000.0)],
    )
    with pytest.raises(SpecError, match="duplicate vline id"):
        serialize_plotspec(spec)
