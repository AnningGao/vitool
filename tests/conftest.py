"""Fixtures that build whole synthetic projects, so no test needs real data."""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.auth import hash_password
from vi.config import ProjectConfig, load_project
from vi.demodata import write_demo_fits
from vi.indexing import ObjectIndex, build_index
from vi.store import RuntimeStore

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

# A grid: flux above, sigma below, one wavelength axis between them — and a
# group whose two lines live in different panels, which is the arrangement that
# has no single-axis equivalent.
PANEL_PLOTTER = """
import numpy as np
from vi.spec import GroupLine, Panel, PlotSpec, Readout, Trace, VGroup, VLine

def plot(data):
    with np.errstate(divide="ignore"):
        sigma = np.where(data["ivar"] > 0, data["ivar"] ** -0.5, np.inf)
    return PlotSpec(
        panels=[
            Panel(traces=[Trace(x=data["wave"], y=data["flux"], label="flux")], ylabel="flux"),
            Panel(
                traces=[Trace(x=data["wave"], y=sigma, label="sigma", color="#cc0000")],
                ylabel="sigma", height=0.4,
            ),
        ],
        vlines=[
            VLine(
                id="lya", x=1215.67 * (1 + data["z"]), label="Ly-alpha", draggable=True,
                readout=[
                    Readout(label="lambda_obs", expr="x", fmt=".2f"),
                    Readout(label="z", expr="x/1215.67 - 1", fmt=".4f"),
                    Readout(label="sigma", trace="sigma", fmt=".3g"),
                ],
            ),
        ],
        groups=[
            VGroup(
                id="qso", z=data["z"], label="QSO", anchor="Ly-alpha",
                lines=[
                    GroupLine(rest=1215.67, label="Ly-alpha", panels=[0]),
                    GroupLine(rest=1549.48, label="C IV", panels=[1]),
                ],
                readout=[Readout(label="z", expr="z", fmt=".4f")],
            ),
        ],
        xlabel="wavelength",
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

# Nothing is allocated when a project is created or an account is added: work is
# handed out only when somebody asks for a batch. Tests that want to inspect
# something therefore have to take one first, exactly as an inspector does.
WHOLE_CAMPAIGN = 1000


@contextmanager
def open_client(config: ProjectConfig, size: int = WHOLE_CAMPAIGN) -> Iterator[TestClient]:
    """A signed-out client (``--no-auth``) already holding a batch.

    The default takes the whole campaign, which is what the single-user Phase 2
    tests assume; pass a smaller size to exercise batch boundaries.
    """
    with TestClient(create_app(config.root)) as client:
        client.post("/api/batch", json={"size": size})
        yield client


@contextmanager
def signed_in(
    app: FastAPI, name: str, password: str, size: int = WHOLE_CAMPAIGN
) -> Iterator[TestClient]:
    """A client logged in as a real account, holding a batch.

    Deliberately not ``with TestClient(app)``: entering that context runs the
    application's lifespan, and *leaving* it closes the store. Two inspectors
    signed in at once — which is the whole point of these tests — would then
    have the first to finish shut the database under the second. The `app`
    fixture owns teardown instead.
    """
    client = TestClient(app)
    response = client.post(
        "/api/login", json={"name": name, "password": password, "batch_size": size}
    )
    assert response.status_code == 200, response.text
    try:
        yield client
    finally:
        # Sign out rather than merely dropping the client: closing a browser
        # leaves the session (and, until the heartbeat has been silent for
        # `lease_grace_seconds`, its lease) alive server-side. Realistic, but not
        # what a test that has finished with an inspector means, and no test
        # should have to wait out a grace window to free the pool.
        client.post("/api/logout")
        client.close()


def make_users(config: ProjectConfig, *users: tuple[str, str]) -> None:
    """Create accounts with passwords, the way ``vitool adduser`` does.

    Each name doubles as its password, so tests read as ``signed_in(app, "ana",
    "ana")`` without a table of credentials to keep in step.
    """
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    try:
        for name, role in users:
            store.ensure_user(name, role=role, password_hash=hash_password(name))
    finally:
        store.close()
        index.close()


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
