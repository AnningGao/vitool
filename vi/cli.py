"""Command line entry point.

``vitool index | serve | rebuild | adduser | passwd | users | export | demo-data``.

Accounts are created here rather than in the browser (see the specification,
``docs/explanation/original-spec.md`` §2): there is no self-registration, and no
way to become a manager except by an administrator saying so at a shell prompt.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from vi.config import ConfigError, load_project

__all__ = ["main"]


def _cmd_index(args: argparse.Namespace) -> int:
    from vi.indexing import IndexError_, build_index

    config = load_project(args.project)
    print(f"indexing project {config.name!r} from {len(config.data.paths)} file(s)")
    try:
        count = build_index(config, verbose=args.verbose)
    except IndexError_ as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {count} objects to {config.index_path}")
    return 0


def _is_loopback(host: str) -> bool:
    import ipaddress

    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from vi.app import StartupError, create_app

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.no_auth and not _is_loopback(args.host):
        # The escape hatch exists for working alone on a laptop. Allowing it to
        # listen on a public interface would hand the whole record to anyone who
        # found the port, so this is refused rather than warned about.
        print(
            f"error: --no-auth cannot be combined with --host {args.host}. "
            "Without authentication the server must stay on a loopback address.",
            file=sys.stderr,
        )
        return 2
    if args.no_auth:
        print(
            "WARNING: --no-auth — every request acts as the implicit 'local' account "
            "and nothing is protected. Do not use this for a shared campaign.",
            file=sys.stderr,
        )

    try:
        app = create_app(args.project, auth_required=not args.no_auth)
    except StartupError as exc:
        print(f"startup check failed:\n{exc}", file=sys.stderr)
        return 1
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def _open_store(project: Path) -> tuple[Any, Any]:
    """Open a project's store for a one-shot CLI command."""
    from vi.indexing import ObjectIndex
    from vi.store import RuntimeStore

    config = load_project(project)
    index = ObjectIndex(config.index_path)
    return config, RuntimeStore(config, index)


def _read_password(prompt: str = "Password: ") -> str:
    import getpass

    first = getpass.getpass(prompt)
    if not first:
        raise ValueError("password must not be empty")
    if first != getpass.getpass("Repeat: "):
        raise ValueError("passwords do not match")
    return first


def _cmd_adduser(args: argparse.Namespace) -> int:
    from vi.auth import hash_password

    _config, store = _open_store(args.project)
    try:
        if any(u.name == args.name for u in store.users()):
            print(f"error: user {args.name!r} already exists", file=sys.stderr)
            return 1
        try:
            password = _read_password()
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        store.ensure_user(args.name, role=args.role, password_hash=hash_password(password))
        print(f"created {args.role} {args.name!r}")
        # Nothing is allocated here on purpose: work is handed out only when an
        # inspector asks for a batch, so a new account needs no re-dealing and
        # a running server picks it up without a restart.
        print("no work allocated — they will take a batch when they sign in")
    finally:
        store.close()
    return 0


def _cmd_passwd(args: argparse.Namespace) -> int:
    from vi.auth import hash_password
    from vi.store import RecordError

    _config, store = _open_store(args.project)
    try:
        try:
            store.user(args.name)
        except RecordError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        try:
            password = _read_password()
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        store.set_password(args.name, hash_password(password))
        print(f"password changed for {args.name!r}")
    finally:
        store.close()
    return 0


def _cmd_users(args: argparse.Namespace) -> int:
    _config, store = _open_store(args.project)
    try:
        users = store.users()
        if not users:
            print("no accounts yet — create one with `vitool adduser <name> --role manager`")
            return 0
        print(f"{'name':<20} {'role':<10} {'recorded':>9} {'holding':>8}")
        for user in users:
            recorded = store.conn.execute(
                "SELECT COUNT(*) AS n FROM results WHERE user_id = ?", (user.id,)
            ).fetchone()["n"]
            holding = store.conn.execute(
                "SELECT COUNT(*) AS n FROM assignments WHERE user_id = ?", (user.id,)
            ).fetchone()["n"]
            print(f"{user.name:<20} {user.role:<10} {recorded:>9} {holding:>8}")
    finally:
        store.close()
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    import csv

    from vi.api.admin import export_rows

    _config, store = _open_store(args.project)
    try:
        header, rows = export_rows(store)
        with Path(args.out).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=header)
            writer.writeheader()
            writer.writerows(rows)
        print(f"wrote {len(rows)} results to {args.out}")
    finally:
        store.close()
    return 0


