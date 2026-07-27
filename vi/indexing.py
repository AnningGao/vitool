"""Building and querying the object index, and the cache of open FITS handles.

An *object* is one row of a table HDU.  This covers both shapes that matter in
practice: a monolithic survey file (a ``CATALOG`` binary table whose rows are
row-aligned with 2-D ``FLUX``/``IVAR`` image HDUs and a shared ``WAVELENGTH``
grid), and a per-tile coadd file with many spectra in one table.

``IndexRow.hdu`` is the HDU that *defines the row numbering*, not the HDU the
flux lives in.  A loader receives that row number and reads whichever HDUs it
likes at that row — see ``projects/example/loader.py``.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import TracebackType
from typing import Any

import numpy as np

from vi.config import ProjectConfig
from vi.db import open_index

__all__ = ["FitsCache", "IndexError_", "IndexRow", "ObjectIndex", "build_index", "read_id_list"]

try:  # pragma: no cover - exercised by whichever backend is installed
    import fitsio

    HAVE_FITSIO = True
except ImportError:  # pragma: no cover
    HAVE_FITSIO = False


class IndexError_(RuntimeError):
    """Raised when an index cannot be built or read.

    Named with a trailing underscore to avoid shadowing the builtin.
    """


@dataclass(frozen=True)
class IndexRow:
    """One indexed object.

    Attributes:
        id: The object identifier, as text.
        path: FITS file containing it.
        hdu: HDU whose rows define the object numbering.
        row: Zero-based row number within that HDU.
        order_index: Position in the inspection order, starting at 0.
        meta: Catalog columns copied at index time (``meta_columns``).
    """

    id: str
    path: Path
    hdu: int
    row: int
    order_index: int
    meta: dict[str, Any]


# --------------------------------------------------------------------------
# FITS handle cache
# --------------------------------------------------------------------------


class FitsCache:
    """A small LRU of open ``fitsio.FITS`` handles, keyed by path.

    Reopening a large survey file per object costs more than the read itself, so
    handles are kept.  The cache is *not* internally synchronised: every access
    happens on the single plugin worker thread (see :mod:`vi.plugin`), which is
    also what keeps cfitsio's non-thread-safe handles safe.
    """

    def __init__(self, maxsize: int = 8) -> None:
        self._handles: OrderedDict[Path, Any] = OrderedDict()
        self.maxsize = maxsize

    def open(self, path: str | Path) -> Any:
        """Return a cached ``fitsio.FITS`` handle for ``path``, opening it if needed."""
        if not HAVE_FITSIO:
            raise IndexError_(
                "ctx.open() needs fitsio, which is not installed. "
                "Install it (`pip install fitsio`) or read the file yourself in loader.py."
            )
        key = Path(path)
        handle = self._handles.get(key)
        if handle is not None:
            self._handles.move_to_end(key)
            return handle
        if not key.is_file():
            raise IndexError_(f"{key} does not exist")
        handle = fitsio.FITS(str(key))
        self._handles[key] = handle
        while len(self._handles) > self.maxsize:
            _, evicted = self._handles.popitem(last=False)
            evicted.close()
        return handle

    def close(self) -> None:
        """Close every cached handle."""
        for handle in self._handles.values():
            handle.close()
        self._handles.clear()

    def __enter__(self) -> FitsCache:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


# --------------------------------------------------------------------------
# reading catalog columns
# --------------------------------------------------------------------------


def _read_columns(path: Path, hdu: int, columns: list[str]) -> dict[str, np.ndarray[Any, Any]]:
    """Read whole columns from a table HDU, using fitsio when available."""
    if HAVE_FITSIO:
        with fitsio.FITS(str(path)) as handle:
            table = handle[hdu]
            available = set(table.get_colnames())
            missing = [c for c in columns if c not in available]
            if missing:
                raise IndexError_(
                    f"{path} HDU {hdu} has no column(s) {', '.join(missing)}; "
                    f"available: {', '.join(sorted(available))}"
                )
            data = table.read(columns=columns)
        return {name: np.asarray(data[name]) for name in columns}

    from astropy.io import fits as astropy_fits  # optional fallback

    with astropy_fits.open(path, memmap=True) as hdul:
        table = hdul[hdu].data
        if table is None:
            raise IndexError_(f"{path} HDU {hdu} holds no table")
        available = set(table.dtype.names or ())
        missing = [c for c in columns if c not in available]
        if missing:
            raise IndexError_(
                f"{path} HDU {hdu} has no column(s) {', '.join(missing)}; "
                f"available: {', '.join(sorted(available))}"
            )
        return {name: np.asarray(table[name]) for name in columns}


def _as_id(value: Any) -> str:
    """Render a catalog value as the canonical text identifier."""
    if isinstance(value, bytes):
        return value.decode("ascii", "replace").strip()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _as_json_value(value: Any) -> Any:
    """Render a catalog value as something ``json.dumps`` accepts."""
    if isinstance(value, bytes):
        return value.decode("ascii", "replace").strip()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, np.ndarray):
        return [_as_json_value(v) for v in value.tolist()]
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def read_id_list(path: Path) -> list[str]:
    """Read an id list: one identifier per line, ``#`` comments and blanks ignored.

    Args:
        path: The id list file.

    Returns:
        Identifiers in file order — which becomes the inspection order, so a
        list sorted by anomaly rank is inspected in that rank order.

    Raises:
        IndexError_: If the list is empty or contains a duplicate.
    """
    ids: list[str] = []
    seen: set[str] = set()
    for lineno, raw in enumerate(path.read_text().splitlines(), start=1):
        text = raw.split("#", 1)[0].strip()
        if not text:
            continue
        if text in seen:
            raise IndexError_(f"{path}:{lineno}: duplicate id {text!r}")
        seen.add(text)
        ids.append(text)
    if not ids:
        raise IndexError_(f"{path} contains no ids")
    return ids


# --------------------------------------------------------------------------
# building
# --------------------------------------------------------------------------


def build_index(config: ProjectConfig, *, verbose: bool = False) -> int:
    """Scan the project's FITS files and write ``index.sqlite``.

    Every row of the configured table HDU becomes an object, unless an
    ``id_list`` narrows the selection — in which case the list's order becomes
    the inspection order and any id absent from the data is an error, never a
    silent omission.

    Args:
        config: The validated project.
        verbose: Print per-file progress.

    Returns:
        The number of indexed objects.

    Raises:
        IndexError_: On a missing column, a duplicate identifier, or an id in
            the list that no file provides.
    """
    wanted = read_id_list(config.data.id_list) if config.data.id_list else None
    wanted_set = set(wanted) if wanted is not None else None

    found: dict[str, IndexRow] = {}
    scan_order: list[str] = []

    for path in config.data.paths:
        columns = [config.data.id_column, *config.data.meta_columns]
        arrays = _read_columns(path, config.data.table_hdu, columns)
        ids = arrays[config.data.id_column]
        if verbose:
            print(f"  {path}: {len(ids)} rows")

        for row in range(len(ids)):
            object_id = _as_id(ids[row])
            if wanted_set is not None and object_id not in wanted_set:
                continue
            if object_id in found:
                raise IndexError_(
                    f"duplicate id {object_id!r}: {found[object_id].path} row "
                    f"{found[object_id].row} and {path} row {row}"
                )
            meta = {
                name: _as_json_value(arrays[name][row]) for name in config.data.meta_columns
            }
            found[object_id] = IndexRow(
                id=object_id,
                path=path,
                hdu=config.data.table_hdu,
                row=row,
                order_index=-1,
                meta=meta,
            )
            scan_order.append(object_id)

    if wanted is not None:
        missing = [i for i in wanted if i not in found]
        if missing:
            shown = ", ".join(missing[:10])
            more = f" (and {len(missing) - 10} more)" if len(missing) > 10 else ""
            raise IndexError_(
                f"{len(missing)} id(s) from {config.data.id_list} are not in the data: "
                f"{shown}{more}"
            )
        ordered = wanted
    else:
        ordered = scan_order

    config.index_path.parent.mkdir(parents=True, exist_ok=True)
    with open_index(config.index_path, create=True) as conn:
        conn.execute("DELETE FROM objects")
        conn.executemany(
            "INSERT INTO objects (id, path, hdu, row, order_index, meta_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    object_id,
                    str(found[object_id].path),
                    found[object_id].hdu,
                    found[object_id].row,
                    order_index,
                    json.dumps(found[object_id].meta),
                )
                for order_index, object_id in enumerate(ordered)
            ],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
            [
                ("project", config.name),
                ("built_at", datetime.now(UTC).isoformat(timespec="seconds")),
                ("id_column", config.data.id_column),
                ("table_hdu", str(config.data.table_hdu)),
                ("sources", json.dumps([str(p) for p in config.data.paths])),
                ("count", str(len(ordered))),
            ],
        )
        conn.commit()
    return len(ordered)


# --------------------------------------------------------------------------
# querying
# --------------------------------------------------------------------------


class ObjectIndex:
    """Read-only view of ``index.sqlite``.

    This is what a loader sees as ``ctx.index``.
    """

    def __init__(self, path: str | Path) -> None:
        from vi.db import connect  # avoids a cycle at import time

        self._conn = connect(path)
        self.path = Path(path)

    @staticmethod
    def _row(record: Any) -> IndexRow:
        return IndexRow(
            id=record["id"],
            path=Path(record["path"]),
            hdu=int(record["hdu"]),
            row=int(record["row"]),
            order_index=int(record["order_index"]),
            meta=json.loads(record["meta_json"]),
        )

    def lookup(self, object_id: str) -> IndexRow:
        """Return the :class:`IndexRow` for ``object_id``.

        Raises:
            KeyError: If no such object is indexed.
        """
        record = self._conn.execute(
            "SELECT * FROM objects WHERE id = ?", (str(object_id),)
        ).fetchone()
        if record is None:
            raise KeyError(f"object {object_id!r} is not in {self.path}")
        return self._row(record)

    def at(self, order_index: int) -> IndexRow:
        """Return the object at a position in the inspection order.

        Raises:
            KeyError: If the position is out of range.
        """
        record = self._conn.execute(
            "SELECT * FROM objects WHERE order_index = ?", (int(order_index),)
        ).fetchone()
        if record is None:
            raise KeyError(f"no object at position {order_index}")
        return self._row(record)

    def count(self) -> int:
        """Number of indexed objects."""
        return int(self._conn.execute("SELECT COUNT(*) AS n FROM objects").fetchone()["n"])

    def meta(self) -> dict[str, str]:
        """Key/value provenance recorded by :func:`build_index`."""
        return {
            record["key"]: record["value"]
            for record in self._conn.execute("SELECT key, value FROM index_meta")
        }

    def close(self) -> None:
        self._conn.close()
