"""Read one DESI Iron spectrum out of the monolithic qsoclr-layout file.

The file is one 5-HDU FITS: a ``CATALOG`` binary table (~1.4M rows), a shared
``WAVELENGTH`` grid, and ``FLUX``/``IVAR``/``MASK`` images whose rows are aligned
with the catalog.  Indexing keys on the catalog table (HDU 1); a spectrum is
then a single row read out of the image HDUs, which is why the file is opened
once and the handle pooled rather than reopened per object.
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
        "snr": float(row.meta.get("SNR") or float("nan")),
        "targetid": row.id,
    }
