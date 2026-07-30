"""Parsing and validation of a project's ``project.toml``.

A *project* is a directory holding ``project.toml``, ``loader.py`` and
``plotter.py``.  ``project.toml`` says where the data is, how rows of it become
objects, and what the annotation form looks like.

Validation is strict: an unknown key is an error rather than something silently
ignored, because a typo in ``meta_colums`` should not cost an inspector a day's
work before anyone notices.
"""

from __future__ import annotations

import glob
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vi.exprcheck import ExprError, validate_fmt

__all__ = [
    "RESERVED_KEYS",
    "AssignmentConfig",
    "AuthConfig",
    "BatchConfig",
    "ConfigError",
    "DataConfig",
    "FormField",
    "PlotConfig",
    "ProjectConfig",
    "StoreConfig",
    "load_project",
]

FIELD_TYPES = ("radio", "number", "text", "checkbox")

# Keys the plot and the navigation already own. A form shortcut that collided
# with one would silently do two things at once, so it is a load-time error.
RESERVED_KEYS = frozenset(
    {"r", "y", "c", "g", "u", "s", "b", "[", "]", "Enter", "ArrowLeft", "ArrowRight"}
)


class ConfigError(ValueError):
    """Raised when a ``project.toml`` is missing, malformed, or inconsistent."""


@dataclass(frozen=True)
class DataConfig:
    """Where the objects come from.

    Attributes:
        paths: FITS files matched by the configured ``glob``, sorted.
        table_hdu: The HDU whose *rows* define objects. A loader is free to read
            other HDUs at the same row number — in a typical survey layout the
            catalog table is HDU 1 while flux and ivar are the row-aligned image
            HDUs 3 and 4.
        id_column: Column of ``table_hdu`` holding the object identifier.
        id_list: Optional file of identifiers, one per line, restricting which
            rows are indexed.
        meta_columns: Columns copied into the index so they can be shown in the
            browser without opening the FITS file.
    """

    paths: tuple[Path, ...]
    table_hdu: int
    id_column: str
    id_list: Path | None
    meta_columns: tuple[str, ...]


@dataclass(frozen=True)
class PlotConfig:
    """How the y axis is scaled. Pure view-state policy, applied in the browser.

    Badly subtracted sky lines leave single-pixel spikes tens or hundreds of
    times the continuum. Scaling y to the raw extremes then squashes the whole
    spectrum into the bottom pixel row. Clipping computes the range from a
    percentile bound instead, but never lets that bound cut below the
    median-filtered spectrum's own extremes — so a resolved feature is never
    hidden, while a one-pixel residual is.

    Attributes:
        clip_outliers: Default state of the clip. Inspectors toggle it with `c`.
        clip_percentile: Percentile trimmed from each end before padding, in
            percent. 0.5 discards the most extreme 1% of pixels.
        clip_headroom: Padding above and below the trimmed range, as a fraction
            of it. Larger values clip less.
        clip_window: Width in pixels of the median filter defining "resolved".
            A feature this wide or wider is never clipped.
    """

    clip_outliers: bool = True
    clip_percentile: float = 0.5
    clip_headroom: float = 0.5
    clip_window: int = 5


@dataclass(frozen=True)
class AssignmentConfig:
    """Who inspects what, and in what order.

    Attributes:
        inspections: How many *distinct* inspectors must judge each object
            before it counts as done. 1 is a straight pass over the campaign;
            higher values buy inter-inspector agreement at proportional cost.
            If the project has fewer inspectors than this, the campaign cannot
            complete and the per-object counts say so.
        order: How the pool breaks ties once inspection deficit and skip
            history have been applied. ``index`` keeps the campaign order — for
            an ``id_list`` project that is the list's order, e.g. anomaly rank,
            which is usually deliberate. ``shuffle`` uses a stable per-user
            hash instead, decorrelating fatigue from rank.
    """

    inspections: int = 1
    order: str = "index"


@dataclass(frozen=True)
class BatchConfig:
    """How much work an inspector leases at a time.

    Nothing is allocated when a project is created or an account is added. An
    inspector asks for a batch, works through it, and decides whether to take
    another; whatever is left when their session ends returns to the pool.

    Attributes:
        size: Pre-filled in the inspector's batch box.
        max: The most one lease may hold. A lease hides those sources from
            everyone else until it ends, so without a bound one inspector can
            take the whole campaign and leave the others with an empty pool.
        idle_minutes: How long a session may go untouched before the session
            itself is treated as ended, requiring a fresh sign-in.
        lease_grace_seconds: How long after an inspector's last heartbeat their
            lease is held. The open page pings every few seconds; closing the
            tab stops the pings, and there is no other way for a browser to say
            it has gone. Long enough that a reload or a slow network is not
            mistaken for leaving, short enough that sources come back quickly.
    """

    size: int = 20
    max: int = 200
    idle_minutes: int = 120
    lease_grace_seconds: int = 90


