"""Where the events of `bujang.instrumentation.event()` go: one module per backend.

* `jsonl` (`JsonlWriter`, the default): a JSON lines file, $BUJANG_OUTPUT_DIR/data.jsonl
* `wandb` (`WandbWriter`): a wandb run
* `null` (`NullWriter`): nowhere

One writer takes the events, and with ``attach_logging=True`` the `logging` records, with
``instruments=["gpu"]`` the samples of the instruments; the jsonl backend writes each kind to its own file
(`files`, by event type: data.jsonl for the events, log.jsonl, gpu.jsonl, ...)::

    log = event_writer(attach_logging=True, instruments=["gpu"])
    log.event("train", epoch=1, loss=0.42)      # data.jsonl
    logging.getLogger("mnist").info("saved")    # log.jsonl

`event_writer(backend)` makes the writer of a backend, several with "jsonl,wandb" (`MultiWriter`);
$BUJANG_EVENT_BACKEND chooses it when the job does not say::

    log = event_writer("wandb", project="mnist")
    log.event("train", epoch=1, loss=0.42)         # wandb.log({"train/epoch": 1, "train/loss": 0.42})

A backend is an `EventWriter` subclass (or a function returning one) taking the keywords ``path``,
``static`` and its own options: a new module here and an entry of `BACKENDS`, or, from another
package, the entry point group ``bujang.event_writers``::

    [project.entry-points."bujang.event_writers"]
    mlflow = "my_package.writer:MlflowWriter"

Backends are loaded in the job, without the bujang plugins (`bujang.plugin`); standard library only.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from typing import Any

from .base import (
    LOG_TYPE,
    EventWriter,
    MultiWriter,
    WriterHandler,
    clean,
    default_path,
    is_log,
    prepare,
    rank,
    record_line,
)
from .jsonl import DEFAULT_FILES, JsonlWriter

# backend name -> EventWriter class or factory; a "module:attribute" string is imported when used
BACKENDS: dict[str, Any] = {
    "jsonl": "bujang.instrumentation.writer.jsonl:JsonlWriter",
    "wandb": "bujang.instrumentation.writer.wandb:WandbWriter",
    "null": "bujang.instrumentation.writer.null:NullWriter",
}
ENTRY_POINT_GROUP = "bujang.event_writers"
BACKEND_ENV = "BUJANG_EVENT_BACKEND"


def _load(spec: str) -> Any:
    import importlib

    module, _, attribute = spec.partition(":")
    obj = importlib.import_module(module)
    for part in attribute.split(".") if attribute else ():
        obj = getattr(obj, part)
    return obj


def backend(name: str) -> Any:
    """The EventWriter class (or factory) of the backend `name`: built in or added to `BACKENDS`, an
    entry point of the group ``bujang.event_writers``, or a ``module:attribute`` path"""
    found = BACKENDS.get(name)
    if found is None:
        from importlib.metadata import entry_points

        for ep in entry_points(group=ENTRY_POINT_GROUP):
            if ep.name == name:
                found = ep.value
                break
    if found is None and ":" in name:
        found = name
    if found is None:
        raise ValueError(f"unknown event backend {name!r} (known: {', '.join(backends())})")
    if isinstance(found, str):
        found = BACKENDS[name] = _load(found)
    return found


def backends() -> list[str]:
    """The names of the backends: built in, added to `BACKENDS`, installed (entry points)"""
    from importlib.metadata import entry_points

    return sorted(set(BACKENDS) | {ep.name for ep in entry_points(group=ENTRY_POINT_GROUP)})


def event_writer(
    backend_: str | Iterable[str] | None = None,
    /,
    *,
    path: str | os.PathLike | None = None,
    static: dict[str, Any] | None = None,
    files: dict[str, str] | None = None,
    attach_logging: bool | str | logging.Logger = False,
    level: int | str = logging.INFO,
    instruments: Iterable[str] = (),
    interval: float = 1.0,
    **options: Any,
) -> EventWriter:
    """A writer of events: ``log = event_writer(); log.event("train", loss=0.42)``.

    `backend_`: a backend name ("jsonl", "wandb", "null", an installed one) or several (a list, or
    "jsonl,wandb": the events go to each); None: $BUJANG_EVENT_BACKEND, else "jsonl". `path`: the main
    file of the jsonl backend (`default_path()`, data.jsonl, when None). `static`: values added to every
    line. `files`: the event types written to other files by the jsonl backend, `DEFAULT_FILES` when None
    (log.jsonl, gpu.jsonl, ...), {} for all in `path`.
    `attach_logging`: write the `logging` records too: True for the root logger (every logger), or a
    logger (name), at `level`. `instruments`: sample them every `interval` seconds ("gpu", "cpu", "io",
    "network"). Both stop with `close()`.
    `options`: given to the backends (``project="mnist"`` for wandb), each one taking those it accepts.
    """
    if backend_ is None:
        backend_ = os.environ.get(BACKEND_ENV) or "jsonl"
    names = backend_.split(",") if isinstance(backend_, str) else [str(n) for n in backend_]
    names = [n.strip() for n in names if n.strip()] or ["jsonl"]
    options["files"] = DEFAULT_FILES if files is None else files
    writers = [_make(name, path, static, options) for name in names]
    writer = writers[0] if len(writers) == 1 else MultiWriter(writers)
    if attach_logging is not False and attach_logging is not None:
        writer.attach_logging("" if attach_logging is True else attach_logging, level)
    instruments = list(instruments or ())
    if instruments:
        writer.start_instruments(instruments, interval)
    return writer


def _make(name: str, path, static, options) -> EventWriter:
    import inspect

    factory = backend(name)
    kwargs = {"static": static, **options}
    if path is not None:
        kwargs["path"] = path
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):
        params = None
    if params is not None and not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        kwargs = {k: v for k, v in kwargs.items() if k in params}
    writer = factory(**kwargs)
    if not callable(getattr(writer, "event", None)):
        raise TypeError(f"event backend {name!r} gave {writer!r}, not an EventWriter")
    return writer


__all__ = [
    "BACKENDS",
    "BACKEND_ENV",
    "DEFAULT_FILES",
    "LOG_TYPE",
    "ENTRY_POINT_GROUP",
    "EventWriter",
    "JsonlWriter",
    "MultiWriter",
    "WriterHandler",
    "backend",
    "backends",
    "clean",
    "default_path",
    "event_writer",
    "is_log",
    "prepare",
    "rank",
    "record_line",
]
