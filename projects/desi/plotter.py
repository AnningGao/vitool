"""DESI quasar inspection plot: flux, uncertainty, and line markers.

Several draggable lines rather than one.  A redshift read off a single line is
only as good as the identification of that line, and comparing the redshifts
from two lines is the cheapest way to notice that a "Ly-alpha" is really C IV at
a different z — the classic catastrophic pipeline failure.

The weaker features are drawn as fixed reference marks: they are useful for
recognising what you are looking at, but not for measuring against.
"""

from typing import Any

import numpy as np

from vi.spec import PlotSpec, Readout, Trace, VLine

# (id, label, rest wavelength, colour). Measurable lines first.
MEASURABLE: tuple[tuple[str, str, float, str], ...] = (
    ("lya", "Ly-alpha", 1215.67, "#cc0000"),
    ("civ", "C IV", 1549.48, "#1f5fa9"),
    ("ciii", "C III]", 1908.73, "#0f8a5f"),
    ("mgii", "Mg II", 2798.75, "#8a5cd6"),
)

REFERENCE: tuple[tuple[str, str, float, str], ...] = (
    ("nv", "N V", 1240.81, "#999999"),
    ("siiv", "Si IV", 1399.80, "#999999"),
)


def plot(data: dict[str, Any]) -> PlotSpec:
    ivar = data["ivar"]
    with np.errstate(divide="ignore"):
        sigma = np.where(ivar > 0, ivar**-0.5, np.inf)

    z = data["z_pipe"]
    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux", color="#222222"),
            Trace(x=data["wave"], y=sigma, label="sigma", color="#cc0000", alpha=0.4),
        ],
        vlines=[
            *(
                VLine(
                    id=line_id,
                    x=rest * (1 + z),
                    label=label,
                    draggable=True,
                    color=color,
                    readout=[
                        Readout(label="lambda_obs", expr="x", fmt=".2f"),
                        Readout(label="z", expr=f"x/{rest} - 1", fmt=".4f"),
                        Readout(label="flux", trace="flux", fmt=".3g"),
                    ],
                )
                for line_id, label, rest, color in MEASURABLE
            ),
            *(
                VLine(id=line_id, x=rest * (1 + z), label=label, color=color)
                for line_id, label, rest, color in REFERENCE
            ),
        ],
        xlabel="Observed wavelength [Angstrom]",
        ylabel="Flux [1e-17 erg/s/cm2/A]",
        title=f"TARGETID {data['targetid']}   pipeline z = {z:.4f}   SNR = {data['snr']:.1f}",
        xlim=(3600.0, 9800.0),
    )
