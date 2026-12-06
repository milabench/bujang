"""Reading the data files of a job's artifact folders (output/, the `artifact_dirs` setting): which
files, their schema (events and fields, with types and ranges; cached per path, mtime, size and
processor) and their rows, for the job pages' plots and log view.

Each file is read by the first processor of the plugins that takes it, else `JSONL`; a file none
takes is not data.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable

from .base import METRIC, ROLES, DataProcessor
from .jsonl import JSONL

log = logging.getLogger(__name__)

# the fields of a schema: nesting depth, a list of scalars is expanded up to this length
MAX_DEPTH = 5
MAX_LIST = 16
# per event, the fields reported and the distinct string values kept
MAX_FIELDS = 400
MAX_VALUES = 50
# rows returned by default / at most
DEFAULT_ROWS = 50_000
MAX_ROWS = 500_000
# files whose schema is kept
CACHE_SIZE = 1024


def processor_for(path: str, processors: Iterable[DataProcessor] = ()) -> DataProcessor | None:
    """The first of `processors`, then the JSONL one, that takes the file; None when none does (not a
    data file)"""
    if os.path.basename(path).startswith("."):
        return None
    for processor in (*processors, JSONL):
        try:
            if processor.match(path):
                return processor
        except Exception as exc:
            log.warning("data processor %s: match(%s) failed: %s", processor.name, path, exc)
    return None


def is_data_file(path: str, processors: Iterable[DataProcessor] = ()) -> bool:
    return processor_for(path, processors) is not None


def _kind(value) -> str | None:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    return None


def _leaves(value, prefix="", depth=0):
    """(dotted name, scalar) of a row, the dicts and short lists of scalars walked"""
    if isinstance(value, dict):
        if depth >= MAX_DEPTH:
            return
        for key, item in value.items():
            yield from _leaves(item, f"{prefix}.{key}" if prefix else str(key), depth + 1)
    elif isinstance(value, list):
        if depth >= MAX_DEPTH or len(value) > MAX_LIST:
            return
        for i, item in enumerate(value):
            if _kind(item) is not None:
                yield f"{prefix}.{i}", item
    elif value is not None and prefix:
        yield prefix, value


class _Field:
    __slots__ = ("kind", "count", "min", "max", "values")

    def __init__(self):
        self.kind = None
        self.count = 0
        self.min = None
        self.max = None
        self.values: dict | None = {}

    def add(self, value):
        kind = _kind(value)
        if kind is None:
            return
        self.count += 1
        self.kind = kind if self.kind in (None, kind) else "mixed"
        if kind == "number":
            self.min = value if self.min is None else min(self.min, value)
            self.max = value if self.max is None else max(self.max, value)
        elif kind == "string" and self.values is not None:
            self.values[value] = self.values.get(value, 0) + 1
            if len(self.values) > MAX_VALUES:
                self.values = None

    def to_json(self, name):
        out = {"name": name, "type": self.kind, "count": self.count}
        if self.kind == "number":
            out["min"], out["max"] = self.min, self.max
        elif self.kind == "string":
            out["values"] = sorted(self.values) if self.values is not None else None
        return out


class SchemaBuilder:
    """The schema of the rows of a file, built row by row (`add`): what `scan` gives, kept up to date by a
    reader that only reads what was added to the file (`bujang.instrumentation.reader.live`)"""

    def __init__(self, processor: DataProcessor):
        self.processor = processor
        self.groups: dict[str, dict] = {}
        self.rows = 0

    def add(self, event: str, row: dict) -> None:
        self.rows += 1
        group = self.groups.get(event)
        if group is None:
            role = self.processor.role(event, row)
            group = self.groups[event] = {"count": 0, "fields": {}, "truncated": False, "role": role}
        group["count"] += 1
        fields = group["fields"]
        for name, value in _leaves(row):
            field = fields.get(name)
            if field is None:
                if len(fields) >= MAX_FIELDS:
                    group["truncated"] = True
                    continue
                field = fields[name] = _Field()
            field.add(value)

    def to_json(self) -> dict:
        return {
            "processor": self.processor.name,
            "rows": self.rows,
            "events": [
                {
                    "event": event,
                    "role": group["role"] if group["role"] in ROLES else METRIC,
                    "count": group["count"],
                    "truncated": group["truncated"],
                    "fields": [f.to_json(name) for name, f in group["fields"].items() if f.kind is not None],
                }
                for event, group in self.groups.items()
            ],
        }


def scan(path: str, processor: DataProcessor | None = None) -> dict:
    """Schema of a data file (read by `processor`, else the default one that takes it, else JSONL): its
    events with their role, row count and fields"""
    processor = processor or processor_for(path) or JSONL
    builder = SchemaBuilder(processor)
    for event, row in processor.read(path):
        builder.add(event, row)
    return builder.to_json()


class SchemaCache:
    """scan() of files, kept while their mtime and size do not change"""

    def __init__(self, size=CACHE_SIZE):
        self.size = size
        self.entries: OrderedDict[str, tuple] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, path: str, processor: DataProcessor | None = None) -> dict:
        processor = processor or processor_for(path) or JSONL
        stat = os.stat(path)
        key = (stat.st_mtime_ns, stat.st_size, processor.name)
        with self.lock:
            entry = self.entries.get(path)
            if entry is not None and entry[0] == key:
                self.entries.move_to_end(path)
                return entry[1]
        schema = scan(path, processor)
        with self.lock:
            self.entries[path] = (key, schema)
            self.entries.move_to_end(path)
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)
        return schema


def list_files(
    job_dir: str, roots: list[tuple[str, str]], limit: int, processors: Iterable[DataProcessor] = ()
) -> list[tuple[str, str]]:
    """(path relative to the job folder, absolute path) of the data files of the artifact folders:
    the files one of `processors` or the JSONL one takes"""
    out = []
    for _, root in roots:
        if not os.path.isdir(root):
            continue
        real_root = os.path.realpath(root)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                if os.path.islink(path) or not is_data_file(path, processors):
                    continue
                if not os.path.realpath(path).startswith(real_root + os.sep):
                    continue
                out.append((os.path.relpath(path, job_dir).replace(os.sep, "/"), path))
                if len(out) >= limit:
                    return out
    return out


def select(files: list[tuple[str, str]], patterns: str | None) -> list[tuple[str, str]]:
    """The files matching one of the comma separated paths / glob patterns (all when none)"""
    wanted = [p.strip() for p in (patterns or "").split(",") if p.strip()]
    if not wanted:
        return files
    return [(rel, path) for rel, path in files if any(rel == p or fnmatch.fnmatchcase(rel, p) for p in wanted)]


def _get(row, name):
    value = row
    for part in name.split("."):
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return None
    return value


def _put(out, name, value):
    parts = name.split(".")
    for part in parts[:-1]:
        nxt = out.get(part)
        if not isinstance(nxt, dict):
            nxt = out[part] = {}
        out = nxt
    out[parts[-1]] = value


def project(row: dict, fields: list[str]) -> dict:
    """The `fields` (dotted names) of a row, nesting kept"""
    out: dict = {}
    for name in fields:
        value = _get(row, name)
        if value is not None:
            _put(out, name, value)
    return out


def _names(value) -> list[str] | None:
    return [v.strip() for v in (value or "").split(",") if v.strip()] or None


def _time(row) -> float:
    value = row.get("time")
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else float("-inf")


def rows(
    files: list[tuple[str, str]],
    events=None,
    fields=None,
    limit=None,
    require=None,
    roles=None,
    processors=(),
    latest: bool = False,
    read: Callable[[str, DataProcessor], Iterable[tuple[str, dict]]] | None = None,
) -> list[dict]:
    """The rows of `files`, with `_file` (path relative to the job folder) and `_name` (file name
    without suffix); only the `events`, the `roles` (comma separated) and the `fields` (dotted
    names) when given, only the rows that have every `require` field (the rows that cannot be
    plotted do not eat the limit). Each file is read by its processor (`processor_for`: `processors`
    before the JSONL one).

    At most `limit` rows: the first ones, or with `latest` the last ones (the latest `time` over the files), in the
    order of the files. `read(path, processor)`: the (event, row) pairs of a file instead of ``processor.read``
    (rows kept in memory, `bujang.instrumentation.reader.live`); they are copied, never changed."""
    events = set(_names(events) or ()) or None
    roles = set(_names(roles) or ()) or None
    fields = _names(fields)
    require = _names(require)
    limit = max(1, min(int(limit or DEFAULT_ROWS), MAX_ROWS))

    def finish(event, row, rel, name):
        if fields is not None:
            row = project(row, fields)
            if event:
                row["type"] = event
        else:
            row = dict(row)
            if event:
                row.setdefault("type", event)  # a chart of several events tells them apart by it
        row["_file"] = rel
        row["_name"] = name
        return row

    out = []
    # latest: per file, its last `limit` rows
    kept: list[tuple[str, str, deque]] = []
    for rel, path in files:
        processor = processor_for(path, processors) or JSONL
        name = processor.stem(os.path.basename(rel))
        last: deque = deque(maxlen=limit)
        try:
            source = read(path, processor) if read is not None else processor.read(path)
            for event, row in source:
                if events is not None and event not in events:
                    continue
                if roles is not None and processor.role(event, row) not in roles:
                    continue
                if require is not None and any(_get(row, name) is None for name in require):
                    continue
                if latest:
                    last.append((event, row))
                    continue
                out.append(finish(event, row, rel, name))
                if len(out) >= limit:
                    return out
        except OSError:
            log.debug("data rows: cannot read %s", path, exc_info=True)
        except Exception as exc:  # a processor of a plugin: the other files are still read
            log.warning("data processor %s failed on %s: %s", processor.name, path, exc)
        if latest and last:
            kept.append((rel, name, last))
    if not latest:
        return out
    if sum(len(last) for _, _, last in kept) > limit:
        # the `limit` latest over the files
        order = sorted(
            ((_time(row), f, i) for f, (_, _, last) in enumerate(kept) for i, (_, row) in enumerate(last)),
            key=lambda item: item[0],
        )
        chosen = {(f, i) for _, f, i in order[-limit:]}
        kept = [
            (rel, name, [item for i, item in enumerate(last) if (f, i) in chosen])
            for f, (rel, name, last) in enumerate(kept)
        ]
    return [finish(event, row, rel, name) for rel, name, last in kept for event, row in last]
