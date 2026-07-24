"""Index building: selection, ordering, metadata, and the loud failures."""

from __future__ import annotations

from pathlib import Path

import pytest

from vi.config import load_project
from vi.demodata import demo_id_list
from vi.indexing import IndexError_, ObjectIndex, build_index, read_id_list
from vi.spec import PlotSpec

from .conftest import DEFAULT_TOML, GOOD_LOADER, GOOD_PLOTTER, ProjectFactory


def test_every_row_is_indexed_by_default(make_project: ProjectFactory, demo_fits: Path) -> None:
    config = make_project()
    index = ObjectIndex(config.index_path)
    assert index.count() == len(demo_id_list(demo_fits))
    index.close()


def test_meta_columns_are_copied_into_the_index(make_project: ProjectFactory) -> None:
    config = make_project()
    index = ObjectIndex(config.index_path)
    row = index.at(0)
    assert set(row.meta) == {"Z", "SNR"}
    assert 2.0 < row.meta["Z"] < 3.4
    assert row.hdu == 1
    assert row.row == 0
    index.close()


def test_id_list_selects_and_orders(
    make_project: ProjectFactory, demo_fits: Path, tmp_path: Path
) -> None:
    all_ids = demo_id_list(demo_fits)
    chosen = [all_ids[4], all_ids[1], all_ids[3]]

    config = make_project(index=False)
    (config.root / "targets.txt").write_text("# a campaign list\n" + "\n".join(chosen) + "\n")
    (config.root / "project.toml").write_text(
        DEFAULT_TOML.format(
            name="t", data_path=demo_fits, extra_data='id_list = "targets.txt"'
        )
    )
    config = load_project(config.root)
    assert build_index(config) == 3

    index = ObjectIndex(config.index_path)
    assert [index.at(i).id for i in range(3)] == chosen
    # order_index follows the list, not the file: rank order is the point of it.
    assert index.at(0).row == 4
    index.close()


def test_id_absent_from_the_data_is_an_error(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    config = make_project(index=False)
    (config.root / "targets.txt").write_text(f"{demo_id_list(demo_fits)[0]}\n999999999\n")
    (config.root / "project.toml").write_text(
        DEFAULT_TOML.format(name="t", data_path=demo_fits, extra_data='id_list = "targets.txt"')
    )
    config = load_project(config.root)
    with pytest.raises(IndexError_, match="not in the data: 999999999"):
        build_index(config)


def test_duplicate_id_in_the_list_is_an_error(tmp_path: Path) -> None:
    listing = tmp_path / "targets.txt"
    listing.write_text("a\nb\na\n")
    with pytest.raises(IndexError_, match="duplicate id 'a'"):
        read_id_list(listing)


def test_missing_column_names_what_is_available(
    make_project: ProjectFactory, demo_fits: Path
) -> None:
    toml = DEFAULT_TOML.format(name="t", data_path=demo_fits, extra_data="").replace(
        'meta_columns = ["Z", "SNR"]', 'meta_columns = ["Z", "NOPE"]'
    )
    config = make_project(toml=toml, index=False)
    with pytest.raises(IndexError_, match="no column\\(s\\) NOPE"):
        build_index(config)


def test_reindexing_replaces_rather_than_appends(make_project: ProjectFactory) -> None:
    config = make_project()
    first = build_index(config)
    second = build_index(config)
    assert first == second
    index = ObjectIndex(config.index_path)
    assert index.count() == second
    assert index.meta()["count"] == str(second)
    index.close()


def test_lookup_and_at_agree(make_project: ProjectFactory) -> None:
    config = make_project()
    index = ObjectIndex(config.index_path)
    row = index.at(2)
    assert index.lookup(row.id) == row
    with pytest.raises(KeyError):
        index.lookup("no-such-object")
    with pytest.raises(KeyError):
        index.at(9999)
    index.close()


def test_loader_reads_the_row_the_index_points_at(make_project: ProjectFactory) -> None:
    from vi.plugin import ProjectRuntime

    config = make_project(loader=GOOD_LOADER, plotter=GOOD_PLOTTER)
    runtime = ProjectRuntime(config)
    try:
        row = runtime.index.at(3)
        rendered = runtime.render_blocking(row.id)
        assert rendered.ok
        assert isinstance(rendered.meta["vlines"][0]["x"], float)
        # The vline sits at Ly-alpha for this row's redshift, not another row's.
        assert rendered.meta["vlines"][0]["x"] == pytest.approx(
            1215.67 * (1 + row.meta["Z"]), rel=1e-9
        )
    finally:
        runtime.close()


def test_plotspec_is_the_documented_public_import() -> None:
    import vi

    assert vi.PlotSpec is PlotSpec
