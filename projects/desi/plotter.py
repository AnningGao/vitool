"""DESI quasar inspection plot: flux, uncertainty, and draggable line markers.

Two draggable lines rather than one: Ly-alpha and C IV.  A redshift read off a
single line is only as good as the identification of that line, and comparing
the two redshifts is the cheapest way to notice that a "Ly-alpha" is really C IV
at a different z — the classic catastrophic pipeline failure.
"""

from typing import Any

import numpy as np

from vi.spec import PlotSpec, Readout, Trace, VLine

LYMAN_ALPHA = 1215.67
CIV = 1549.48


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
            VLine(
                id="lya",
                x=LYMAN_ALPHA * (1 + z),
                label="Ly-alpha",
                draggable=True,
                color="#cc0000",
                readout=[
                    Readout(label="lambda_obs", expr="x", fmt=".2f"),
                    Readout(label="z", expr=f"x/{LYMAN_ALPHA} - 1", fmt=".4f"),
                    Readout(label="flux", trace="flux", fmt=".3g"),
                ],
            ),
            VLine(
                id="civ",
                x=CIV * (1 + z),
                label="C IV",
                draggable=True,
                color="#1f5fa9",
                readout=[
                    Readout(label="lambda_obs", expr="x", fmt=".2f"),
                    Readout(label="z", expr=f"x/{CIV} - 1", fmt=".4f"),
                    Readout(label="flux", trace="flux", fmt=".3g"),
                ],
            ),
        ],
        xlabel="Observed wavelength [Angstrom]",
        ylabel="Flux [1e-17 erg/s/cm2/A]",
        title=f"TARGETID {data['targetid']}   pipeline z = {z:.4f}   SNR = {data['snr']:.1f}",
        xlim=(3600.0, 9800.0),
    )