@dataclass(frozen=True)
class AuthConfig:
    """Session policy.

    Attributes:
        session_days: How long a session lasts before it must be renewed by
            logging in again.
        login_attempts: Wrong passwords tolerated from one address inside
            ``login_window_seconds`` before further attempts are refused
            outright. The refusal is decided before any password hashing, so it
            bounds both guessing and the CPU a stranger can spend.
        login_window_seconds: How long a failed attempt is held against an
            address.
    """

    session_days: int = 7
    login_attempts: int = 5
    login_window_seconds: int = 60


@dataclass(frozen=True)
class StoreConfig:
    """Where the annotation record lives.

    Attributes:
        db: ``vi.sqlite``, materialized from the log and rebuildable.
        log: ``events.jsonl``, the actual record. Back this up.
    """

    db: Path
    log: Path


@dataclass(frozen=True)
class FormField:
    """One annotation form field.

    Attributes:
        name: Key under which the value is recorded.
        type: One of ``radio``, ``number``, ``text``, ``checkbox``.
        label: Text shown to the inspector; defaults to ``name``.
        options: Choices, required for ``radio``.
        shortcut: Keyboard keys, one per option for ``radio``, otherwise one key
            that focuses the field.
        source: ``"vline:<id>"`` or ``"group:<id>"`` to bind the field to a
            marker's live position, so dragging it to a feature fills the field
            in. A group supplies its shared redshift.
        fmt: Format spec used when a bound value is written into the field.
        required: Whether an answer is needed before the form can be recorded.
            Defaults to true for ``radio`` and false otherwise, which is what
            the form has always enforced.
    """

    name: str
    type: str
    label: str = ""
    options: tuple[str, ...] = ()
    shortcut: tuple[str, ...] = ()
    source: str | None = None
    fmt: str = ".4g"
    required: bool = False


@dataclass(frozen=True)
class ProjectConfig:
    """A fully validated project.

    Attributes:
        name: Project name.
        root: The project directory.
        data: Data location and indexing rules.
        plot: y-axis scaling policy.
        assignment: How many inspections each object needs, and in what order
            the pool offers them.
        batch: How much work an inspector leases at a time.
        auth: Session policy.
        store: Where the annotation record lives.
        form: Annotation form definition.
        index_path: Where ``vitool index`` writes ``index.sqlite``.
        auto_advance: Whether filling the last required field records the
            judgement and moves on by itself, with no confirming keystroke.
            Off unless a project asks for it: it makes a misclick into a
            recorded answer on a source you are no longer looking at.
    """

    name: str
    root: Path
    data: DataConfig
    plot: PlotConfig
    assignment: AssignmentConfig
    batch: BatchConfig
    auth: AuthConfig
    store: StoreConfig
    form: tuple[FormField, ...]
    index_path: Path
    auto_advance: bool = False

    @property
    def loader_path(self) -> Path:
        return self.root / "loader.py"

    @property
    def plotter_path(self) -> Path:
        return self.root / "plotter.py"


