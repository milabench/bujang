"""The "jsonl" event backend (the default): one JSON object per line, appended to a file."""

from __future__ import annotations

import json
import os
import threading
from typing import IO, Any

from .base import EventWriter, clean, default_path, prepare, rank

# the files of the event types that are not in the main one, with `event_writer`: the log records, the
# samples of each instrument
DEFAULT_FILES = {"log": "log", "gpu": "gpu", "cpu": "cpu", "io": "io", "network": "network"}


class JsonlWriter(EventWriter):
    """Events appended to a JSON lines file, one line each, written and flushed at once (thread safe).

    `path`: None for `default_path()` ($BUJANG_OUTPUT_DIR/data.jsonl). `static`: values added to the
    ``data`` of every line (``{"rank": 0}``), an event's own values win. The file opens on the first event.
    `files`: event type -> the file of its lines instead of `path` (``{"log": "log", "gpu": "gpu"}``), see
    `file_of`: relative to the folder of `path` (the output folder of the job by default), the rank
    added with several processes.
    """

    def __init__(
        self,
        path: str | os.PathLike | None = None,
        *,
        static: dict[str, Any] | None = None,
        files: dict[str, str] | None = None,
    ):
        super().__init__(static=static)
        self.path = prepare(default_path() if path is None else path)
        self.files = dict(files or {})
        self._routes: dict[str, JsonlWriter] = {}
        self._fp: IO[str] | None = None
        self._lock = threading.Lock()

    def file_of(self, name: str) -> str:
        """The path of the file `name` of `files`.

        Relative to the folder of `path` (``$BUJANG_OUTPUT_DIR`` by default), absolute and ``~`` paths
        as they are; ".jsonl" added when it has no extension (".jsonl", ".ndjson"); the rank before the
        extension when the job has several processes: ``gpu`` is ``<output>/gpu.jsonl`` or
        ``<output>/gpu.3.jsonl``, ``metrics/gpu.jsonl`` is ``<output>/metrics/gpu.3.jsonl``. All in
        `path` when it is os.devnull.
        """
        if self.path == os.path.abspath(os.devnull):
            return self.path
        base, ext = os.path.splitext(os.path.expanduser(name))
        if ext not in (".jsonl", ".ndjson"):
            base, ext = base + ext, ".jsonl"
        r = rank()
        file = f"{base}{ext}" if r is None else f"{base}.{r}{ext}"
        return prepare(os.path.join(os.path.dirname(self.path), file))

    def write(self, line: dict[str, Any]) -> None:
        name = self.files.get(line.get("type"))
        if name:
            with self._lock:
                route = self._routes.get(name)
                if route is None:
                    target = self.file_of(name)
                    route = self._routes[name] = self if target == self.path else JsonlWriter(target)
            if route is not self:
                route.write(line)
                return
        text = json.dumps(clean(line), default=str, ensure_ascii=False) + "\n"
        with self._lock:
            if self._fp is None:
                self._fp = open(self.path, "a", encoding="utf-8")
            self._fp.write(text)
            self._fp.flush()

    def close(self) -> None:
        super().close()
        with self._lock:
            routes, self._routes = self._routes, {}
            if self._fp is not None:
                self._fp.close()
                self._fp = None
        for route in routes.values():
            if route is not self:
                route.close()


__all__ = ["DEFAULT_FILES", "JsonlWriter"]
