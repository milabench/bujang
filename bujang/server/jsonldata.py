"""JSONL data of a job's artifact folders (output/, legacy runs/ and results/), for plotting.

A JSONL file holds one JSON object per line (``.jsonl``, ``.ndjson`` or ``.data``), any object.
The lines are grouped by their ``type`` (the "event" of the schema and of the rows query; ``event``
is read when there is no ``type``, "" when neither). The values of ``data`` (the format of
`bujang.instrumentation`: ``{"time": 1764597960.1, "type": "train", "data": {"loss": 0.4}}``) are spread next
to the other keys of the line, a ``data`` that is not an object becomes ``value``.
The rows keep their nesting: a Vega-Lite / Altair field ``gpudata.0.power`` reads it directly.

How the lines become rows is the job of a `JsonlProcessor`: the first one of the plugins
(`Plugin.jsonl_processors()`) whose `match()` takes the file, else `GenericJsonl` (the rules above).
It also gives each event its role: plotted (`METRIC`), shown in the log view (`LOG`), or neither
(`OTHER`: a command's output lines, its config).

The schema of a file (its events and fields, with types and ranges) is cached per (path, mtime, size,
processor).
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

# the role of an event (JsonlProcessor.role)
METRIC, LOG, OTHER = "metric", "log", "other"
ROLES = (METRIC, LOG, OTHER)


def is_data_file(name: str) -> bool:
    return name.endswith(DATA_SUFFIXES) and not name.startswith(".")


def unwrap(record):
    """(type, row) of a JSON line, ``data`` spread in the row; None when the line is not an object"""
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


class JsonlProcessor:
    """How the lines of the JSONL files it takes become rows, and what each event is for.

    Subclass it and give it from `Plugin.jsonl_processors()` (an object or the class). The defaults
    are the generic rules: override what differs.
    """

    # shown on the job page next to the files it read; part of the schema cache key
    name = "generic"

    def match(self, path: str, first: dict | None) -> bool:
        """Whether this processor reads the file `path`; `first`: its first JSON object (None when
        the file has none yet)"""
        return True

    def unwrap(self, record) -> tuple[str, dict] | None:
        """(event, row) of a parsed JSON line, None to skip the line"""
        return unwrap(record)

    def role(self, event: str, row: dict) -> str:
        """METRIC (plotted), LOG (the log view) or OTHER (neither) for a row of `event`; the schema
        gives an event the role of its first row"""
        if event == "log" or (isinstance(row.get("level"), str) and "message" in row):
            return LOG
        if event in OTHER_EVENTS:
            return OTHER
        return METRIC

    def __repr__(self):
        return f"{type(self).__name__}({self.name!r})"


# events of the generic rules that are neither plotted nor logs: the output of a command, its config, timings
OTHER_EVENTS = frozenset({"line", "config", "meta", "start", "end", "stop", "error", "span", "lap"})


class GenericJsonl(JsonlProcessor):
    """The rules of the module docstring: any JSON object, `bujang.instrumentation` lines among them"""


GENERIC = GenericJsonl()


def first_record(path: str, max_lines: int = 20):
    """The first JSON object of a file (within its first `max_lines` lines), None when there is none"""
    try:
        with open(path, encoding="utf-8", errors="replace") as fp:
            for _, line in zip(range(max_lines), fp):
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    return record
    except OSError:
        pass
    return None


def processor_for(path: str, processors=()) -> JsonlProcessor:
    """The first of `processors` that takes the file, else the generic one"""
    if processors:
        first = first_record(path)
        for processor in processors:
            try:
                if processor.match(path, first):
                    return processor
            except Exception as exc:
                log.warning("jsonl processor %s: match(%s) failed: %s", processor.name, path, exc)
    return GENERIC


def read_rows(path: str, processor: JsonlProcessor = GENERIC):
    """(event, row) of the lines of a JSONL file, the lines that are not JSON (or that the processor
    skips) left out"""
    with open(path, encoding="utf-8", errors="replace") as fp:
        for line in fp:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            item = processor.unwrap(record)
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


def scan(path: str, processor: JsonlProcessor = GENERIC) -> dict:
    """Schema of a JSONL file: its events with their role, row count and fields"""
    groups: dict[str, dict] = {}
    rows = 0
    for event, row in read_rows(path, processor):
        rows += 1
        group = groups.get(event)
        if group is None:
            role = processor.role(event, row)
            group = groups[event] = {"count": 0, "fields": {}, "truncated": False, "role": role}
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
        "processor": processor.name,
        "rows": rows,
        "events": [
            {
                "event": event,
                "role": group["role"] if group["role"] in ROLES else METRIC,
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

    def get(self, path: str, processor: JsonlProcessor = GENERIC) -> dict:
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


def rows(
    files: list[tuple[str, str]], events=None, fields=None, limit=None, require=None, roles=None, processors=()
) -> list[dict]:
    """The rows of `files`, with `_file` (path relative to the job folder) and `_name` (file name
    without suffix); only the `events`, the `roles` (comma separated) and the `fields` (dotted
    names) when given, only the rows that have every `require` field (the rows that cannot be
    plotted do not eat the limit). Each file is read by its processor (`processor_for`)."""
    events = set(_names(events) or ()) or None
    roles = set(_names(roles) or ()) or None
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
        processor = processor_for(path, processors)
        try:
            for event, row in read_rows(path, processor):
                if events is not None and event not in events:
                    continue
                if roles is not None and processor.role(event, row) not in roles:
                    continue
                if require is not None and any(_get(row, name) is None for name in require):
                    continue
                if fields is not None:
                    row = project(row, fields)
                    if event:
                        row["type"] = event
                elif event:
                    row.setdefault("type", event)  # a chart of several events tells them apart by it
                row["_file"] = rel
                row["_name"] = name
                out.append(row)
                if len(out) >= limit:
                    return out
        except OSError:
            log.debug("jsonl rows: cannot read %s", path, exc_info=True)
        except Exception as exc:  # a processor of a plugin: the other files are still read
            log.warning("jsonl processor %s failed on %s: %s", processor.name, path, exc)
    return out
