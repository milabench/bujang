"""JSON lines in the format the bujang job pages plot: events written directly, and `logging` records.

Standard library only: a job installs bujang without its dependencies (``pip install --no-deps bujang``)
and imports `bujang.instrumentation` alone.

One JSON object per line. ``time`` (epoch seconds) and ``type`` are always there, the values are in
``data``::

    {"time": 1764597960.123, "type": "train", "data": {"epoch": 1, "loss": 0.42}}

The job page groups the lines of a file by ``type`` and plots the fields of ``data`` (``loss``,
``gpu.0.power`` for nested values). Any program can write this shape itself; only ``time`` and ``type``
are required.

One writer takes it all: the events, the `logging` records, the samples of the instruments, each kind
in its own file (by type, `files`)::

    from bujang.instrumentation import event, setup_events

    setup_events(attach_logging=True, instruments=["gpu"])
    event("train", epoch=1, step=100, loss=0.42)   # $BUJANG_OUTPUT_DIR/data.jsonl
    event("test", {"accuracy": 0.98})
    logging.getLogger("mnist").info("saved", extra={"path": "model.pt"})   # log.jsonl, data {"path": ...}
                                                   # gpu.jsonl: the GPUs sampled every second

* `event()`: the writer of `setup_events`, data.jsonl alone when it was not called.
* `attach_logging`: a `logging` handler on the root logger (every logger, third party libraries too) or
  on the logger given; the records get ``type`` "log" (``extra={"type": ...}`` to change it), and
  ``level``, ``logger``, ``message``, ``exception`` next to ``data``.
* `instruments`: the voir instruments ("gpu", "cpu", "io", "network", `bujang.instrumentation.instrument`).
* `event_writer(...)`: the same arguments, a writer of your own (``log = event_writer(); log.event(...)``);
  `JsonlWriter(path)` a file of your own.
* The backend: "jsonl" (the default), "wandb", "null", one an installed package registers, several with
  "jsonl,wandb" (`bujang.instrumentation.writer`, one module per backend); $BUJANG_EVENT_BACKEND chooses
  it for a job that does not say.

Each process writes its own files (`default_path` adds the rank): processes appending to one file can
mix their lines. NaN and infinities, not JSON, are written as the strings "nan", "inf", "-inf".
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterable
from typing import Any

from .writer import (
    EventWriter,
    JsonlWriter,
    MultiWriter,
    backend,
    backends,
    clean,
    default_path,
    event_writer,
    rank,
)

_writer: EventWriter | None = None
_writer_lock = threading.Lock()


def setup_events(
    path: str | os.PathLike | None = None,
    *,
    static: dict[str, Any] | None = None,
    backend: str | Iterable[str] | None = None,
    **options: Any,
) -> EventWriter:
    """Set where `event()` writes (see `event_writer`: data.jsonl by default, the other files of
    `files`); the previous writer is closed. The one call of a training script::

        setup_events(attach_logging=True, instruments=["gpu"])   # data.jsonl, log.jsonl, gpu.jsonl
    """
    global _writer
    writer = event_writer(backend, path=path, static=static, **options)
    with _writer_lock:
        if _writer is not None:
            _writer.close()
        _writer = writer
        return _writer


def event(type: str, data: dict[str, Any] | None = None, /, **values: Any) -> None:
    """Write the values `data` and `values` as a line of type `type`, to the file of `setup_events`
    ($BUJANG_OUTPUT_DIR/data.jsonl when it was not called)"""
    (_writer or _default_writer()).event(type, data, **values)


def _default_writer() -> EventWriter:
    global _writer
    with _writer_lock:
        if _writer is None:
            _writer = event_writer()
        return _writer


__all__ = [
    "EventWriter",
    "JsonlWriter",
    "MultiWriter",
    "backend",
    "backends",
    "clean",
    "default_path",
    "event",
    "event_writer",
    "rank",
    "setup_events",
]
