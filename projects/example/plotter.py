"""Turn one loaded object into a PlotSpec.

``plot()`` runs exactly once per object.  Everything the inspector then does —
zooming, dragging the line, watching the readouts change — happens in the
browser, on the arrays this spec names.  There is no callback into Python.

The readout expressions are strings for that reason: they are authored here but
evaluated client-side, so the redshift under the dragged line updates within a
millisecond.  ``vitool serve`` parses every one of them at startup, so a typo fails
before an inspector ever sees the page.
"""

from typing import Any

import numpy as np

from vi.spec import PlotSpec, Readout, Trace, VLine

LYMAN_ALPHA = 1215.67


def plot(data: dict[str, Any]) -> PlotSpec:
    ivar = data["ivar"]
    with np.errstate(divide="ignore"):
        sigma = np.where(ivar > 0, ivar**-0.5, np.inf)

    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux", color="#222222"),
            Trace(
                x=data["wave"],
                y=sigma,
                label="sigma",
                color="#cc0000",
                alpha=0.4,
            ),
        ],
        vlines=[
            VLine(
                id="lya",
                x=LYMAN_ALPHA * (1 + data["z_pipe"]),
                label="Ly-alpha",
                draggable=True,
                readout=[
                    Readout(label="lambda_obs", expr="x", fmt=".2f"),
                    Readout(label="z", expr=f"x/{LYMAN_ALPHA} - 1", fmt=".4f"),
                    Readout(label="flux", trace="flux", fmt=".3g"),
                ],
            ),
        ],
        xlabel="Observed wavelength [Angstrom]",
        ylabel="Flux",
        title=f"{data['targetid']}  (pipeline z = {data['z_pipe']:.4f})",
    )