def _require_keys(table: dict[str, Any], allowed: set[str], required: set[str], where: str) -> None:
    unknown = set(table) - allowed
    if unknown:
        raise ConfigError(
            f"{where}: unknown key(s) {', '.join(sorted(unknown))}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )
    missing = required - set(table)
    if missing:
        raise ConfigError(f"{where}: missing required key(s) {', '.join(sorted(missing))}")


def _resolve(root: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else (root / path)


def _parse_data(table: dict[str, Any], root: Path) -> DataConfig:
    _require_keys(
        table,
        allowed={"glob", "table_hdu", "id_column", "id_list", "meta_columns"},
        required={"glob", "id_column"},
        where="[data]",
    )
    pattern = table["glob"]
    if not isinstance(pattern, str):
        raise ConfigError("[data] glob must be a string")

    if any(ch in pattern for ch in "*?["):
        matches = glob.glob(str(_resolve(root, pattern)), recursive=True)
        paths = sorted(Path(m) for m in matches if Path(m).is_file())
    else:
        paths = [_resolve(root, pattern)]
        if not paths[0].is_file():
            raise ConfigError(f"[data] glob {pattern!r} points at {paths[0]}, which does not exist")
    if not paths:
        raise ConfigError(f"[data] glob {pattern!r} matched no files (relative to {root})")

    meta_columns = tuple(table.get("meta_columns", ()))
    if not all(isinstance(c, str) for c in meta_columns):
        raise ConfigError("[data] meta_columns must be a list of column names")

    id_list = table.get("id_list")
    id_list_path = _resolve(root, id_list) if isinstance(id_list, str) else None
    if id_list_path is not None and not id_list_path.is_file():
        raise ConfigError(f"[data] id_list {id_list_path} does not exist")

    table_hdu = table.get("table_hdu", 1)
    if not isinstance(table_hdu, int) or isinstance(table_hdu, bool) or table_hdu < 0:
        raise ConfigError("[data] table_hdu must be a non-negative integer")

    return DataConfig(
        paths=tuple(paths),
        table_hdu=table_hdu,
        id_column=str(table["id_column"]),
        id_list=id_list_path,
        meta_columns=meta_columns,
    )


def _parse_plot(table: dict[str, Any]) -> PlotConfig:
    _require_keys(
        table,
        allowed={"clip_outliers", "clip_percentile", "clip_headroom", "clip_window"},
        required=set(),
        where="[plot]",
    )
    clip = table.get("clip_outliers", True)
    if not isinstance(clip, bool):
        raise ConfigError("[plot] clip_outliers must be true or false")

    percentile = float(table.get("clip_percentile", 0.5))
    if not 0.0 <= percentile < 50.0:
        raise ConfigError(f"[plot] clip_percentile must be in [0, 50), got {percentile}")

    headroom = float(table.get("clip_headroom", 0.5))
    if headroom < 0.0:
        raise ConfigError(f"[plot] clip_headroom must not be negative, got {headroom}")

    window = table.get("clip_window", 5)
    if not isinstance(window, int) or isinstance(window, bool) or window < 1 or window % 2 == 0:
        raise ConfigError(f"[plot] clip_window must be a positive odd integer, got {window!r}")

    return PlotConfig(
        clip_outliers=clip,
        clip_percentile=percentile,
        clip_headroom=headroom,
        clip_window=window,
    )


def _parse_assignment(table: dict[str, Any]) -> AssignmentConfig:
    _require_keys(
        table,
        allowed={"inspections", "order"},
        required=set(),
        where="[assignment]",
    )
    inspections = table.get("inspections", 1)
    if not isinstance(inspections, int) or isinstance(inspections, bool) or inspections < 1:
        raise ConfigError(
            f"[assignment] inspections must be a positive integer, got {inspections!r}"
        )
    order = str(table.get("order", "index"))
    if order not in ("index", "shuffle"):
        raise ConfigError(f'[assignment] order must be "index" or "shuffle", got {order!r}')
    return AssignmentConfig(inspections=inspections, order=order)


def _parse_batch(table: dict[str, Any]) -> BatchConfig:
    _require_keys(
        table,
        allowed={"size", "max", "idle_minutes", "lease_grace_seconds"},
        required=set(),
        where="[batch]",
    )

    def positive(key: str, default: int) -> int:
        value = table.get(key, default)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ConfigError(f"[batch] {key} must be a positive integer, got {value!r}")
        return value

    size = positive("size", 20)
    maximum = positive("max", 200)
    if size > maximum:
        raise ConfigError(f"[batch] size {size} exceeds max {maximum}")
    grace = positive("lease_grace_seconds", 90)
    if grace < 30:
        # Browsers throttle timers in background tabs to about one a minute, so
        # a grace window under that would strip a lease from somebody who has
        # merely switched tabs.
        raise ConfigError(
            f"[batch] lease_grace_seconds must be at least 30 to survive browser "
            f"timer throttling, got {grace}"
        )
    return BatchConfig(
        size=size,
        max=maximum,
        idle_minutes=positive("idle_minutes", 120),
        lease_grace_seconds=grace,
    )


def _parse_auth(table: dict[str, Any]) -> AuthConfig:
    _require_keys(
        table,
        allowed={"session_days", "login_attempts", "login_window_seconds"},
        required=set(),
        where="[auth]",
    )

    def positive(key: str, default: int) -> int:
        value = table.get(key, default)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ConfigError(f"[auth] {key} must be a positive integer, got {value!r}")
        return value

    return AuthConfig(
        session_days=positive("session_days", 7),
        login_attempts=positive("login_attempts", 5),
        login_window_seconds=positive("login_window_seconds", 60),
    )


def _parse_store(table: dict[str, Any], root: Path) -> StoreConfig:
    _require_keys(table, allowed={"db", "log"}, required=set(), where="[store]")
    return StoreConfig(
        db=_resolve(root, str(table.get("db", "var/vi.sqlite"))),
        log=_resolve(root, str(table.get("log", "var/events.jsonl"))),
    )


def _parse_form(entries: list[dict[str, Any]]) -> tuple[FormField, ...]:
    fields: list[FormField] = []
    seen: set[str] = set()
    claimed: dict[str, str] = {}
    for i, entry in enumerate(entries):
        where = f"[[form.fields]] #{i + 1}"
        _require_keys(
            entry,
            allowed={
                "name", "type", "label", "options", "shortcut", "source", "fmt", "required",
            },
            required={"name", "type"},
            where=where,
        )
        name = str(entry["name"])
        if name in seen:
            raise ConfigError(f"{where}: duplicate field name {name!r}")
        seen.add(name)

        ftype = str(entry["type"])
        if ftype not in FIELD_TYPES:
            raise ConfigError(
                f"{where}: unknown type {ftype!r}; allowed: {', '.join(FIELD_TYPES)}"
            )
        options = tuple(str(o) for o in entry.get("options", ()))
        shortcut = tuple(str(s) for s in entry.get("shortcut", ()))
        if ftype == "radio":
            if not options:
                raise ConfigError(f"{where}: a radio field needs options")
            if shortcut and len(shortcut) != len(options):
                raise ConfigError(
                    f"{where}: {len(shortcut)} shortcuts for {len(options)} options"
                )
        source = entry.get("source")
        if source is not None and not str(source).startswith(("vline:", "group:")):
            raise ConfigError(
                f'{where}: source must look like "vline:<id>" or "group:<id>", got {source!r}'
            )
        fmt = str(entry.get("fmt", ".4g"))
        try:
            validate_fmt(fmt)
        except ExprError as exc:
            raise ConfigError(f"{where}: {exc}") from exc

        for key in shortcut:
            if key in RESERVED_KEYS:
                raise ConfigError(
                    f"{where}: shortcut {key!r} is reserved by the plot "
                    f"({', '.join(sorted(RESERVED_KEYS))})"
                )
            if key in claimed:
                raise ConfigError(
                    f"{where}: shortcut {key!r} is already used by field {claimed[key]!r}"
                )
            claimed[key] = name

        # A radio has always been the thing the form insisted on, so that stays
        # the default and no existing project changes behaviour.
        required = entry.get("required", ftype == "radio")
        if not isinstance(required, bool):
            raise ConfigError(f"{where}: required must be true or false, got {required!r}")
        if required and ftype == "checkbox":
            raise ConfigError(
                f"{where}: a checkbox cannot be required — unticked is an answer, "
                "so there is nothing for it to wait for"
            )

        fields.append(
            FormField(
                name=name,
                type=ftype,
                label=str(entry.get("label", name)),
                options=options,
                shortcut=shortcut,
                source=str(source) if source is not None else None,
                fmt=fmt,
                required=required,
            )
        )
    return tuple(fields)


def load_project(project_dir: str | Path) -> ProjectConfig:
    """Read and validate ``<project_dir>/project.toml``.

    Args:
        project_dir: The project directory.

    Returns:
        A validated :class:`ProjectConfig`.

    Raises:
        ConfigError: If the file is missing or any key is missing, unknown, or
            inconsistent.
    """
    root = Path(project_dir).expanduser().resolve()
    toml_path = root / "project.toml"
    if not toml_path.is_file():
        raise ConfigError(f"{toml_path} does not exist")
    for required in ("loader.py", "plotter.py"):
        if not (root / required).is_file():
            raise ConfigError(f"{root / required} does not exist")

    try:
        with toml_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{toml_path}: {exc}") from exc

    _require_keys(
        raw,
        allowed={"name", "data", "index", "plot", "assignment", "batch", "auth", "store", "form"},
        required={"name", "data"},
        where=str(toml_path),
    )
    data = _parse_data(raw["data"], root)
    plot = _parse_plot(raw.get("plot", {}))
    assignment = _parse_assignment(raw.get("assignment", {}))
    batch = _parse_batch(raw.get("batch", {}))
    auth = _parse_auth(raw.get("auth", {}))
    store = _parse_store(raw.get("store", {}), root)

    index_table = raw.get("index", {})
    _require_keys(index_table, allowed={"path"}, required=set(), where="[index]")
    index_path = _resolve(root, index_table.get("path", "var/index.sqlite"))

    form_table = raw.get("form", {})
    _require_keys(
        form_table, allowed={"fields", "auto_advance"}, required=set(), where="[form]"
    )
    form = _parse_form(list(form_table.get("fields", [])))

    auto_advance = form_table.get("auto_advance", False)
    if not isinstance(auto_advance, bool):
        raise ConfigError(
            f"[form] auto_advance must be true or false, got {auto_advance!r}"
        )
    if auto_advance and not any(field.required for field in form):
        # With nothing to wait for, "the last required field was filled" is true
        # from the start and the page would advance on the first thing anybody
        # touched. Refuse the configuration rather than ship that behaviour.
        raise ConfigError(
            "[form] auto_advance is on but no field is required, so every source "
            "would already count as answered; mark at least one field required"
        )

    return ProjectConfig(
        name=str(raw["name"]),
        root=root,
        data=data,
        plot=plot,
        assignment=assignment,
        batch=batch,
        auth=auth,
        store=store,
        form=form,
        index_path=index_path,
        auto_advance=auto_advance,
    )
