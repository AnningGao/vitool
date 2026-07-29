"""vitool — collaborative visual inspection of 1D astronomical spectra.

The public surface a project author touches is :mod:`vi.spec`::

    from vi.spec import PlotSpec, Trace, VLine, Readout
"""

from vi.spec import GroupLine, Panel, PlotSpec, Readout, Trace, VGroup, VLine

__all__ = ["GroupLine", "Panel", "PlotSpec", "Readout", "Trace", "VGroup", "VLine"]
__version__ = "0.1.0"
