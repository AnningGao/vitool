"""Read one spectrum out of the demo file.

The framework calls ``load()`` once per object and hands whatever it returns
straight to ``plot()``.  The dictionary is opaque to vitool — put in it whatever
your plotter needs.

``ctx.index.lookup(object_id)`` returns the row this object was indexed at, and
``ctx.open(path)`` returns a pooled ``fitsio.FITS`` handle.  ``row.hdu`` is the
HDU whose *rows* define objects (the catalog table); the flux and inverse
variance live in row-aligned image HDUs at the same row number.
"""

from typing import Any

import numpy as np


def load(object_id: str, ctx: Any) -> dict[str, Any]:
    row = ctx.index.lookup(object_id)
    handle = ctx.open(row.path)

    wave = handle["WAVELENGTH"].read().astype(np.float64)
    flux = handle["FLUX"][row.row, :][0].astype(np.float64)
    ivar = handle["IVAR"][row.row, :][0].astype(np.float64)

    return {
        "wave": wave,
        "flux": flux,
        "ivar": ivar,
        "z_pipe": float(row.meta["Z"]),
        "targetid": row.id,
    }
