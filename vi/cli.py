"""Command line entry point: ``vi index``, ``vi serve``, ``vi rebuild``, ``vi demo-data``.

Phase 3 adds ``vi adduser`` and ``vi export``; they are not stubbed here, so
``vi --help`` only ever lists what actually works.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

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


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from vi.app import StartupError, create_app

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        app = create_app(args.project)
    except StartupError as exc:
        print(f"startup check failed:\n{exc}", file=sys.stderr)
        return 1
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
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


def _cmd_demo_data(args: argparse.Namespace) -> int:
    from vi.demodata import write_demo_fits

    out = write_demo_fits(args.out, n=args.n, seed=args.seed)
    print(f"wrote {args.n} synthetic spectra to {out}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level argument parser."""
    parser = argparse.ArgumentParser(prog="vi", description=__doc__)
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
    serve.set_defaults(func=_cmd_serve)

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
