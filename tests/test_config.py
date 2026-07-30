"""project.toml validation and the startup self-check.

A project that is wrong should say so before it serves a single object, not on
somebody's hundredth spectrum.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vi.app import StartupError, validate_project
from vi.config import ConfigError, ProjectConfig, load_project
from vi.plugin import ProjectRuntime

from .conftest import DEFAULT_TOML, GOOD_PLOTTER, GROUP_PLOTTER, ProjectFactory

MINIMAL = """
name = "t"
[data]
glob = "{data_path}"
id_column = "TARGETID"
"""


def test_minimal_config_is_enough(make_project: ProjectFactory, demo_fits: Path) -> None:
    config = make_project(toml=MINIMAL.format(data_path=demo_fits), index=False)
    assert config.data.table_hdu == 1
    assert config.data.meta_columns == ()
    assert config.index_path == config.root / "var" / "index.sqlite"
    # Spike clipping defaults on: measured over a sample of some 1500 survey
    # spectra it never hid a resolved feature, and the naive range wasted the
    # plot on most.
    assert config.plot.clip_outliers is True
    assert config.plot.clip_window == 5


def test_plot_section_overrides_the_clip(make_project: ProjectFactory, demo_fits: Path) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + (
        "\n[plot]\nclip_outliers = false\nclip_percentile = 2.0\n"
        "clip_headroom = 1.5\nclip_window = 9\n"
    )
    config = make_project(toml=toml, index=False)
    assert config.plot.clip_outliers is False
    assert config.plot.clip_percentile == 2.0
    assert config.plot.clip_headroom == 1.5
    assert config.plot.clip_window == 9


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("clip_outliers = 1", "must be true or false"),
        ("clip_percentile = 60", r"must be in \[0, 50\)"),
        ("clip_percentile = -1", r"must be in \[0, 50\)"),
        ("clip_headroom = -0.5", "must not be negative"),
        ("clip_window = 4", "positive odd integer"),
        ("clip_window = 0", "positive odd integer"),
        ("clip_windw = 5", "unknown key"),
    ],
)
def test_bad_plot_section_is_rejected(
    make_project: ProjectFactory, demo_fits: Path, mutation: str, message: str
) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + f"\n[plot]\n{mutation}\n"
    with pytest.raises(ConfigError, match=message):
        make_project(toml=toml, index=False)


def test_assignment_and_store_defaults(make_project: ProjectFactory, demo_fits: Path) -> None:
    config = make_project(toml=MINIMAL.format(data_path=demo_fits), index=False)
    assert config.assignment.inspections == 1
    assert config.assignment.order == "index"
    assert config.store.db == config.root / "var" / "vi.sqlite"
    assert config.store.log == config.root / "var" / "events.jsonl"


def test_batch_defaults(make_project: ProjectFactory, demo_fits: Path) -> None:
    config = make_project(toml=MINIMAL.format(data_path=demo_fits), index=False)
    assert config.batch.size == 20
    assert config.batch.max == 200
    # The lease follows the page's heartbeat, so this is how long silence is
    # tolerated before an inspector is presumed to have gone.
    assert config.batch.lease_grace_seconds == 90
    assert config.batch.idle_minutes == 120


def test_batch_section_is_parsed(make_project: ProjectFactory, demo_fits: Path) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + (
        "\n[batch]\nsize = 5\nmax = 50\nlease_grace_seconds = 45\nidle_minutes = 30\n"
    )
    config = make_project(toml=toml, index=False)
    assert (config.batch.size, config.batch.max) == (5, 50)
    assert config.batch.lease_grace_seconds == 45
    assert config.batch.idle_minutes == 30


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("lease_grace_seconds = 0", "positive integer"),
        ("lease_grace_seconds = -5", "positive integer"),
        ("lease_grace_seconds = 1.5", "positive integer"),
        # Browsers throttle a background tab's timers to roughly one a minute,
        # so a window under 30s would evict somebody for switching tabs.
        ("lease_grace_seconds = 10", "at least 30"),
        ("lease_grace = 90", "unknown key"),
        ("size = 300", "exceeds max"),
    ],
)
def test_bad_batch_section_is_rejected(
    make_project: ProjectFactory, demo_fits: Path, mutation: str, message: str
) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + f"\n[batch]\n{mutation}\n"
    with pytest.raises(ConfigError, match=message):
        make_project(toml=toml, index=False)


def test_assignment_section_is_parsed(make_project: ProjectFactory, demo_fits: Path) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + (
        '\n[assignment]\ninspections = 3\norder = "shuffle"\n'
        '\n[store]\ndb = "state/vi.sqlite"\nlog = "state/events.jsonl"\n'
    )
    config = make_project(toml=toml, index=False)
    assert config.assignment.inspections == 3
    assert config.assignment.order == "shuffle"
    assert config.store.log == config.root / "state" / "events.jsonl"


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ('[assignment]\ninspections = 0\n', "positive integer"),
        ('[assignment]\ninspections = -2\n', "positive integer"),
        ('[assignment]\ninspections = 1.5\n', "positive integer"),
        ('[assignment]\norder = "random"\n', 'must be "index" or "shuffle"'),
        ('[assignment]\ninspection = 2\n', "unknown key"),
        ('[store]\npath = "x"\n', "unknown key"),
    ],
)
def test_bad_assignment_or_store_is_rejected(
    make_project: ProjectFactory, demo_fits: Path, section: str, message: str
) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + "\n" + section
    with pytest.raises(ConfigError, match=message):
        make_project(toml=toml, index=False)


@pytest.mark.parametrize("key", ["r", "y", "c", "g", "u", "s", "b", "[", "]", "Enter"])
def test_a_shortcut_colliding_with_a_plot_key_is_rejected(
    make_project: ProjectFactory, demo_fits: Path, key: str
) -> None:
    # Silently doing two things at once would be much harder to notice than a
    # startup error, and one of the two things records a judgement.
    toml = MINIMAL.format(data_path=demo_fits) + (
        f'\n[[form.fields]]\nname="q"\ntype="radio"\noptions=["a","b"]\n'
        f'shortcut=["{key}","x"]\n'
    )
    with pytest.raises(ConfigError, match="is reserved by the plot"):
        make_project(toml=toml, index=False)


def test_two_fields_may_not_claim_the_same_shortcut(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + (
        '\n[[form.fields]]\nname="a"\ntype="radio"\noptions=["x"]\nshortcut=["1"]\n'
        '\n[[form.fields]]\nname="b"\ntype="radio"\noptions=["y"]\nshortcut=["1"]\n'
    )
    with pytest.raises(ConfigError, match="already used by field 'a'"):
        make_project(toml=toml, index=False)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ('meta_colums = ["Z"]', "unknown key"),
        ("table_hdu = -1", "non-negative integer"),
        ('id_list = "nope.txt"', "does not exist"),
    ],
)
def test_bad_data_section_is_rejected(
    make_project: ProjectFactory, demo_fits: Path, mutation: str, message: str
) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + mutation + "\n"
    with pytest.raises(ConfigError, match=message):
        make_project(toml=toml, index=False)


def test_missing_data_file_is_rejected(make_project: ProjectFactory) -> None:
    toml = MINIMAL.format(data_path="/nowhere/at/all.fits")
    with pytest.raises(ConfigError, match="does not exist"):
        make_project(toml=toml, index=False)


def test_glob_matching_nothing_is_rejected(make_project: ProjectFactory, tmp_path: Path) -> None:
    toml = MINIMAL.format(data_path=str(tmp_path / "*.fits"))
    with pytest.raises(ConfigError, match="matched no files"):
        make_project(toml=toml, index=False)


def test_missing_plotter_is_rejected(tmp_path: Path, demo_fits: Path) -> None:
    root = tmp_path / "broken"
    root.mkdir()
    (root / "project.toml").write_text(MINIMAL.format(data_path=demo_fits))
    (root / "loader.py").write_text("def load(object_id, ctx): return {}\n")
    with pytest.raises(ConfigError, match=r"plotter\.py does not exist"):
        load_project(root)


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ('[[form.fields]]\nname="q"\ntype="radio"\n', "radio field needs options"),
        (
            '[[form.fields]]\nname="q"\ntype="radio"\noptions=["a","b"]\nshortcut=["1"]\n',
            "1 shortcuts for 2 options",
        ),
        ('[[form.fields]]\nname="q"\ntype="slider"\n', "unknown type"),
        ('[[form.fields]]\nname="q"\ntype="number"\nsource="lya"\n', 'source must look like'),
        ('[[form.fields]]\nname="q"\ntype="number"\nfmt=".4q"\n', "unsupported format spec"),
        (
            '[[form.fields]]\nname="q"\ntype="text"\n[[form.fields]]\nname="q"\ntype="text"\n',
            "duplicate field name",
        ),
    ],
)
def test_bad_form_field_is_rejected(
    make_project: ProjectFactory, demo_fits: Path, field: str, message: str
) -> None:
    toml = MINIMAL.format(data_path=demo_fits) + "\n" + field
    with pytest.raises(ConfigError, match=message):
        make_project(toml=toml, index=False)


def test_startup_check_rejects_a_form_bound_to_a_missing_vline(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    toml = DEFAULT_TOML.format(name="t", data_path=demo_fits, extra_data="").replace(
        'source = "vline:lya"', 'source = "vline:ghost"'
    )
    config = make_project(toml=toml)
    runtime = ProjectRuntime(config)
    try:
        with pytest.raises(StartupError, match="has no such vline"):
            validate_project(runtime)
    finally:
        runtime.close()


def test_startup_check_rejects_a_binding_with_nothing_to_derive(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    plotter = GOOD_PLOTTER.replace(
        'Readout(label="lambda_obs", expr="x", fmt=".2f"),', ""
    ).replace('Readout(label="z", expr="x/1215.67 - 1", fmt=".4f"),', "")
    config = make_project(plotter=plotter)
    runtime = ProjectRuntime(config)
    try:
        with pytest.raises(StartupError, match="no readout with an expr"):
            validate_project(runtime)
    finally:
        runtime.close()


def test_startup_check_rejects_an_empty_index(
    make_project: ProjectFactory, demo_fits: Path, tmp_path: Path
) -> None:
    config = make_project()
    from vi.db import open_index

    with open_index(config.index_path) as conn:
        conn.execute("DELETE FROM objects")
        conn.commit()

    runtime = ProjectRuntime(config)
    try:
        with pytest.raises(StartupError, match="contains no objects"):
            validate_project(runtime)
    finally:
        runtime.close()


GROUP_TOML = """
name = "t"
[data]
glob = "{data_path}"
id_column = "TARGETID"
meta_columns = ["Z"]

