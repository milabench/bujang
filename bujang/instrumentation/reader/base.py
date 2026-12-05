"""What reads a data file: a `DataProcessor` takes the files it knows (`match`) and gives their rows,
each with its event (`read`) and the role of each event (`role`). The file can be anything: a plugin
gives its processors (`Plugin.data_processors()`), tried before the JSONL one.

`RecordProcessor` is the base of the formats made of records (JSON lines, CSV rows, ...): `records`
reads the file, `unwrap` makes a row of each record with the generic rules below. `bujang.instrumentation.reader.jsonl`
is the template of one.

The generic rules, for any record that is an object: the records are grouped by their ``type`` (the
"event" of the schema and of the rows query; ``event`` is read when there is no ``type``, "" when
neither). The values of ``data`` (the format of `bujang.instrumentation`:
``{"time": 1764597960.1, "type": "train", "data": {"loss": 0.4}}``) are spread next to the other keys
of the record, a ``data`` that is not an object becomes ``value``. The rows keep their nesting: a
Vega-Lite / Altair field ``gpudata.0.power`` reads it directly.

Each event has a role: plotted (`METRIC`), shown in the log view (`LOG`), or neither (`OTHER`: a
command's output lines, its config).
"""

from __future__ import annotations

import os
from collections.abc import Iterator

NO_EVENT = ""

# the role of an event (DataProcessor.role)
METRIC, LOG, OTHER = "metric", "log", "other"
ROLES = (METRIC, LOG, OTHER)

# events of the generic rules that are neither plotted nor logs: the output of a command, its config, timings
OTHER_EVENTS = frozenset({"line", "config", "meta", "start", "end", "stop", "error", "span", "lap"})


def unwrap(record):
    """(type, row) of a record, ``data`` spread in the row; None when the record is not an object"""
    if not isinstance(record, dict):
        return None
    kind = record.get("type")
    if not isinstance(kind, str):
        kind = record.get("event")
    kind = kind if isinstance(kind, str) else NO_EVENT
    if "data" not in record:
        row = dict(record)
    else:
        row = {k: v for k, v in record.items() if k not in ("data", "event")}
        data = record["data"]
        if isinstance(data, dict):
            row.update(data)
        else:
            row["value"] = data
    if kind:
        row["type"] = kind
    return kind, row


def generic_role(event: str, row: dict) -> str:
    """The role of the generic rules: a `logging` record is a log, OTHER_EVENTS are neither, the rest is plotted"""
    if event == "log" or (isinstance(row.get("level"), str) and "message" in row):
        return LOG
    if event in OTHER_EVENTS:
        return OTHER
    return METRIC


class DataProcessor:
    """Reads the data files it takes: their rows and the role of their events.

    Subclass it (or `RecordProcessor` for a file of records) and give it from
    `Plugin.data_processors()`, an object or the class.
    """

    # shown with each file (GET /jobs/<id>/data "processor"); part of the schema cache key
    name = ""

    def match(self, path: str) -> bool:
        """Whether this processor reads the file `path` (hidden files and links are never read).
        Called on every file of the artifact folders: keep it cheap."""
        return False

    def read(self, path: str) -> Iterator[tuple[str, dict]]:
        """(event, row) of the file, in order. Keep it lazy and skip what cannot be read rather than
        raise: a job may still be writing the file. An OSError is reported as the file's error, any
        other exception skips the file with a warning."""
        raise NotImplementedError

    def role(self, event: str, row: dict) -> str:
        """METRIC (plotted), LOG (the log view) or OTHER (neither) for a row of `event`; the schema
        gives an event the role of its first row"""
        return generic_role(event, row)

    def stem(self, name: str) -> str:
        """The `_name` of the rows of the file `name`: the name without its extension"""
        return os.path.splitext(name)[0]

    def __repr__(self):
        return f"{type(self).__name__}({self.name!r})"


class RecordProcessor(DataProcessor):
    """A file of records (a JSON line, a CSV row, ...): `records` reads them, `unwrap` makes rows of
    them with the generic rules. A subclass gives `name`, `suffixes` and `records`."""

    # the file names it takes (`match`); `stem` removes them
    suffixes: tuple[str, ...] = ()

    def match(self, path):
        return os.path.basename(path).endswith(tuple(self.suffixes))

    def records(self, path: str) -> Iterator:
        """The records of the file (any Python value), in order; same rules as `read`"""
        raise NotImplementedError

    def unwrap(self, record) -> tuple[str, dict] | None:
        """(event, row) of a record, None to skip it"""
        return unwrap(record)

    def read(self, path):
        for record in self.records(path):
            item = self.unwrap(record)
            if item is not None:
                yield item

    def first(self, path: str, max_records: int = 20) -> dict | None:
        """The first dict among the first `max_records` records, None when there is none: for a
        `match` that looks at the content (``super().match(path) and "kind" in (self.first(path) or {})``)"""
        try:
            for _, record in zip(range(max_records), self.records(path)):
                if isinstance(record, dict):
                    return record
        except Exception:
            pass
        return None

    def stem(self, name):
        for suffix in self.suffixes:
            if name.endswith(suffix):
                return name[: -len(suffix)]
        return super().stem(name)
