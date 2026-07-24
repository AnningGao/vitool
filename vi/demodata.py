"""Synthetic spectra, so the example project and the test suite need no real data.

The file written here has the same shape as the DESI monolith the tool was built
against: a ``CATALOG`` binary table whose rows are row-aligned with 2-D ``FLUX``
and ``IVAR`` images, over one shared ``WAVELENGTH`` grid.

Some pixels are given zero inverse variance on purpose.  A plotter that draws
``ivar ** -0.5`` then produces infinities, which is the ordinary case in real
data and which the whole gap-handling path exists to survive — so the demo
exercises it, not only the tests.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

__all__ = ["EMISSION_LINES", "write_demo_fits"]

EMISSION_LINES: tuple[tuple[str, float, float], ...] = (
    ("Ly-alpha", 1215.67, 6.0),
    ("NV", 1240.81, 1.5),
    ("SiIV", 1399.80, 1.8),
    ("CIV", 1549.48, 4.0),
    ("CIII]", 1908.73, 2.2),
    ("MgII", 2798.75, 2.5),
)


def write_demo_fits(
    path: str | Path,
    n: int = 50,
    seed: int = 0,
    n_pixels: int = 2000,
    wave_min: float = 3600.0,
    wave_max: float = 9800.0,
) -> Path:
    """Write ``n`` synthetic quasar spectra to ``path``.

    Args:
        path: Output FITS file; parent directories are created.
        n: Number of spectra.
        seed: Seed for the random draws, so the file is reproducible.
        n_pixels: Length of the shared wavelength grid.
        wave_min: Blue end of the grid, in Angstrom.
        wave_max: Red end of the grid, in Angstrom.

    Returns:
        The path written.
    """
    import fitsio  # only needed when generating demo data

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)

    wave = np.linspace(wave_min, wave_max, n_pixels).astype(np.float32)
    redshifts = rng.uniform(2.0, 3.4, size=n)
    brightness = 10.0 ** rng.uniform(0.0, 1.0, size=n)

    flux = np.empty((n, n_pixels), dtype=np.float32)
    ivar = np.empty((n, n_pixels), dtype=np.float32)

    for i in range(n):
        z = redshifts[i]
        continuum = brightness[i] * (wave / 4000.0) ** -1.5
        spectrum = continuum.astype(np.float64)
        for _, rest, strength in EMISSION_LINES:
            centre = rest * (1.0 + z)
            if not wave_min < centre < wave_max:
                continue
            width = centre * 0.008
            spectrum += strength * brightness[i] * np.exp(-0.5 * ((wave - centre) / width) ** 2)

        sigma = 0.15 * np.sqrt(np.abs(spectrum)) + 0.05 * brightness[i]
        flux[i] = spectrum + rng.normal(0.0, sigma)
        ivar[i] = 1.0 / sigma**2

        # Sky-line residuals and a chip gap: zero ivar, which becomes an
        # infinite uncertainty and therefore a gap in the drawn sigma trace.
        for centre in (5577.0, 6300.0, 6863.0):
            ivar[i, np.abs(wave - centre) < 3.0] = 0.0
        gap_start = rng.integers(n_pixels // 3, 2 * n_pixels // 3)
        ivar[i, gap_start : gap_start + 6] = 0.0

    catalog = np.zeros(
        n,
        dtype=[
            ("TARGETID", "i8"),
            ("Z", "f8"),
            ("SNR", "f4"),
            ("TARGET_RA", "f8"),
            ("TARGET_DEC", "f8"),
        ],
    )
    catalog["TARGETID"] = 39627000000000000 + np.arange(n, dtype=np.int64)
    catalog["Z"] = redshifts
    with np.errstate(invalid="ignore"):
        catalog["SNR"] = np.nanmedian(flux * np.sqrt(ivar), axis=1)
    catalog["TARGET_RA"] = rng.uniform(0.0, 360.0, size=n)
    catalog["TARGET_DEC"] = rng.uniform(-20.0, 80.0, size=n)

    with fitsio.FITS(str(out), "rw", clobber=True) as handle:
        handle.write(catalog, extname="CATALOG")
        handle.write(wave, extname="WAVELENGTH")
        handle.write(flux, extname="FLUX")
        handle.write(ivar, extname="IVAR")

    return out


def demo_id_list(path: str | Path) -> list[str]:
    """Read the TARGETIDs of a demo file, in row order."""
    import fitsio

    with fitsio.FITS(str(path)) as handle:
        ids: Any = handle[1].read(columns=["TARGETID"])["TARGETID"]
    return [str(int(value)) for value in ids]
