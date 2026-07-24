"""DESI quasar inspection plot: flux, uncertainty, and redshift-locked line groups.

A redshift read off a single line is only as good as the identification of that
line.  The cheapest way to test an identification is to drag a whole set of
lines at once: put Ly-alpha on a candidate peak and see whether C IV, C III] and
Mg II land on features too.  If they do, the redshift is right; if they do not,
it is not.  That is what a :class:`~vi.spec.VGroup` is for, and it is much
harder to judge one line at a time.

Two groups are defined here:

* **QSO** — the quasar's own broad emission lines, starting at the pipeline
  redshift. Dragging it tests the pipeline's answer.
* **Absorber** — an intervening system, starting below the quasar redshift.
  It shares C IV and Mg II with the QSO group, at a different redshift, which is
  exactly the case that makes shared membership across groups necessary.

Neither group's initial position is a claim; both are starting points to drag.
"""

from typing import Any

import numpy as np

from vi.spec import GroupLine, PlotSpec, Readout, Trace, VGroup

# Broad emission lines of the quasar itself.
QSO_LINES = (
    ("Ly-alpha", 1215.67),
    ("N V", 1240.81),
    ("Si IV", 1399.80),
    ("C IV", 1549.48),
    ("C III]", 1908.73),
    ("Mg II", 2798.75),
)

# Resonance lines of an intervening absorption system. C IV and Mg II appear in
# both lists on purpose: the same transition at two different redshifts.
ABSORBER_LINES = (
    ("Ly-alpha", 1215.67),
    ("C IV", 1549.48),
    ("Mg II", 2798.75),
)


def _readouts(anchor_rest: float) -> list[Readout]:
    return [
        Readout(label="z", expr="z", fmt=".4f"),
        Readout(label="lambda_obs", expr="x", fmt=".2f"),
        Readout(label="flux", trace="flux", fmt=".3g"),
        Readout(label="v/c", expr=f"x/{anchor_rest} - 1", fmt=".4f"),
    ]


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
        groups=[
            VGroup(
                id="qso",
                z=z,
                label="QSO",
                color="#cc0000",
                anchor="Ly-alpha",
                lines=[GroupLine(rest=rest, label=label) for label, rest in QSO_LINES],
                readout=_readouts(1215.67),
            ),
            VGroup(
                id="absorber",
                # Somewhere in the Lyman-alpha forest, i.e. in front of the quasar.
                z=max(0.0, z * 0.7),
                label="Absorber",
                color="#1f5fa9",
                anchor="C IV",
                lines=[GroupLine(rest=rest, label=label) for label, rest in ABSORBER_LINES],
                readout=_readouts(1549.48),
            ),
        ],
        xlabel="Observed wavelength [Angstrom]",
        ylabel="Flux [1e-17 erg/s/cm2/A]",
        title=f"TARGETID {data['targetid']}   pipeline z = {z:.4f}   SNR = {data['snr']:.1f}",
        xlim=(3600.0, 9800.0),
    )