[[form.fields]]
name = "z_vi"
type = "number"
source = "{source}"
fmt = ".4f"
"""


def test_a_form_field_may_bind_to_a_group(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    config = make_project(
        plotter=GROUP_PLOTTER,
        toml=GROUP_TOML.format(data_path=demo_fits, source="group:qso"),
    )
    assert config.form[0].source == "group:qso"
    runtime = ProjectRuntime(config)
    try:
        validate_project(runtime)
    finally:
        runtime.close()


def test_startup_check_rejects_a_form_bound_to_a_missing_group(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    config = make_project(
        plotter=GROUP_PLOTTER,
        toml=GROUP_TOML.format(data_path=demo_fits, source="group:ghost"),
    )
    runtime = ProjectRuntime(config)
    try:
        with pytest.raises(StartupError, match="has no such group"):
            validate_project(runtime)
    finally:
        runtime.close()


def test_a_group_id_is_not_reachable_through_the_vline_namespace(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    # Groups and vlines share an id namespace in the spec, but a binding still
    # has to name the right kind: "vline:qso" must not silently find the group.
    config = make_project(
        plotter=GROUP_PLOTTER,
        toml=GROUP_TOML.format(data_path=demo_fits, source="vline:qso"),
    )
    runtime = ProjectRuntime(config)
    try:
        with pytest.raises(StartupError, match="has no such vline"):
            validate_project(runtime)
    finally:
        runtime.close()


def test_startup_check_passes_for_a_healthy_project(make_project: ProjectFactory) -> None:
    runtime = ProjectRuntime(make_project())
    try:
        validate_project(runtime)
    finally:
        runtime.close()


# --------------------------------------------------------------------------
# required fields, and the auto-advance mode they gate
# --------------------------------------------------------------------------

FORM_TOML = """
name = "t"
[data]
glob = "{data_path}"
id_column = "TARGETID"
{form}
"""


def _form_project(
    make_project: ProjectFactory, demo_fits: Path, form: str
) -> ProjectConfig:
    return make_project(toml=FORM_TOML.format(data_path=demo_fits, form=form), index=False)


RADIO_AND_NUMBER = """
[[form.fields]]
name = "quality"
type = "radio"
options = ["good", "bad"]