def _cmd_rebuild(args: argparse.Namespace) -> int:
    from vi.eventlog import LogError
    from vi.store import rebuild_from_log

    config = load_project(args.project)
    target = args.into or config.store.db
    print(f"replaying {config.store.log}")
    try:
        count = rebuild_from_log(config.store.log, target)
    except LogError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"rebuilt {target} from {count} events")
    return 0


def _cmd_rebuild_log(args: argparse.Namespace) -> int:
    from vi.eventlog import LogError
    from vi.store import write_log_from_db

    config = load_project(args.project)
    source = args.db or config.store.db
    target = args.out or config.store.log
    if Path(target) == Path(config.store.log) and Path(config.store.log).exists():
        # Overwriting the live log is the whole point during a restore, but it
        # is also the one irreversible thing this command can do, so the
        # previous file is kept beside it rather than replaced outright.
        backup = Path(str(config.store.log) + ".superseded")
        Path(config.store.log).replace(backup)
        print(f"kept the previous log as {backup}")
    print(f"reading events from {source}")
    try:
        count = write_log_from_db(source, target)
    except LogError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {count} events to {target}")
    return 0


def _cmd_demo_data(args: argparse.Namespace) -> int:
    from vi.demodata import write_demo_fits

    out = write_demo_fits(args.out, n=args.n, seed=args.seed)
    print(f"wrote {args.n} synthetic spectra to {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level argument parser."""
    parser = argparse.ArgumentParser(prog="vitool", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    index = sub.add_parser("index", help="scan a project's FITS files into index.sqlite")
    index.add_argument("--project", required=True, type=Path, help="project directory")
    index.add_argument("-v", "--verbose", action="store_true")
    index.set_defaults(func=_cmd_index)

    serve = sub.add_parser("serve", help="run the inspection server for a project")
    serve.add_argument("--project", required=True, type=Path, help="project directory")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--log-level", default="info")
    serve.add_argument(
        "--no-auth",
        action="store_true",
        help="run without login as the implicit 'local' account; loopback hosts only",
    )
    serve.set_defaults(func=_cmd_serve)

    adduser = sub.add_parser("adduser", help="create an account")
    adduser.add_argument("name")
    adduser.add_argument("--project", required=True, type=Path)
    adduser.add_argument("--role", choices=("inspector", "manager"), default="inspector")
    adduser.set_defaults(func=_cmd_adduser)

    passwd = sub.add_parser("passwd", help="change an account's password")
    passwd.add_argument("name")
    passwd.add_argument("--project", required=True, type=Path)
    passwd.set_defaults(func=_cmd_passwd)

    users = sub.add_parser("users", help="list accounts and what they have done")
    users.add_argument("--project", required=True, type=Path)
    users.set_defaults(func=_cmd_users)

    export = sub.add_parser("export", help="write every result to CSV")
    export.add_argument("--project", required=True, type=Path)
    export.add_argument("--out", required=True, type=Path)
    export.set_defaults(func=_cmd_export)

    rebuild = sub.add_parser(
        "rebuild", help="rebuild vi.sqlite from events.jsonl alone (the log is the record)"
    )
    rebuild.add_argument("--project", required=True, type=Path, help="project directory")
    rebuild.add_argument(
        "--into",
        type=Path,
        help="write here instead of the project's vi.sqlite, e.g. to compare the two",
    )
    rebuild.set_defaults(func=_cmd_rebuild)

    rebuild_log = sub.add_parser(
        "rebuild-log",
        help="write events.jsonl back out from vi.sqlite (for a restore where the "
        "database is newer than the log)",
    )
    rebuild_log.add_argument("--project", required=True, type=Path, help="project directory")
    rebuild_log.add_argument(
        "--db", type=Path, help="read this database instead of the project's vi.sqlite"
    )
    rebuild_log.add_argument(
        "--out", type=Path, help="write here instead of the project's events.jsonl"
    )
    rebuild_log.set_defaults(func=_cmd_rebuild_log)

    demo = sub.add_parser("demo-data", help="write synthetic spectra for the example project")
    demo.add_argument("--out", required=True, type=Path)
    demo.add_argument("--n", type=int, default=50)
    demo.add_argument("--seed", type=int, default=0)
    demo.set_defaults(func=_cmd_demo_data)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the CLI.

    Args:
        argv: Arguments excluding the program name; defaults to ``sys.argv[1:]``.

    Returns:
        A process exit code.
    """
    args = build_parser().parse_args(argv)
    try:
        exit_code: int = args.func(args)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
