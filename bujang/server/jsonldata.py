"""JSONL data of a job's artifact folders (output/, legacy runs/ and results/), for plotting.

A JSONL file holds one JSON object per line (``.jsonl``, ``.ndjson`` or ``.data``).
A record wrapped in an event envelope (``{"event": "data", "data": {...}, "pipe": ...}``)
is unwrapped to its ``data``, with ``event`` kept next to it; other records are used as they are.
The rows keep their nesting: a Vega-Lite / Altair field ``gpudata.0.power`` reads it directly.

The schema of a file (its events and fields, with types and ranges) is cached per (path, mtime, size).
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import threading
from collections import OrderedDict

log = logging.getLogger(__name__)

DATA_SUFFIXES = (".jsonl", ".ndjson", ".data")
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

NO_EVENT = ""


def is_data_file(name: str) -> bool:
    return name.endswith(DATA_SUFFIXES) and not name.startswith(".")


def unwrap(record):
    """(event, row) of a JSON line: the event envelope removed, None when the line is not an object"""
    if not isinstance(record, dict):
        return None
    event = record.get("event")
    if isinstance(event, str) and "data" in record and set(record) <= {"event", "data", "pipe"}:
        data = record["data"]
        if isinstance(data, dict):
            return event, {"event": event, **data}
        return event, {"event": event, "value": data}
    return NO_EVENT, record


def read_rows(path: str):
    """(event, row) of the lines of a JSONL file, the lines that are not JSON objects skipped"""
    with open(path, encoding="utf-8", errors="replace") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                item = unwrap(json.loads(line))
            except ValueError:
                continue
            if item is not None:
                yield item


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


def scan(path: str) -> dict:
    """Schema of a JSONL file: its events with their row count and fields"""
    groups: dict[str, dict] = {}
    rows = 0
    for event, row in read_rows(path):
        rows += 1
        group = groups.setdefault(event, {"count": 0, "fields": {}, "truncated": False})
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
    return {
        "rows": rows,
        "events": [
            {
                "event": event,
                "count": group["count"],
                "truncated": group["truncated"],
                "fields": [f.to_json(name) for name, f in group["fields"].items() if f.kind is not None],
            }
            for event, group in groups.items()
        ],
    }


class SchemaCache:
    """scan() of files, kept while their mtime and size do not change"""

    def __init__(self, size=CACHE_SIZE):
        self.size = size
        self.entries: OrderedDict[str, tuple] = OrderedDict()
        self.lock = threading.Lock()

    def get(self, path: str) -> dict:
        stat = os.stat(path)
        key = (stat.st_mtime_ns, stat.st_size)
        with self.lock:
            entry = self.entries.get(path)
            if entry is not None and entry[0] == key:
                self.entries.move_to_end(path)
                return entry[1]
        schema = scan(path)
        with self.lock:
            self.entries[path] = (key, schema)
            self.entries.move_to_end(path)
            while len(self.entries) > self.size:
                self.entries.popitem(last=False)
        return schema


def list_files(job_dir: str, roots: list[tuple[str, str]], limit: int) -> list[tuple[str, str]]:
    """(path relative to the job folder, absolute path) of the JSONL files of the artifact folders"""
    out = []
    for _, root in roots:
        if not os.path.isdir(root):
            continue
        real_root = os.path.realpath(root)
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                if not is_data_file(name) or os.path.islink(path):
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


def rows(files: list[tuple[str, str]], events=None, fields=None, limit=None, require=None) -> list[dict]:
    """The rows of `files`, with `_file` (path relative to the job folder) and `_name` (file name
    without suffix); only the `events` and the `fields` (dotted names) when given, only the rows
    that have every `require` field (the rows that cannot be plotted do not eat the limit)"""
    events = set(_names(events) or ()) or None
    fields = _names(fields)
    require = _names(require)
    limit = max(1, min(int(limit or DEFAULT_ROWS), MAX_ROWS))
    out = []
    for rel, path in files:
        name = os.path.basename(rel)
        for suffix in DATA_SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        try:
            for event, row in read_rows(path):
                if events is not None and event not in events:
                    continue
                if require is not None and any(_get(row, name) is None for name in require):
                    continue
                if fields is not None:
                    row = project(row, fields)
                    if event:
                        row["event"] = event
                row["_file"] = rel
                row["_name"] = name
                out.append(row)
                if len(out) >= limit:
                    return out
        except OSError:
            log.debug("jsonl rows: cannot read %s", path, exc_info=True)
    return out
