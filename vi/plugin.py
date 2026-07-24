"""Loading, running and containing a project's ``loader.py`` and ``plotter.py``.

Two things happen here.

**Error isolation.** User-authored plugins contain bugs.  A raising ``load()``
or ``plot()`` must never take down the server, and in later phases must never
advance an inspector's cursor.  Exceptions are caught, logged in full
server-side, and returned to the browser as a payload that renders the traceback
in place of the plot.

**Serialization.** cfitsio handles are not thread-safe and the arrays involved
are large, so every plugin call runs on one dedicated worker thread while the
event loop stays free.  At the <50 ms per-object budget that is a ceiling of
roughly twenty objects per second — far above what a handful of inspectors
clicking "next" produce.  See ``docs/adr/0002-serialized-plugin-thread.md``.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import threading
import traceback
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from vi.config import ProjectConfig
from vi.indexing import FitsCache, IndexRow, ObjectIndex
from vi.spec import PlotSpec, serialize_plotspec

__all__ = ["LoaderContext", "PluginError", "ProjectRuntime", "RenderedObject", "load_module"]

log = logging.getLogger("vi.plugin")


class PluginError(RuntimeError):
    """Raised when a plugin module cannot be imported or lacks its entry point."""


@dataclass(frozen=True)
class RenderedObject:
    """The result of running a project's plugins over one object.

    Exactly one of ``meta``/``payload`` and ``error`` is meaningful: on success
    ``error`` is None, on failure ``meta`` is empty and ``payload`` is empty.

    Attributes:
        object_id: The object this describes.
        meta: JSON-ready plot metadata from :func:`vi.spec.serialize_plotspec`.
        payload: Raw little-endian float32 trace data.
        error: ``{"stage", "type", "message", "traceback"}`` when a plugin raised.
    """

    object_id: str
    meta: dict[str, Any]
    payload: bytes
    error: dict[str, str] | None = None

    @property
    def ok(self) -> bool:
        return self.error is None


class LoaderContext:
    """The ``ctx`` argument passed to a project's ``load()``.

    Attributes:
        index: The object index; ``ctx.index.lookup(object_id)`` returns an
            :class:`~vi.indexing.IndexRow` with ``path``, ``hdu``, ``row`` and
            ``meta``.
        project: The validated project configuration.
    """

    def __init__(self, index: ObjectIndex, fits_cache: FitsCache, project: ProjectConfig) -> None:
        self.index = index
        self.project = project
        self._fits = fits_cache

    def open(self, path: str | Path) -> Any:
        """Return a cached ``fitsio.FITS`` handle for ``path``.

        Handles are pooled across objects, so opening the same multi-gigabyte
        file for every spectrum costs nothing after the first.  Do not close the
        returned handle.
        """
        return self._fits.open(path)


def load_module(path: Path, name: str) -> ModuleType:
    """Import a standalone ``.py`` file as a module.

    Args:
        path: The file to import.
        name: The module name to register it under.

    Returns:
        The imported module.

    Raises:
        PluginError: If the file cannot be imported. The original exception is
            chained, so the traceback shows the line in the user's file.
    """
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise PluginError(f"cannot import {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        del sys.modules[name]
        raise PluginError(f"{path} raised while being imported: {exc}") from exc
    return module


def _entry_point(module: ModuleType, name: str, path: Path) -> Callable[..., Any]:
    func: object = getattr(module, name, None)
    if func is None or not callable(func):
        raise PluginError(f"{path} does not define a callable {name}()")
    return func


class ProjectRuntime:
    """A loaded project: its index, its plugins, and the thread they run on.

    The payload cache is a pure cache.  It holds no state of record and may be
    dropped at any moment without changing what the system knows; Phase 2's
    prefetch will queue onto the same thread and inherit that property.
    """

    def __init__(self, config: ProjectConfig, cache_size: int = 32) -> None:
        self.config = config
        self.index = ObjectIndex(config.index_path)
        self._fits = FitsCache()
        self._ctx = LoaderContext(self.index, self._fits, config)

        loader_module = load_module(config.loader_path, f"vi_project_{config.name}_loader")
        plotter_module = load_module(config.plotter_path, f"vi_project_{config.name}_plotter")
        self._load = _entry_point(loader_module, "load", config.loader_path)
        self._plot = _entry_point(plotter_module, "plot", config.plotter_path)

        # One worker, so cfitsio handles are only ever touched by one thread.
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vi-plugin")
        self._cache: OrderedDict[str, RenderedObject] = OrderedDict()
        self._cache_size = cache_size
        self._cache_lock = threading.Lock()

    # -- synchronous core, always on the worker thread ---------------------

    def _render(self, object_id: str) -> RenderedObject:
        stage = "index"
        try:
            row: IndexRow = self.index.lookup(object_id)
            stage = "load"
            data = self._load(row.id, self._ctx)
            stage = "plot"
            spec = self._plot(data)
            if not isinstance(spec, PlotSpec):
                raise TypeError(
                    f"plot() returned {type(spec).__name__}, expected vi.spec.PlotSpec"
                )
            stage = "serialize"
            meta, payload = serialize_plotspec(spec)
        except Exception as exc:
            tb = traceback.format_exc()
            log.error("plugin failure in %s() for object %s\n%s", stage, object_id, tb)
            return RenderedObject(
                object_id=object_id,
                meta={},
                payload=b"",
                error={
                    "stage": stage,
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": tb,
                },
            )
        return RenderedObject(object_id=object_id, meta=meta, payload=payload)

    def _render_cached(self, object_id: str) -> RenderedObject:
        """Cache-aware render. Only ever runs on the worker thread."""
        with self._cache_lock:
            hit = self._cache.get(object_id)
            if hit is not None:
                self._cache.move_to_end(object_id)
                return hit
        rendered = self._render(object_id)
        with self._cache_lock:
            self._cache[object_id] = rendered
            self._cache.move_to_end(object_id)
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return rendered

    def is_cached(self, object_id: str) -> bool:
        """Whether a rendered payload is currently held for this object."""
        with self._cache_lock:
            return object_id in self._cache

    def clear_cache(self) -> None:
        """Drop every cached payload.

        Safe at any moment and from any thread — that is the point of the cache
        holding no state of record. Prefetch jobs already in flight simply
        repopulate it.
        """
        with self._cache_lock:
            self._cache.clear()

    def submit(self, object_id: str) -> Future[RenderedObject]:
        """Queue a render without waiting for it. Used by the prefetcher."""
        return self._executor.submit(self._render_cached, object_id)

    def render_blocking(self, object_id: str) -> RenderedObject:
        """Render one object, waiting for the worker thread. Used by the CLI and startup checks.

        Dispatches through the worker rather than running inline, so that FITS
        handles are touched from exactly one thread no matter who asks.
        """
        return self._executor.submit(self._render_cached, object_id).result()

    async def render(self, object_id: str) -> RenderedObject:
        """Render one object on the plugin worker thread without blocking the event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, self._render_cached, object_id)

    def close(self) -> None:
        """Shut the worker down and release FITS handles and the index connection."""
        self._executor.shutdown(wait=True)
        self._fits.close()
        self.index.close()
