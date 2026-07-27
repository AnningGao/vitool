"""The documentation, checked against the code it documents.

Documentation rots silently: a config key is added, the reference page is not,
and nobody notices until somebody follows the page and it does not work. These
tests make that a build failure instead.

They are deliberately shallow. They cannot check that a sentence is true, only
that every key, command and class a reader might look up is at least mentioned,
and that no link points at a file that does not exist.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from vi.cli import build_parser

ROOT = Path(__file__).parents[1]
DOCS = ROOT / "docs"


def markdown_files() -> list[Path]:
    return [ROOT / "README.md", *sorted(DOCS.rglob("*.md"))]


# --------------------------------------------------------------------------
# links
# --------------------------------------------------------------------------

# [text](target) where target is not http(s):, mailto: or a bare #anchor.
LINK = re.compile(r"\[[^\]]*\]\((?!https?:|mailto:|#)([^)]+)\)")


def test_no_broken_internal_links() -> None:
    """Every relative link resolves to a file that exists.

    This is what catches a documentation reorganisation going wrong — the moment
    a page moves, every link to it is a promise the repository no longer keeps.
    """
    broken: list[str] = []
    for source in markdown_files():
        for target in LINK.findall(source.read_text()):
            path = target.split("#", 1)[0]
            if not path:  # a pure anchor into the same page
                continue
            if not (source.parent / path).resolve().exists():
                broken.append(f"{source.relative_to(ROOT)} -> {target}")
    assert not broken, "broken links:\n  " + "\n  ".join(broken)


def test_the_link_scan_actually_finds_links() -> None:
    """Guard against the regex rotting into something that matches nothing,
    which would make the check above pass for the wrong reason."""
    found = sum(len(LINK.findall(f.read_text())) for f in markdown_files())
    assert found > 50, f"only {found} internal links found; the pattern has rotted"


# --------------------------------------------------------------------------
# reference pages against the code
# --------------------------------------------------------------------------


def config_keys() -> set[str]:
    """Every key `project.toml` accepts, read out of the parser itself.

    Taken from the `allowed={...}` sets in vi/config.py rather than a hand-kept
    list, so a new key cannot be added without this noticing.
    """
    tree = ast.parse((ROOT / "vi" / "config.py").read_text())
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg == "allowed" and isinstance(kw.value, ast.Set):
                keys.update(
                    e.value for e in kw.value.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                )
    return keys


def test_the_config_key_scan_works() -> None:
    keys = config_keys()
    assert {"glob", "id_column", "inspections", "lease_grace_seconds"} <= keys
    assert len(keys) > 25, f"only found {len(keys)} config keys; the scan has rotted"


def test_every_config_key_is_documented() -> None:
    documented = (DOCS / "reference" / "project-toml.md").read_text()
    missing = sorted(key for key in config_keys() if key not in documented)
    assert not missing, (
        f"accepted by vi/config.py but absent from reference/project-toml.md: {missing}"
    )


def cli_commands() -> set[str]:
    """Every subcommand, from the parser rather than a grep.

    A grep misses `rebuild` and `rebuild-log`, whose `add_parser` calls wrap
    across lines — which is exactly how an undocumented command hides.
    """
    parser = build_parser()
    actions = [a for a in parser._actions if hasattr(a, "choices") and a.choices]
    return set(actions[0].choices) if actions else set()


def test_the_cli_scan_works() -> None:
    commands = cli_commands()
    assert {"index", "serve", "rebuild", "rebuild-log", "demo-data"} <= commands


def test_every_command_is_documented() -> None:
    documented = (DOCS / "reference" / "cli.md").read_text()
    missing = sorted(f"vitool {c}" for c in cli_commands() if f"vitool {c}" not in documented)
    assert not missing, f"absent from reference/cli.md: {missing}"


def spec_classes() -> set[str]:
    """The public dataclasses a plotter.py imports from vi.spec."""
    tree = ast.parse((ROOT / "vi" / "spec.py").read_text())
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and not node.name.startswith("_")
        and not node.name.endswith("Error")
    }


def test_every_spec_class_is_documented() -> None:
    documented = (DOCS / "reference" / "plotspec.md").read_text()
    missing = sorted(name for name in spec_classes() if f"`{name}`" not in documented)
    assert not missing, f"absent from reference/plotspec.md: {missing}"


# --------------------------------------------------------------------------
# structure
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "page",
    [
        "README.md",
        "tutorial/1-first-run.md",
        "tutorial/2-your-own-data.md",
        "tutorial/3-first-campaign.md",
        "guides/deploying.md",
        "guides/backups.md",
        "guides/security.md",
        "guides/troubleshooting.md",
        "reference/project-toml.md",
        "reference/plotspec.md",
        "reference/cli.md",
        "reference/keyboard.md",
        "reference/glossary.md",
        "explanation/architecture.md",
        "explanation/the-record.md",
        "explanation/original-spec.md",
        "contributing/development.md",
        "contributing/manual-checks.md",
    ],
)
def test_the_documented_page_exists(page: str) -> None:
    path = DOCS / page
    assert path.is_file(), f"docs/{page} is missing"
    assert len(path.read_text().strip()) > 200, f"docs/{page} is a stub"


def test_every_adr_is_listed_in_the_index() -> None:
    """A decision record nobody can find is a decision nobody knows about.

    Adding an ADR and forgetting to index it is easy and invisible — the
    directory link still resolves, so nothing else here would notice.
    """
    index = (DOCS / "README.md").read_text()
    missing = sorted(
        adr.name for adr in DOCS.glob("adr/*.md") if adr.name not in index
    )
    assert not missing, f"not linked from docs/README.md: {missing}"


def test_the_adr_scan_finds_them_all() -> None:
    assert len(list(DOCS.glob("adr/*.md"))) >= 5


def test_the_readme_stays_short() -> None:
    """The README is a front door, not the manual.

    It grew to 800 lines once, which is how the documentation came to be split
    up in the first place. This is a blunt guard against that happening again.
    """
    lines = len((ROOT / "README.md").read_text().splitlines())
    assert lines < 150, f"README.md is {lines} lines; move detail into docs/"


def test_the_readme_points_at_the_docs() -> None:
    readme = (ROOT / "README.md").read_text()
    assert "docs/tutorial/1-first-run.md" in readme, "a new reader needs the way in"
    assert "docs/guides/deploying.md" in readme
