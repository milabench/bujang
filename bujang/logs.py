"""JSON lines logging with the standard `logging` library.

One JSON object per line, easy to grep, `jq` or load with pandas::

    {"ts": "2026-11-29T22:41:03.512+00:00", "level": "INFO", "logger": "bujang", "message": "BOOK KEEPING mila",
     "module": "service", "func": "_book_keeping", "line": 702, "process": 4242, "thread": "MainThread"}

Fields given with ``extra=`` are kept, the traceback of ``log.exception(...)`` is in ``exc``::

    import logging
    from bujang.logs import setup_jsonl

    setup_jsonl("~/logs/bujang.jsonl")                # the `bujang` logger, INFO and above
    setup_jsonl(logger="", level="DEBUG")              # the root logger, to stderr
    logging.getLogger("bujang").info("submitted", extra={"job_id": 4242, "cluster": "mila"})

Calling `setup_jsonl` again with the same target does not add a second handler.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime
from typing import IO, Any

# attributes every LogRecord has: the others come from `extra=`
_RECORD_FIELDS = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime", "taskName"}


class JsonlFormatter(logging.Formatter):
    """A log record as one line of JSON.

    `static`: fields added to every line (``{"service": "bujang", "host": "..."}``).
    `fields`: the record attributes to write besides ts / level / logger / message (None: the default
    set, module, func, line, process, thread).
    """

    DEFAULT_FIELDS = ("module", "func", "line", "process", "thread")
    _ATTRIBUTES = {"func": "funcName", "line": "lineno", "thread": "threadName", "path": "pathname"}

    def __init__(self, static: dict[str, Any] | None = None, fields: tuple[str, ...] | None = None):
        super().__init__()
        self.static = dict(static or {})
        self.fields = self.DEFAULT_FIELDS if fields is None else tuple(fields)

    def to_dict(self, record: logging.LogRecord) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in self.fields:
            entry[name] = getattr(record, self._ATTRIBUTES.get(name, name), None)
        entry.update(self.static)
        # extra={...}
        for key, value in vars(record).items():
            if key not in _RECORD_FIELDS and not key.startswith("_") and key not in entry:
                entry[key] = value
        if record.exc_info:
            entry["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:
            entry["exc"] = record.exc_text
        if record.stack_info:
            entry["stack"] = self.formatStack(record.stack_info)
        return entry

    def format(self, record: logging.LogRecord) -> str:
        # one line whatever the content: newlines of messages and tracebacks are escaped by JSON
        return json.dumps(self.to_dict(record), default=str, ensure_ascii=False)


def _target(handler: logging.Handler) -> str | None:
    if isinstance(handler, logging.FileHandler):
        return os.path.abspath(handler.baseFilename)
    if isinstance(handler, logging.StreamHandler):
        return f"<stream {id(handler.stream)}>"
    return None


def setup_jsonl(
    path: str | os.PathLike | None = None,
    *,
    logger: str | logging.Logger = "bujang",
    level: int | str = logging.INFO,
    stream: IO[str] | None = None,
    static: dict[str, Any] | None = None,
    fields: tuple[str, ...] | None = None,
    propagate: bool | None = None,
) -> logging.Handler:
    """Send `logger` (the `bujang` one by default, "" for the root logger) to JSON lines.

    `path`: a file, appended to (its folder is created, ~ expanded); None: `stream` (stderr).
    `level`: of the logger and the handler. `static` / `fields`: see JsonlFormatter.
    `propagate`: set the logger's propagate flag (False: only this handler writes its records).
    Returns the handler; one already writing to the same target is reused, not doubled.
    """
    log = logger if isinstance(logger, logging.Logger) else logging.getLogger(logger or None)
    if isinstance(level, str):
        level = logging.getLevelName(level.upper())
        if not isinstance(level, int):
            raise ValueError(f"unknown log level {level!r}")

    if path is not None:
        filename = os.path.abspath(os.path.expanduser(os.fspath(path)))
        os.makedirs(os.path.dirname(filename), exist_ok=True)
        target = filename
    else:
        stream = stream if stream is not None else sys.stderr
        target = f"<stream {id(stream)}>"

    handler = next(
        (h for h in log.handlers if isinstance(h.formatter, JsonlFormatter) and _target(h) == target),
        None,
    )
    if handler is None:
        handler = logging.FileHandler(target, encoding="utf-8") if path is not None else logging.StreamHandler(stream)
        log.addHandler(handler)
    handler.setFormatter(JsonlFormatter(static=static, fields=fields))
    handler.setLevel(level)
    log.setLevel(level)
    if propagate is not None:
        log.propagate = propagate
    return handler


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
