"""The base of the event writers (`EventWriter`), and what they share: the file of a job's events
(`default_path`), the values JSON cannot hold (`clean`).

Standard library only: a job imports it without the dependencies of bujang.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections.abc import Iterable
from typing import Any


def clean(value: Any) -> Any:
    """`value` with the floats JSON cannot hold (NaN, infinities) as strings, tuples as lists"""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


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


def prepare(path: str | os.PathLike) -> str:
    """The absolute path, ~ expanded, its folder created"""
    target = os.path.abspath(os.path.expanduser(os.fspath(path)))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    return target


class EventWriter:
    """Where the events go: a subclass writes `write(line)`, the line of an event (``time``, ``type``,
    ``data`` with the `static` values), and `close()` when it holds something open.

    `static`: values added to the ``data`` of every line (``{"rank": 0}``), an event's own values win.
    """

    def __init__(self, *, static: dict[str, Any] | None = None):
        self.static = dict(static or {})
        self._handlers: list[tuple[logging.Logger, logging.Handler]] = []
        self._sampler = None

    def event(self, type: str, data: dict[str, Any] | None = None, /, **values: Any) -> None:
        """Write the values `data` and `values` as a line of type `type`"""
        data = {**self.static, **(data or {}), **values}
        self.write({"time": round(time.time(), 6), "type": str(type), "data": data})

    def write(self, line: dict[str, Any]) -> None:
        raise NotImplementedError

    def attach_logging(
        self,
        logger: str | logging.Logger = "",
        level: int | str = logging.INFO,
        *,
        propagate: bool | None = None,
    ) -> logging.Handler:
        """Write the records of `logger` (the root one by default: every logger) as lines of type "log"
        (``extra={"type": ...}`` to change it) with ``level``, ``logger``, ``message`` and ``exception``
        next to ``data``; until `close()`. `level`: of the logger and the handler. `propagate`: set the
        logger's propagate flag."""
        log = logger if isinstance(logger, logging.Logger) else logging.getLogger(logger or None)
        if isinstance(level, str):
            level = logging.getLevelName(level.upper())
            if not isinstance(level, int):
                raise ValueError(f"unknown log level {level!r}")
        handler = WriterHandler(self)
        handler.setLevel(level)
        log.addHandler(handler)
        log.setLevel(level)
        if propagate is not None:
            log.propagate = propagate
        # a subclass may not call EventWriter.__init__
        self.__dict__.setdefault("_handlers", []).append((log, handler))
        return handler

    def start_instruments(self, names: Iterable[str] = ("gpu",), interval: float = 1.0):
        """Sample the instruments `names` ("gpu", "cpu", "io", "network") every `interval` seconds as
        events of this writer, until `close()` (see `bujang.instrumentation.instrument`: one sampler
        per process, the first process of each node only)"""
        from ..instrument import start

        self._sampler = start(names, interval, push=self.event)
        return self._sampler

    def detach(self) -> None:
        """Stop writing the log records and the samples of the instruments"""
        for log, handler in self.__dict__.pop("_handlers", []):
            log.removeHandler(handler)
        self._handlers = []
        if getattr(self, "_sampler", None) is not None:
            from .. import instrument

            if instrument._sampler is self._sampler:
                instrument.stop()
            self._sampler = None

    def close(self) -> None:
        """Detach (see `detach`); subclasses close what they hold open, after ``super().close()``"""
        self.detach()

    def __enter__(self) -> EventWriter:
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class MultiWriter(EventWriter):
    """The same events to several writers (each adds its own `static` values)"""

    def __init__(self, writers: Iterable[EventWriter]):
        super().__init__()
        self.writers = list(writers)

    def write(self, line: dict[str, Any]) -> None:
        for writer in self.writers:
            writer.write({**line, "data": {**writer.static, **line["data"]}})

    def close(self) -> None:
        super().close()
        for writer in self.writers:
            writer.close()


# attributes every LogRecord has: the others come from `extra=`
RECORD_FIELDS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime", "taskName"}
# the type of a log record without ``extra={"type": ...}``
LOG_TYPE = "log"
_formatter = logging.Formatter()


def record_line(record: logging.LogRecord, static: dict[str, Any] | None = None) -> dict[str, Any]:
    """The line of a log record: ``time``, ``type`` ("log", or ``extra={"type": ...}``), ``level``,
    ``logger``, ``message``, ``data`` (`static`, ``extra={"data": {...}}`` and the other `extra=` fields),
    ``exception`` and ``stack`` when there are"""
    data = dict(static or {})
    own = getattr(record, "data", None)
    if isinstance(own, dict):
        data.update(own)
    elif own is not None:
        data["value"] = own
    for key, value in vars(record).items():
        if key not in RECORD_FIELDS and key not in ("type", "data") and not key.startswith("_"):
            data[key] = value
    entry: dict[str, Any] = {
        "time": round(record.created, 6),
        "type": str(getattr(record, "type", None) or LOG_TYPE),
        "level": record.levelname.lower(),
        "logger": record.name,
        "message": record.getMessage(),
        "data": data,
    }
    if record.exc_info:
        entry["exception"] = _formatter.formatException(record.exc_info)
    elif record.exc_text:
        entry["exception"] = record.exc_text
    if record.stack_info:
        entry["stack"] = _formatter.formatStack(record.stack_info)
    return entry


def is_log(line: dict[str, Any]) -> bool:
    """Whether `line` is a log record (`record_line`), not an event"""
    return isinstance(line.get("level"), str) and "message" in line


class WriterHandler(logging.Handler):
    """A `logging` handler writing the records with an EventWriter (`EventWriter.attach_logging`)"""

    def __init__(self, writer: EventWriter):
        super().__init__()
        self.writer = writer
        # a backend that logs while it writes (wandb) must not write that record again
        self._busy = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._busy, "on", False):
            return
        self._busy.on = True
        try:
            self.writer.write(record_line(record, self.writer.static))
        except Exception:
            self.handleError(record)
        finally:
            self._busy.on = False


__all__ = [
    "LOG_TYPE",
    "EventWriter",
    "MultiWriter",
    "WriterHandler",
    "clean",
    "default_path",
    "is_log",
    "prepare",
    "rank",
    "record_line",
]
