"""Fixtures that build whole synthetic projects, so no test needs real data."""

from __future__ import annotations

import textwrap
from collections.abc import Callable
from pathlib import Path

import pytest

from vi.config import ProjectConfig, load_project
from vi.demodata import write_demo_fits
from vi.indexing import build_index

GOOD_LOADER = """
import numpy as np

def load(object_id, ctx):
    row = ctx.index.lookup(object_id)
    handle = ctx.open(row.path)
    return {
        "wave": handle["WAVELENGTH"].read().astype(np.float64),
        "flux": handle["FLUX"][row.row, :][0].astype(np.float64),
        "ivar": handle["IVAR"][row.row, :][0].astype(np.float64),
        "z": float(row.meta["Z"]),
        "id": row.id,
    }
"""

GOOD_PLOTTER = """
import numpy as np
from vi.spec import PlotSpec, Readout, Trace, VLine

def plot(data):
    with np.errstate(divide="ignore"):
        sigma = np.where(data["ivar"] > 0, data["ivar"] ** -0.5, np.inf)
    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux"),
            Trace(x=data["wave"], y=sigma, label="sigma", color="#cc0000", alpha=0.4),
        ],
        vlines=[
            VLine(
                id="lya", x=1215.67 * (1 + data["z"]), label="Ly-alpha", draggable=True,
                readout=[
                    Readout(label="lambda_obs", expr="x", fmt=".2f"),
                    Readout(label="z", expr="x/1215.67 - 1", fmt=".4f"),
                    Readout(label="flux", trace="flux", fmt=".3g"),
                ],
            ),
        ],
        xlabel="wavelength", ylabel="flux",
    )
"""

GROUP_PLOTTER = """
import numpy as np
from vi.spec import GroupLine, PlotSpec, Readout, Trace, VGroup

QSO = [("Ly-alpha", 1215.67), ("C IV", 1549.48), ("Mg II", 2798.75)]
ABSORBER = [("C IV", 1549.48), ("Mg II", 2798.75)]

def plot(data):
    with np.errstate(divide="ignore"):
        sigma = np.where(data["ivar"] > 0, data["ivar"] ** -0.5, np.inf)
    readout = [Readout(label="z", expr="z", fmt=".4f"),
               Readout(label="lambda", expr="x", fmt=".2f"),
               Readout(label="flux", trace="flux", fmt=".3g")]
    return PlotSpec(
        traces=[
            Trace(x=data["wave"], y=data["flux"], label="flux"),
            Trace(x=data["wave"], y=sigma, label="sigma", color="#cc0000", alpha=0.4),
        ],
        groups=[
            VGroup(id="qso", z=data["z"], label="QSO", anchor="Ly-alpha",
                   lines=[GroupLine(rest=r, label=n) for n, r in QSO], readout=readout),
            VGroup(id="absorber", z=data["z"] * 0.6, label="Absorber", anchor="C IV",
                   lines=[GroupLine(rest=r, label=n) for n, r in ABSORBER], readout=readout),
        ],
        xlabel="wavelength", ylabel="flux",
    )
"""

DEFAULT_TOML = """
name = "{name}"

[data]
glob = "{data_path}"
table_hdu = 1
id_column = "TARGETID"
meta_columns = ["Z", "SNR"]
{extra_data}

[index]
path = "var/index.sqlite"

[[form.fields]]
name = "quality"
type = "radio"
options = ["good", "uncertain", "bad"]
shortcut = ["1", "2", "3"]

[[form.fields]]
name = "z_vi"
type = "number"
source = "vline:lya"
fmt = ".4f"
"""

ProjectFactory = Callable[..., ProjectConfig]


@pytest.fixture(scope="session")
def demo_fits(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A small synthetic spectra file, shared by the whole session."""
    path = tmp_path_factory.mktemp("data") / "demo.fits"
    return write_demo_fits(path, n=6, seed=7, n_pixels=400)


@pytest.fixture
def make_project(tmp_path: Path, demo_fits: Path) -> ProjectFactory:
    """Build a project directory and return its validated config.

    Keyword arguments override the loader source, the plotter source, extra
    ``[data]`` lines, or the whole ``project.toml``, so a test can construct a
    deliberately broken project in two lines.
    """

    def factory(
        name: str = "t",
        loader: str = GOOD_LOADER,
        plotter: str = GOOD_PLOTTER,
        extra_data: str = "",
        toml: str | None = None,
        index: bool = True,
    ) -> ProjectConfig:
        root = tmp_path / name
        root.mkdir(parents=True, exist_ok=True)
        (root / "loader.py").write_text(textwrap.dedent(loader))
        (root / "plotter.py").write_text(textwrap.dedent(plotter))
        (root / "project.toml").write_text(
            toml
            if toml is not None
            else DEFAULT_TOML.format(name=name, data_path=demo_fits, extra_data=extra_data)
        )
        config = load_project(root)
        if index:
            build_index(config)
        return config

    return factory
