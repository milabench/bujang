"""The JSON lines files of the jobs kept parsed in memory, read as they grow: each sync costs the lines it added,
not the whole file again (`JsonlTail`). Used by the server's data routes when the ``data_tail_reader`` setting
is on (`bujang.server.service`)::

    live = LiveData(max_rows=2_000_000)
    live.schema(path)              # what files.scan(path) gives, updated with the new lines only
    rows(files, read=live.read)    # files.rows over the rows kept in memory

Only the files of the JSONL processor itself (`files.processor_for` gives `JSONL`, or a subclass that keeps its
`records`); for the others `read` falls back to ``processor.read``. A file rewritten (the job restarted) is read
again from the start. Each file keeps its last `max_file_rows` rows; the files read least recently are dropped
when they hold more than `max_rows` rows in all (they are read again from the start when asked).
"""

from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict, deque
from collections.abc import Iterator

from .base import DataProcessor, RecordProcessor
from .files import SchemaBuilder
from .jsonl import JsonlProcessor
from .tail import JsonlTail

log = logging.getLogger(__name__)

# rows kept in memory, in all and per file (about 1.7 KB each: 500000 rows is about 850 MB). A file keeps twice the
# rows a request gives by default (files.DEFAULT_ROWS); a request asking for more reads the file
MAX_ROWS = 500_000
MAX_FILE_ROWS = 100_000
# reads of one refresh (JsonlTail reads at most 64 MB each)
MAX_READS = 64


def tails(processor: DataProcessor) -> bool:
    """Whether the files of `processor` can be tailed incrementally by `LiveData`:
    either the built-in `JsonlProcessor` or a custom `DataProcessor` defining `open_tail(path)`."""
    if callable(getattr(processor, "open_tail", None)):
        return True
    return (
        isinstance(processor, JsonlProcessor)
        and isinstance(processor, RecordProcessor)
        and type(processor).records is JsonlProcessor.records
    )


class LiveFile:
    """One file: its tail, its last rows (event, row) and the schema of all of them"""

    def __init__(self, path: str, processor: DataProcessor, max_rows: int):
        self.path = path
        self.processor = processor
        self.max_rows = max_rows
        open_tail = getattr(processor, "open_tail", None)
        if callable(open_tail):
            self.tail = open_tail(path)
            self._custom_tail = True
        else:
            self.tail = JsonlTail(path)
            self._custom_tail = False
        self.lock = threading.Lock()
        self._start()

    def _start(self) -> None:
        self.rows: deque = deque(maxlen=self.max_rows)
        self.snapshots: dict[str, list[tuple[str, dict]]] = {}
        self.schema = SchemaBuilder(self.processor)
        # rows that are not in `rows` anymore (the oldest, over max_rows)
        self.dropped = 0
        self._json: dict | None = None

    def refresh(self) -> int:
        """Read what was added to the file; the number of rows added"""
        added = 0
        snapshot_events: frozenset[str] = frozenset(getattr(self.tail, "snapshot_events", ()))
        for _ in range(MAX_READS):
            if not self.tail.changed():
                break
            records = self.tail.read()
            if self.tail.restarted:
                self._start()
            pending_snapshots: dict[str, list[tuple[str, dict]]] = {}
            for record in records:
                item = record if self._custom_tail else self.processor.unwrap(record)
                if item is None:
                    continue
                ev = item[0]
                if ev in snapshot_events:
                    pending_snapshots.setdefault(ev, []).append(item)
                    self.schema.add(*item)
                    added += 1
                    continue
                if len(self.rows) == self.max_rows:
                    self.dropped += 1
                self.rows.append(item)
                self.schema.add(*item)
                added += 1
            if pending_snapshots:
                self.snapshots.update(pending_snapshots)
            if not records and not self.tail.restarted:
                break
        if added:
            self._json = None
        return added

    def all_rows(self) -> list[tuple[str, dict]]:
        if not self.snapshots:
            return list(self.rows)
        out = list(self.rows)
        for items in self.snapshots.values():
            out.extend(items)
        return out

    def schema_json(self) -> dict:
        if self._json is None:
            self._json = self.schema.to_json()
        return self._json


class LiveData:
    """The `LiveFile` of each file asked for, the least recently used dropped over `max_rows` rows in all"""

    def __init__(self, max_rows: int = MAX_ROWS, max_file_rows: int = MAX_FILE_ROWS):
        self.max_rows = max_rows
        self.max_file_rows = max(1, min(max_file_rows, max_rows))
        self.files: OrderedDict[str, LiveFile] = OrderedDict()
        self.lock = threading.Lock()

    def file(self, path: str, processor: DataProcessor) -> LiveFile:
        """The file `path` read up to its end"""
        key = os.path.realpath(path)
        with self.lock:
            live = self.files.get(key)
            if live is None or live.processor is not processor:
                live = self.files[key] = LiveFile(key, processor, self.max_file_rows)
            self.files.move_to_end(key)
        with live.lock:
            if not os.path.exists(key):
                with self.lock:
                    self.files.pop(key, None)
                raise FileNotFoundError(path)
            live.refresh()
        self._trim()
        return live

    def _trim(self) -> None:
        with self.lock:
            total = sum(len(f.rows) for f in self.files.values())
            while total > self.max_rows and len(self.files) > 1:
                _, dropped = self.files.popitem(last=False)
                total -= len(dropped.rows)

    def schema(self, path: str, processor: DataProcessor) -> dict:
        """What `files.scan` gives, from the rows read so far"""
        live = self.file(path, processor)
        with live.lock:
            return live.schema_json()

    def read(self, path: str, processor: DataProcessor, complete: bool = True) -> Iterator[tuple[str, dict]]:
        """The (event, row) of the file, for `files.rows(read=...)`: from memory when `processor` is the JSONL one,
        else ``processor.read(path)``. `complete`: every row (the file is read again when its first rows were
        dropped from memory); False: the last `max_file_rows` are enough (``rows(latest=True)``). Do not change
        the rows."""
        if not tails(processor):
            return processor.read(path)
        live = self.file(path, processor)
        with live.lock:
            if complete and live.dropped:
                return processor.read(path)
            return iter(live.all_rows())

    def forget(self, path: str) -> None:
        with self.lock:
            self.files.pop(os.path.realpath(path), None)


__all__ = ["MAX_FILE_ROWS", "MAX_ROWS", "LiveData", "LiveFile", "tails"]
