"""JSON lines in the format the bujang job pages plot: events written directly, and `logging` records.

Standard library only: a job installs bujang without its dependencies (``pip install --no-deps bujang``)
and imports `bujang.instrumentation` alone.

One JSON object per line. ``time`` (epoch seconds) and ``type`` are always there, the values are in
``data``::

    {"time": 1764597960.123, "type": "train", "data": {"epoch": 1, "loss": 0.42}}

The job page groups the lines of a file by ``type`` and plots the fields of ``data`` (``loss``,
``gpu.0.power`` for nested values). Any program can write this shape itself; only ``time`` and ``type``
are required.

Two ways to write it, used together or alone:

* `event()`: training data (losses, throughput, accuracy), written straight to a file, no `logging`::

      from bujang.instrumentation import event
      event("train", epoch=1, step=100, loss=0.42)   # $BUJANG_OUTPUT_DIR/data.jsonl
      event("test", {"accuracy": 0.98})

  `setup_events(path, static=...)` chooses the file first; `JsonlWriter` is the same for a file of
  your own (``with JsonlWriter("gpu.jsonl") as gpu: gpu.event("gpu", util=0.93)``).

* `setup_jsonl()`: a `logging` handler; the records get ``type`` "log" (``extra={"type": ...}`` to
  change it), and ``level``, ``logger``, ``message``, ``exception`` next to ``data``::

      setup_jsonl()                                  # $BUJANG_OUTPUT_DIR/log.jsonl, the root logger
      logging.getLogger("mnist").info("saved", extra={"path": "model.pt"})   # data {"path": ...}

  Every logger that reaches the handler is written (third party libraries too, with the root logger).
  It also starts the voir instruments, when voir is installed: the GPUs are sampled every second, as "gpu"
  events (`bujang.instrumentation.instruments`; ``setup_jsonl(instruments=("gpu", "cpu"), interval=5)``).

Each process writes its own files (`default_path` adds the rank): processes appending to one file can
mix their lines. NaN and infinities, not JSON, are written as the strings "nan", "inf", "-inf".
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections.abc import Iterable
from typing import IO, Any

# attributes every LogRecord has: the others come from `extra=`
_RECORD_FIELDS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime", "taskName"}

DEFAULT_TYPE = "log"


def clean(value: Any) -> Any:
    """`value` with the floats JSON cannot hold (NaN, infinities) as strings, tuples as lists"""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


class JsonlFormatter(logging.Formatter):
    """A log record as one line of JSON.

    The record's ``type`` and ``data`` come from ``extra={"type": ..., "data": {...}}``; the other
    `extra=` fields are added to ``data``. `static`: values added to the ``data`` of every line
    (``{"rank": 0, "host": "cn-a001"}``), a record's own values win.
    """

    def __init__(self, static: dict[str, Any] | None = None):
        super().__init__()
        self.static = dict(static or {})

    def to_dict(self, record: logging.LogRecord) -> dict[str, Any]:
        data = dict(self.static)
        own = getattr(record, "data", None)
        if isinstance(own, dict):
            data.update(own)
        elif own is not None:
            data["value"] = own
        for key, value in vars(record).items():
            if key not in _RECORD_FIELDS and key not in ("type", "data") and not key.startswith("_"):
                data[key] = value
        entry: dict[str, Any] = {
            "time": round(record.created, 6),
            "type": str(getattr(record, "type", None) or DEFAULT_TYPE),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
            "data": data,
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        elif record.exc_text:
            entry["exception"] = record.exc_text
        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)
        return entry

    def format(self, record: logging.LogRecord) -> str:
        # one line whatever the content: newlines of messages and tracebacks are escaped by JSON
        return json.dumps(clean(self.to_dict(record)), default=str, ensure_ascii=False)


def rank() -> int | None:
    """The rank of this process when the job has several (torchrun, srun), else None"""
    for size, rank_ in (("WORLD_SIZE", "RANK"), ("SLURM_NTASKS", "SLURM_PROCID")):
        try:
            if int(os.environ.get(size, "1")) > 1:
                return int(os.environ[rank_])
        except (KeyError, ValueError):
            continue
    return None


def default_path(name: str = "data") -> str:
    """``<folder>/<name>.jsonl``, ``<name>.<rank>.jsonl`` when the job has several processes.

    The folder is $BUJANG_OUTPUT_DIR (the job's output/, synced back and plotted by the job page),
    the current folder outside a bujang job.
    """
    folder = os.environ.get("BUJANG_OUTPUT_DIR") or os.getcwd()
    r = rank()
    return os.path.join(folder, f"{name}.jsonl" if r is None else f"{name}.{r}.jsonl")


def _target(handler: logging.Handler) -> str | None:
    if isinstance(handler, logging.FileHandler):
        return os.path.abspath(handler.baseFilename)
    if isinstance(handler, logging.StreamHandler):
        return f"<stream {id(handler.stream)}>"
    return None


def setup_jsonl(
    path: str | os.PathLike | None = None,
    *,
    logger: str | logging.Logger = "",
    level: int | str = logging.INFO,
    stream: IO[str] | None = None,
    static: dict[str, Any] | None = None,
    propagate: bool | None = None,
    instruments: Iterable[str] | None = None,
    interval: float = 1.0,
) -> logging.Handler:
    """Send `logger` (the root one by default: every logger) to JSON lines.

    `path`: a file, appended to (its folder is created, ~ expanded); None: `stream` when given,
    else `default_path("log")` ($BUJANG_OUTPUT_DIR/log.jsonl).
    `level`: of the logger and the handler. `static`: see JsonlFormatter.
    `propagate`: set the logger's propagate flag (False: only this handler writes its records).
    `instruments`: the voir instruments to start ("gpu", "cpu", "io", "network"), sampled every `interval`
    seconds and written by `event()`; () for none. None: "gpu" for the log of a job (no `path` nor
    `stream`), none otherwise.
    Returns the handler; one already writing to the same target is reused, not doubled.
    """
    log = logger if isinstance(logger, logging.Logger) else logging.getLogger(logger or None)
    if isinstance(level, str):
        level = logging.getLevelName(level.upper())
        if not isinstance(level, int):
            raise ValueError(f"unknown log level {level!r}")

    of_job = path is None and stream is None
    if of_job:
        path = default_path("log")
    if path is not None:
        target = _prepare(path)
    else:
        target = f"<stream {id(stream)}>"

    handler = next(
        (h for h in log.handlers if isinstance(h.formatter, JsonlFormatter) and _target(h) == target),
        None,
    )
    if handler is None:
        handler = logging.FileHandler(target, encoding="utf-8") if path is not None else logging.StreamHandler(stream)
        log.addHandler(handler)
    handler.setFormatter(JsonlFormatter(static=static))
    handler.setLevel(level)
    log.setLevel(level)
    if propagate is not None:
        log.propagate = propagate
    if instruments is not None or of_job:
        from . import instruments as voir_instruments

        voir_instruments.start(voir_instruments.DEFAULT if instruments is None else instruments, interval)
    return handler


def _prepare(path: str | os.PathLike) -> str:
    """The absolute path, ~ expanded, its folder created"""
    target = os.path.abspath(os.path.expanduser(os.fspath(path)))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    return target


class JsonlWriter:
    """Events appended to a JSON lines file, one line each, written and flushed at once (thread safe).

    `path`: None for `default_path()` ($BUJANG_OUTPUT_DIR/data.jsonl). `static`: values added to the
    ``data`` of every line (``{"rank": 0}``), an event's own values win. The file opens on the first event.
    """

    def __init__(self, path: str | os.PathLike | None = None, *, static: dict[str, Any] | None = None):
        self.path = _prepare(default_path() if path is None else path)
        self.static = dict(static or {})
        self._fp: IO[str] | None = None
        self._lock = threading.Lock()

    def event(self, type: str, data: dict[str, Any] | None = None, /, **values: Any) -> None:
        """Write the values `data` and `values` as a line of type `type`"""
        line = {"time": round(time.time(), 6), "type": str(type), "data": {**self.static, **(data or {}), **values}}
        text = json.dumps(clean(line), default=str, ensure_ascii=False) + "\n"
        with self._lock:
            if self._fp is None:
                self._fp = open(self.path, "a", encoding="utf-8")
            self._fp.write(text)
            self._fp.flush()

    def close(self) -> None:
        with self._lock:
            if self._fp is not None:
                self._fp.close()
                self._fp = None

    def __enter__(self) -> JsonlWriter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


_writer: JsonlWriter | None = None
_writer_lock = threading.Lock()


def setup_events(path: str | os.PathLike | None = None, *, static: dict[str, Any] | None = None) -> JsonlWriter:
    """Set the file `event()` writes to (see JsonlWriter); the previous one is closed"""
    global _writer
    with _writer_lock:
        if _writer is not None:
            _writer.close()
        _writer = JsonlWriter(path, static=static)
        return _writer


def event(type: str, data: dict[str, Any] | None = None, /, **values: Any) -> None:
    """Write the values `data` and `values` as a line of type `type`, to the file of `setup_events`
    ($BUJANG_OUTPUT_DIR/data.jsonl when it was not called)"""
    (_writer or _default_writer()).event(type, data, **values)


def _default_writer() -> JsonlWriter:
    global _writer
    with _writer_lock:
        if _writer is None:
            _writer = JsonlWriter()
        return _writer


def read_jsonl(path: str | os.PathLike) -> list[dict[str, Any]]:
    """The records of a JSON lines log (lines that are not JSON are skipped)"""
    out = []
    with open(os.path.expanduser(os.fspath(path)), encoding="utf-8") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


__all__ = [
    "JsonlFormatter",
    "JsonlWriter",
    "clean",
    "default_path",
    "event",
    "rank",
    "read_jsonl",
    "setup_events",
    "setup_jsonl",
]
