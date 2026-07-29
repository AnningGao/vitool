"""The deployment files, and the two code paths a deployment depends on.

None of this can prove the tool deploys — that needs a real server, a real
domain and a real bucket, and lives in the manual checks
(``docs/contributing/manual-checks.md``). What it can prove is that the files are
internally consistent and refer to things that exist, which is
where the mistakes in config files actually are: a flag that was renamed, a port
that only matches in one of two files, a dependency nobody declared.
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from vi.app import create_app
from vi.cli import build_parser
from vi.indexing import ObjectIndex
from vi.store import RuntimeStore, rebuild_from_log, write_log_from_db

from .conftest import ProjectFactory, make_users

ROOT = Path(__file__).parents[1]
DEPLOY = ROOT / "deploy"


def read(name: str) -> str:
    return (DEPLOY / name).read_text()


# --------------------------------------------------------------------------
# dependencies
# --------------------------------------------------------------------------

# Import name to the distribution that provides it, for the cases where they
# differ. `import argon2` comes from `argon2-cffi`, which is exactly the kind of
# mismatch that hides a missing dependency.
DISTRIBUTION = {"argon2": "argon2-cffi"}


def catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(
        isinstance(n, ast.Name) and n.id in ("ImportError", "ModuleNotFoundError", "Exception")
        for n in names
    )


def optional_imports(tree: ast.AST) -> set[ast.stmt]:
    """Imports inside a ``try`` that handles ImportError.

    Those are soft dependencies by construction — `pyarrow` for Parquet export
    is one — and the code already has an answer for their absence. Recognising
    them structurally keeps this check honest: adding a new hard dependency can
    never be waved through by editing an allowlist.
    """
    guarded: set[ast.stmt] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try) and any(catches_import_error(h) for h in node.handlers):
            for statement in node.body:
                for child in ast.walk(statement):
                    if isinstance(child, ast.Import | ast.ImportFrom):
                        guarded.add(child)
    return guarded


def top_level_imports(tree: ast.AST) -> set[str]:
    """Every module this code needs at import time, optional ones excluded."""
    guarded = optional_imports(tree)
    names: set[str] = set()
    for node in ast.walk(tree):
        if node in guarded:
            continue
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_an_optional_import_is_recognised_as_optional() -> None:
    """The escape hatch above must not be a hole big enough to drive through."""
    guarded = ast.parse("try:\n import pyarrow\nexcept ImportError:\n pyarrow = None\n")
    assert top_level_imports(guarded) == set()
    assert top_level_imports(ast.parse("import pyarrow\n")) == {"pyarrow"}
    # A try that handles something else does not make its imports optional.
    other = ast.parse("try:\n import pyarrow\nexcept ValueError:\n pass\n")
    assert top_level_imports(other) == {"pyarrow"}


def test_every_third_party_import_is_a_declared_dependency() -> None:
    """A fresh `pip install .` must produce a working server.

    This is not hypothetical: `argon2-cffi` was missing from the dependency list
    for the whole of Phase 3. Everything worked in the development environment,
    which happened to have it, and the failure would have surfaced on a new
    machine as a 500 on the first sign-in — after the deployment looked
    successful.
    """
    declared = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    # "uvicorn[standard]>=0.27" -> "uvicorn"
    names = {re.split(r"[><=!\[;\s]", spec, maxsplit=1)[0].lower() for spec in declared}

    imported: set[str] = set()
    for source in sorted(ROOT.glob("vi/**/*.py")):
        imported |= top_level_imports(ast.parse(source.read_text()))

    third_party = {
        name
        for name in imported
        if name not in sys.stdlib_module_names and name != "vi"
    }
    missing = {
        name for name in third_party if DISTRIBUTION.get(name, name).lower() not in names
    }
    assert not missing, (
        f"imported but not declared in pyproject.toml: {sorted(missing)} — "
        "a fresh install would fail at runtime"
    )


# --------------------------------------------------------------------------
# the systemd unit
# --------------------------------------------------------------------------


def exec_start(unit: str) -> list[str]:
    """The ExecStart command of a unit, with line continuations joined."""
    text = read(unit).replace("\\\n", " ")
    lines = [line for line in text.splitlines() if line.startswith("ExecStart=")]
    assert lines, f"{unit} has no ExecStart"
    return lines[0][len("ExecStart=") :].split()


def test_the_unit_invokes_a_command_line_the_cli_accepts() -> None:
    """The unit is the only caller of `vitool serve` nobody runs by hand.

    A renamed flag would be caught immediately anywhere else and here only by
    the service failing to start on the server, which is the worst place to
    find out.
    """
    argv = exec_start("vitool.service")[1:]  # drop the interpreter path
    argv = [arg.replace("@PROJECT@", "demo") for arg in argv]
    args = build_parser().parse_args(argv)
    assert args.command == "serve"
    assert args.host == "127.0.0.1", "the app must not be reachable except through Caddy"
    assert args.port == 8000


def test_the_unit_may_only_write_the_project_var_directory() -> None:
    unit = read("vitool.service")
    assert "ProtectSystem=strict" in unit
    writable = re.findall(r"^ReadWritePaths=(.+)$", unit, re.M)
    assert writable == ["/srv/vitool/projects/@PROJECT@/var"], writable


def test_the_unit_does_not_run_as_root() -> None:
    assert "User=vitool\n" in read("vitool.service")


# --------------------------------------------------------------------------
# cross-file agreement
# --------------------------------------------------------------------------


def test_caddy_proxies_to_the_port_the_service_binds() -> None:
    """Two files, one number. They are edited months apart."""
    served = exec_start("vitool.service")
    port = served[served.index("--port") + 1]
    proxied = re.search(r"reverse_proxy\s+127\.0\.0\.1:(\d+)", read("Caddyfile"))
    assert proxied is not None, "the Caddyfile does not proxy to loopback"
    assert proxied.group(1) == port


def test_the_timer_and_the_backup_service_refer_to_each_other() -> None:
    assert "Unit=vitool-backup.service" in read("vitool-backup.timer")
    assert (DEPLOY / "vitool-backup.service").is_file()


def test_the_backup_snapshots_under_the_same_lock_the_writer_takes() -> None:
    """A copy taken without the lock can catch a half-written line.

    `EventLog.append` holds an exclusive flock on the log; the backup takes a
    shared one, which excludes the writer but not other readers, and copies
    locally before uploading so an inspector's submit never waits on the
    network.
    """
    service = read("vitool-backup.service")
    assert "flock --shared" in service
    lock_at = service.index("flock --shared")
    upload_at = service.index("aws s3 cp")
    assert lock_at < upload_at, "the snapshot must be taken before the upload"
    assert "aws s3 cp /tmp/events.jsonl.snapshot" in service, (
        "upload the snapshot, not the live file"
    )


@pytest.mark.parametrize(
    "name",
    [
        "Caddyfile",
        "vitool.service",
        "litestream.yml",
        "vitool-backup.service",
        "vitool-backup.timer",
        "install.sh",
    ],
)
def test_the_deploy_files_exist_and_say_something(name: str) -> None:
    path = DEPLOY / name
    assert path.is_file(), f"deploy/{name} is missing"
    assert len(path.read_text().strip()) > 100


# --------------------------------------------------------------------------
# the installer
# --------------------------------------------------------------------------


def test_the_installer_allows_ssh_before_enabling_the_firewall() -> None:
    """Get this backwards and you are locked out of the server you just rented.

    `ufw enable` drops connections that no rule permits, including the SSH
    session running the script.
    """
    script = read("install.sh")
    allow = script.index("ufw allow OpenSSH")
    enable = script.index("ufw --force enable")
    assert allow < enable, "ufw enable must come after the SSH rule"


def test_the_installer_never_overwrites_the_record() -> None:
    """Re-running the installer must not touch var/: that is where the campaign
    lives, and the whole point of the script being safe to re-run."""
    script = read("install.sh")
    rsync = script[script.index("rsync -a") : script.index('"$REPO_DIR/" "$INSTALL_DIR/"')]
    assert "--exclude 'var/'" in rsync
    assert "--exclude 'projects/*/var/'" in rsync


def test_the_installer_is_valid_bash() -> None:
    result = subprocess.run(
        ["bash", "-n", str(DEPLOY / "install.sh")], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed")
def test_the_installer_is_shellcheck_clean() -> None:
    result = subprocess.run(
        ["shellcheck", str(DEPLOY / "install.sh")], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd is not available")
def test_the_units_parse(tmp_path: Path) -> None:
    for name in ("vitool.service", "vitool-backup.service", "vitool-backup.timer"):
        (tmp_path / name).write_text(read(name).replace("@PROJECT@", "demo"))
    result = subprocess.run(
        ["systemd-analyze", "verify", str(tmp_path / "vitool-backup.timer")],
        capture_output=True,
        text=True,
        check=False,
    )
    # Complaints about other units already on this machine are not ours.
    ours = [
        line for line in result.stderr.splitlines()
        if "vitool-backup" in line or "vitool.service" in line
    ]
    assert not ours, "\n".join(ours)


# --------------------------------------------------------------------------
# /healthz
# --------------------------------------------------------------------------


def test_healthz_answers_without_a_session(make_project: ProjectFactory) -> None:
    config = make_project()
    make_users(config, ("ana", "inspector"))
    app = create_app(config.root, auth_required=True)
    try:
        response = TestClient(app).get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
    finally:
        app.state.store.close()
        app.state.runtime.close()


def test_healthz_leaks_nothing(make_project: ProjectFactory) -> None:
    """It is the one route a stranger can reach, so it may say only that the
    process is alive — not what campaign this is or how big it is."""
    config = make_project(name="secret-survey")
    app = create_app(config.root, auth_required=True)
    try:
        body = TestClient(app).get("/healthz").text
    finally:
        app.state.store.close()
        app.state.runtime.close()
    assert "secret-survey" not in body
    for leak in ("object", "count", "version", "path", "user"):
        assert leak not in body.lower()


# --------------------------------------------------------------------------
# vitool rebuild-log — the restore path
# --------------------------------------------------------------------------


@pytest.fixture
def campaign(make_project: ProjectFactory):  # type: ignore[no-untyped-def]
    """A project with a few events of every kind in its log."""
    from vi import batch

    config = make_project()
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    ana = store.ensure_user("ana", role="inspector")
    held = batch.allocate(store.conn, ana.id, config, 3).object_ids
    store.record_submit(ana, held[0], {"quality": "good", "z_vi": 2.5})
    store.record_skip(ana, held[1], "too noisy")
    store.record_submit(ana, held[2], {"quality": "bad", "z_vi": 1.0})
    store.record_revert(ana, held[2])
    store.set_password("ana", "$argon2id$fake")
    try:
        yield config, store
    finally:
        store.close()
        index.close()


def test_rebuild_log_reproduces_the_log_byte_for_byte(campaign, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """The database really does hold everything the log holds.

    If this ever fails, the restore procedure is unsound: reconstructing the log
    from a restored database would produce something subtly different from what
    was originally appended.
    """
    config, _store = campaign
    original = Path(config.store.log).read_bytes()

    written = tmp_path / "events.jsonl"
    count = write_log_from_db(config.store.db, written)

    assert count == len(original.decode().strip().splitlines())
    assert written.read_bytes() == original


def test_rebuild_log_survives_a_round_trip_through_rebuild(campaign, tmp_path: Path) -> None:  # type: ignore[no-untyped-def]
    """log -> vitool rebuild -> vitool rebuild-log is the identity."""
    config, _store = campaign
    original = Path(config.store.log).read_bytes()

    rebuilt_db = tmp_path / "rebuilt.sqlite"
    rebuild_from_log(config.store.log, rebuilt_db)
    written = tmp_path / "back.jsonl"
    write_log_from_db(rebuilt_db, written)

    assert written.read_bytes() == original


def restore_with_a_stale_log(config, store, missing: int = 2) -> int:  # type: ignore[no-untyped-def]
    """Recreate the state a disaster recovery leaves behind.

    Litestream replicates vi.sqlite continuously while the log is copied once a
    minute, so after a restore the database can hold judgements the log does
    not. Truncating the log by ``missing`` lines reproduces that exactly.

    Returns:
        How many events the log was left holding.
    """
    store.close()
    kept = Path(config.store.log).read_text().splitlines()[:-missing]
    Path(config.store.log).write_text("\n".join(kept) + "\n")
    return len(kept)


def events_after_reopening(config) -> int:  # type: ignore[no-untyped-def]
    index = ObjectIndex(config.index_path)
    store = RuntimeStore(config, index)
    try:
        return int(store.conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()["n"])
    finally:
        store.close()
        index.close()


def test_starting_up_with_a_log_behind_the_database_discards_events(campaign) -> None:  # type: ignore[no-untyped-def]
    """The hazard, demonstrated rather than described.

    `RuntimeStore._recover` treats the log as authoritative and rebuilds every
    table whenever the two disagree — correct by design (the log *is* the
    record), and destructive after a restore that put back a newer database
    beside an older log. This test exists so that behaviour is pinned and
    visible, not so it can be changed.
    """
    config, store = campaign
    kept = restore_with_a_stale_log(config, store)
    assert events_after_reopening(config) == kept, "the newer events were rebuilt away"


def test_rebuild_log_first_is_what_saves_them(campaign) -> None:  # type: ignore[no-untyped-def]
    """The documented recovery order, and the reason `vitool rebuild-log` exists."""
    config, store = campaign
    total = len(Path(config.store.log).read_text().strip().splitlines())
    kept = restore_with_a_stale_log(config, store)
    assert kept < total

    # Reconcile before the server ever opens the project.
    written = write_log_from_db(config.store.db, config.store.log)
    assert written == total, "the log is whole again"
    assert events_after_reopening(config) == total, "and startup has nothing to undo"
