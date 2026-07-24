"""vitool — collaborative visual inspection of 1D astronomical spectra.

The public surface a project author touches is :mod:`vi.spec`::

    from vi.spec import PlotSpec, Trace, VLine, Readout
"""

from vi.spec import PlotSpec, Readout, Trace, VLine

__all__ = ["PlotSpec", "Readout", "Trace", "VLine"]
__version__ = "0.1.0"