[[form.fields]]
name = "z_vi"
type = "number"
"""


def test_required_defaults_to_radio_only(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    """Existing projects keep the rule the form has always enforced."""
    config = _form_project(make_project, demo_fits, RADIO_AND_NUMBER)
    assert [(f.name, f.required) for f in config.form] == [("quality", True), ("z_vi", False)]


def test_a_field_may_declare_itself_required(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    config = _form_project(
        make_project,
        demo_fits,
        RADIO_AND_NUMBER + '\nrequired = true\n',
    )
    assert [(f.name, f.required) for f in config.form] == [("quality", True), ("z_vi", True)]


def test_a_radio_may_opt_out_of_being_required(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    config = _form_project(
        make_project,
        demo_fits,
        """
[[form.fields]]
name = "quality"
type = "radio"
options = ["good", "bad"]
required = false
""",
    )
    assert config.form[0].required is False


def test_auto_advance_defaults_off(make_project: ProjectFactory, demo_fits: Path) -> None:
    """It records without asking, so it is never on by accident."""
    config = _form_project(make_project, demo_fits, RADIO_AND_NUMBER)
    assert config.auto_advance is False


def test_auto_advance_can_be_turned_on(make_project: ProjectFactory, demo_fits: Path) -> None:
    config = _form_project(
        make_project, demo_fits, "\n[form]\nauto_advance = true\n" + RADIO_AND_NUMBER
    )
    assert config.auto_advance is True


def test_auto_advance_without_any_required_field_is_rejected(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    """Nothing to wait for means every source is already 'answered'.

    The page would then record and advance the moment anybody touched anything,
    which is not a mode worth shipping; refuse the configuration instead.
    """
    with pytest.raises(ConfigError, match="no field is required"):
        _form_project(
            make_project,
            demo_fits,
            """
[form]
auto_advance = true

[[form.fields]]
name = "note"
type = "text"
""",
        )


def test_a_checkbox_cannot_be_required(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    """Unticked is an answer, so there would be nothing to wait for."""
    with pytest.raises(ConfigError, match="checkbox cannot be required"):
        _form_project(
            make_project,
            demo_fits,
            """
[[form.fields]]
name = "flagged"
type = "checkbox"
required = true
""",
        )


@pytest.mark.parametrize(
    ("form", "message"),
    [
        (
            "\n[form]\nauto_advance = \"yes\"\n" + RADIO_AND_NUMBER,
            "auto_advance must be true or false",
        ),
        (
            "\n[form]\nadvance = true\n" + RADIO_AND_NUMBER,
            "unknown key",
        ),
        (
            """
[[form.fields]]
name = "quality"
type = "radio"
options = ["good", "bad"]
required = "yes"
""",
            "required must be true or false",
        ),
    ],
)
def test_bad_form_options_are_rejected(
    make_project: ProjectFactory, demo_fits: Path, form: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _form_project(make_project, demo_fits, form)
