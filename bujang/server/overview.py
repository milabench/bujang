"""The layout of a job's Overview tab: its panels (the log view, charts, media) and where it comes from.

A layout is JSON::

    {"panels": [
        {"kind": "columns", "columns": [
            [{"kind": "chart", "title": "Loss", "event": "train", "x": "step", "y": "loss"}],
            [{"kind": "chart", "event": "train,test", "spec": {...Vega-Lite...}}],
        ]},
        {"kind": "logs", "title": "Logs", "levels": ["info", "warning", "error"]},
    ]}

* ``logs``: the rows of role ``log`` of the data files (`bujang.instrumentation.reader`); ``levels``: only
  these levels (all when absent).
* ``chart``: the rows of ``event`` (comma separated events, their rows have it as ``type``; of the
  ``files``: comma separated paths or globs relative to the job folder, all when absent), drawn by a
  Vega-Lite ``spec`` (its data is the named dataset ``rows``), or by the fields of the page's chart
  builder (``mark``, ``x``, ``y``, ``aggregate`` of y, ``color``, ``column``, ``row``, ``log_x``,
  ``log_y``, ``zero``); neither: the page picks the fields as its builder does. ``skip``: the number of first x
  values left out (of each event of each file).
* ``artifacts``: the images, sounds and videos of the artifact folders (``output/``, ``results/``, ...);
  ``files``: comma separated paths or globs, all when absent.
* ``files``: the tree of the artifact folders, its files to download.
* ``stats``: a table of statistics of the number fields in ``metrics``: ``[{"event", "field", "title"?,
  "by"?}]``. ``by``: comma separated fields, a row per value of them, the largest total first. ``show``: the
  statistics, some of STATS (the default ones when absent). ``busy`` is the total over the time from the
  first ``start`` to the last ``end`` of the rows (of a ``by`` group): how much of it they take.
* ``columns``: side by side columns, each a list of the panels above, of the same width or of the relative
  ``widths`` (``[2, 1]``: two thirds, one third).

The layout of a job is the first of (`resolve`):

1. the one saved for its experiment (``meta/experiment.txt``)
2. the one saved for its script: the name of the template it was submitted from
   (``meta/template.txt``, without folder nor suffix: ``mila/mnist.sh`` is ``mnist``), else its job
   name (its id without the ``_<8 characters>`` suffix)
3. the first layout file for it in the user's config folders: ``layouts/*.yaml``, for the script it is named
   after or the ``jobs`` patterns in it
4. the first plugin whose ``overview_layout(job, data)`` returns one (None: not this job), then the layout
   file for it in the config folder of a plugin
5. the ``overview_layout`` setting
6. the built-in one (``bujang/defaults/layouts/default.yaml``): the progress bar when the job has one, the train and
   validation losses over the steps next to the samples per second over the epochs, the GPUs and
   the Gantt chart for an instrumented job, the log view
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re

import yaml

from ..instrumentation.reader import METRIC
from ..organizer import JobInfo
from ..plugin import call_hook

log = logging.getLogger("bujang")

SCOPES = ("experiment", "script")
# the Overview of a collection of jobs (an experiment, a group, a project: the jobs compared), saved by
# its organizer and value; a project's in its repository (<project folder>/layouts/overview.yaml)
COLLECTIONS = ("experiments", "groups", "projects", "dashboards")
BLOCK_KINDS = (
    "logs",
    "chart",
    "artifacts",
    "files",
    "stats",
    "compare",
    "preview-row",
    "preview",
    "preview-compare",
    "section",
    "health",
    "text",
)
PANEL_KINDS = (*BLOCK_KINDS, "columns")
# A collection (an experiment, a group, a project, a dashboard) serves only `data`, `data/rows`,
# `overview/layout` and `notes`: there is no collection-level artifact, file, log or health
# endpoint. These kinds are fine on a single job's page and answer 404 on a collection's, which
# looks to the reader like a broken panel rather than an unsupported one, so they are refused at
# save time instead.
JOB_ONLY_KINDS = ("logs", "artifacts", "files", "preview", "preview-row", "preview-compare", "health")
# kinds the plugins add (`Plugin.overview_blocks()`): their fields besides kind and title, None for any
_PLUGIN_KINDS: dict[str, frozenset | None] = {}
MAX_PANELS = 50
MAX_COLUMNS = 6
# what a stats panel can show of a field
STATS = ("total", "busy", "count", "mean", "std", "min", "median", "p95", "p99", "max")
# what a `compare` panel shows of a field, per job
COMPARE_STATS = ("last", "first", "min", "max", "mean", "count")
# conditional formatting of a `compare` metric column: a color scale (its better end) and threshold rules
COMPARE_SCALES = ("higher", "lower")
COMPARE_OPS = ("<", "<=", ">", ">=", "==", "!=")
COMPARE_COLORS = ("good", "bad", "warn", "info")
MAX_RULES = 10
# rows of a stats panel
MAX_METRICS = 50
# the Markdown of one `text` panel. A layout is a page, not a document: a block longer than this
# belongs in the collection's note (bujang.server.notes), which has its own 256 KB.
MAX_TEXT = 8 * 1024
MAX_BYTES = 256 * 1024
# charts of the built-in layout of a job without loss nor throughput
DEFAULT_CHARTS = 8
# meta/<TEMPLATE_FILE>: the template a job was submitted from (its script key)
TEMPLATE_FILE = "template.txt"

_COMMON = {"kind", "title"}
_FIELDS = {
    "columns": {"kind", "columns", "widths"},
    "logs": _COMMON | {"levels", "files"},
    "artifacts": _COMMON | {"files"},
    "files": _COMMON,
    "preview-row": _COMMON | {"step", "scale", "views", "glob", "folder"},
    "preview": _COMMON | {"view", "step", "viewIndex", "scale", "glob", "folder"},
    "preview-compare": _COMMON | {"view", "stepA", "stepB", "scale", "glob", "folder"},
    "section": _COMMON | {"subtitle", "collapsed"},
    # a Markdown paragraph between the panels: what a reader needs in order to read the charts around
    # it -- what the run was for, which arm is the control, what the numbers mean. See MAX_TEXT.
    "text": _COMMON | {"text", "collapsed"},
    "health": _COMMON,
    "stats": _COMMON | {"metrics", "show"},
    # a row per job (`_job`, else per file): its arguments (`args`: their names, all when absent), its status
    # and a statistic of the number fields in `metrics`: [{"event", "field", "stat"?, "title"?, "scale"?, "rules"?}]
    # (scale: the better end of a color scale, higher or lower; rules: [{"op", "value", "color"}], the first match)
    "compare": _COMMON | {"metrics", "args"},
    "chart": _COMMON
    | {
        "event",
        "files",
        "spec",
        "mark",
        "x",
        "y",
        "aggregate",
        "color",
        "column",
        "row",
        "skip",
        "log_x",
        "log_y",
        "zero",
    },
}
_STRINGS = {
    "title",
    "event",
    "files",
    "mark",
    "x",
    "y",
    "aggregate",
    "color",
    "column",
    "row",
    "glob",
    "view",
    "folder",
    "subtitle",
}
_BOOLS = {"log_x", "log_y", "zero", "collapsed"}
_JOB_SUFFIX = re.compile(r"_[0-9a-f]{8}$")


def register_block_kinds(kinds: dict[str, frozenset | None]) -> None:
    """Accept these block kinds in the layouts too (`bujang.plugin.overview_blocks`); built-in kinds stay"""
    for kind, fields in kinds.items():
        if kind in PANEL_KINDS or kind == "events":
            log.warning("overview: block kind %s is built in, the plugin one is ignored", kind)
            continue
        _PLUGIN_KINDS[kind] = fields


def block_kinds() -> tuple[str, ...]:
    """The kinds a block can have: built in, then those of the plugins"""
    return (*BLOCK_KINDS, *_PLUGIN_KINDS)


def validate(layout, collection: bool = False) -> dict:
    """The layout checked (ValueError when it is not one); JSON text is parsed

    `collection`: the layout is a collection's (an experiment, a group, a project, a dashboard),
    which serves fewer endpoints than a job -- see JOB_ONLY_KINDS.
    """
    if isinstance(layout, str):
        try:
            layout = json.loads(layout)
        except ValueError as exc:
            raise ValueError(f"layout: not JSON: {exc}") from None
    if not isinstance(layout, dict) or not isinstance(layout.get("panels"), list):
        raise ValueError('layout: expected {"panels": [...]}')
    if set(layout) - {"panels"}:
        raise ValueError(f"layout: unknown keys {sorted(set(layout) - {'panels'})}")
    kinds = (*block_kinds(), "columns")
    if collection:
        kinds = tuple(k for k in kinds if k not in JOB_ONLY_KINDS)
    if _validate_panels(layout["panels"], "layout: panel", kinds) > MAX_PANELS:
        raise ValueError(f"layout: at most {MAX_PANELS} panels")
    if len(json.dumps(layout)) > MAX_BYTES:
        raise ValueError(f"layout: at most {MAX_BYTES // 1024} KiB")
    return layout


def _valid_widths(widths, count: int) -> bool:
    return (
        isinstance(widths, list)
        and len(widths) == count
        and all(isinstance(w, (int, float)) and not isinstance(w, bool) and 0 < w <= 100 for w in widths)
    )


def _valid_rules(rules) -> bool:
    """The conditional formatting rules of a compare metric: [{"op", "value", "color"}]"""
    return (
        isinstance(rules, list)
        and len(rules) <= MAX_RULES
        and all(
            isinstance(r, dict)
            and set(r) == {"op", "value", "color"}
            and r["op"] in COMPARE_OPS
            and isinstance(r["value"], (int, float))
            and not isinstance(r["value"], bool)
            and r["color"] in COMPARE_COLORS
            for r in rules
        )
    )


def _validate_panels(panels: list, prefix: str, kinds: tuple[str, ...]) -> int:
    """Check the panels of a layout or of a column (ValueError); how many there are, those in columns included"""
    count = len(panels)
    for i, panel in enumerate(panels):
        where = f"{prefix} {i}"
        if not isinstance(panel, dict) or panel.get("kind") not in kinds:
            raise ValueError(f"{where}: expected an object with kind {' or '.join(kinds)}")
        if panel["kind"] in _PLUGIN_KINDS:
            fields = _PLUGIN_KINDS[panel["kind"]]
            unknown = set() if fields is None else set(panel) - _COMMON - fields
            if unknown:
                raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
            if "title" in panel and not isinstance(panel["title"], str):
                raise ValueError(f"{where}: title must be a string")
            continue
        unknown = set(panel) - _FIELDS[panel["kind"]]
        if unknown:
            raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
        for key, value in panel.items():
            if key in _STRINGS and not isinstance(value, str):
                raise ValueError(f"{where}: {key} must be a string")
            if key in _BOOLS and not isinstance(value, bool):
                raise ValueError(f"{where}: {key} must be true or false")
        skip = panel.get("skip", 0)
        if not isinstance(skip, int) or isinstance(skip, bool) or skip < 0:
            raise ValueError(f"{where}: skip must be a number of x values, 0 or more")
        if "spec" in panel and not isinstance(panel["spec"], dict):
            raise ValueError(f"{where}: spec must be a Vega-Lite object")
        if panel["kind"] == "text":
            text = panel.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"{where}: text must be the Markdown to show")
            if len(text) > MAX_TEXT:
                raise ValueError(f"{where}: text must be at most {MAX_TEXT // 1024} KiB of Markdown")
        if "levels" in panel and not (
            isinstance(panel["levels"], list) and all(isinstance(v, str) for v in panel["levels"])
        ):
            raise ValueError(f"{where}: levels must be a list of strings")
        if panel["kind"] == "stats":
            metrics = panel.get("metrics", [])
            if not (
                isinstance(metrics, list)
                and len(metrics) <= MAX_METRICS
                and all(
                    isinstance(m, dict)
                    and {"event", "field"} <= set(m) <= {"event", "field", "title", "by"}
                    and all(isinstance(v, str) for v in m.values())
                    for m in metrics
                )
            ):
                keys = "{event, field, title, by}"
                raise ValueError(f"{where}: metrics must be a list of at most {MAX_METRICS} {keys}")
            show = panel.get("show", [])
            if not (isinstance(show, list) and all(name in STATS for name in show)):
                raise ValueError(f"{where}: show must be a list of {', '.join(STATS)}")
        if panel["kind"] == "compare":
            metrics = panel.get("metrics", [])
            if not (
                isinstance(metrics, list)
                and len(metrics) <= MAX_METRICS
                and all(
                    isinstance(m, dict)
                    and {"event", "field"} <= set(m) <= {"event", "field", "stat", "title", "scale", "rules"}
                    and all(isinstance(m[k], str) for k in ("event", "field", "stat", "title") if k in m)
                    and m.get("stat", "last") in COMPARE_STATS
                    and m.get("scale", "higher") in COMPARE_SCALES
                    and _valid_rules(m.get("rules", []))
                    for m in metrics
                )
            ):
                raise ValueError(
                    f"{where}: metrics must be a list of at most {MAX_METRICS} {{event, field, stat, title, scale,"
                    f" rules}} (stat: one of {', '.join(COMPARE_STATS)}; scale: {' or '.join(COMPARE_SCALES)};"
                    f" rules: at most {MAX_RULES} {{op, value, color}}, op one of {' '.join(COMPARE_OPS)},"
                    f" color one of {', '.join(COMPARE_COLORS)})"
                )
            args = panel.get("args", [])
            if not (isinstance(args, list) and all(isinstance(a, str) for a in args)):
                raise ValueError(f"{where}: args must be a list of argument names")
        if panel["kind"] == "columns":
            columns = panel.get("columns")
            if not (
                isinstance(columns, list)
                and 1 <= len(columns) <= MAX_COLUMNS
                and all(isinstance(column, list) for column in columns)
            ):
                raise ValueError(f"{where}: columns must be a list of 1 to {MAX_COLUMNS} lists of panels")
            if "widths" in panel and not _valid_widths(panel["widths"], len(columns)):
                raise ValueError(f"{where}: widths must be a positive number (at most 100) per column")
            for c, column in enumerate(columns):
                # the columns of a collection's layout are as restricted as its top level
                count += _validate_panels(
                    column, f"{where}: column {c}: panel", tuple(k for k in kinds if k != "columns")
                )
    return count


def validate_key(scope, key) -> tuple[str, str]:
    if scope not in SCOPES + COLLECTIONS:
        raise ValueError(f"scope: one of {', '.join(SCOPES + COLLECTIONS)}")
    if not isinstance(key, str) or not key.strip() or len(key) > 200 or re.search(r"[\x00-\x1f]", key):
        raise ValueError("key: one line of text, at most 200 characters")
    return scope, key.strip()


# what the built-in layout looks for in the number fields of the events
_STEPS = ("step", "global_step", "iteration", "iter")
_VALIDATION = re.compile(r"(val|valid|validation|eval|evaluation|test)([_./ -].*)?", re.I)
_VALIDATION_LOSS = re.compile(r"(val|valid|validation|eval|evaluation|test)[_./ -]?loss", re.I)
_TRAIN_LOSS = re.compile(r"train(ing)?[_./ -]?loss", re.I)
_THROUGHPUT = (
    re.compile(
        r"(samples?|items?|images?|examples?|tokens?|batch(es)?|steps?|it)[_ ]?(per[_ ]?|/ ?|p)s(ec(onds?)?)?", re.I
    ),
    re.compile(r"throughput", re.I),
)


def _datum(name: str) -> str:
    """datum["a"]["b"] of a dotted field, for a Vega expression"""
    return "datum" + "".join(f"[{json.dumps(part)}]" for part in name.split("."))


def _find(events: dict, matches) -> tuple[str, str] | None:
    """The first (event, number field) `matches` takes, None"""
    return next(((e, f) for e, found in events.items() for f in found["fields"] if matches(e, f)), None)


def _filter(event: str, field: str) -> str:
    keep = f"isValid({_datum(field)})"
    return f"datum.type === {json.dumps(event)} && {keep}" if event else keep


def _loss(events: dict) -> dict:
    """The loss.* and val.* variables: the train loss over the steps, the validation loss"""

    def is_val(event, field):
        if _VALIDATION_LOSS.fullmatch(field):
            return True
        return field.lower() == "loss" and bool(_VALIDATION.fullmatch(event))

    def is_train(event, field):
        return bool(_TRAIN_LOSS.fullmatch(field)) or (field.lower() == "loss" and not is_val(event, field))

    train = _find(events, is_train)
    if train is None:
        return {}
    event, field = train
    fields = events[event]["fields"]
    x = next((name for name in (*_STEPS, "epoch") if name in fields), None)
    if x is None:
        return {}
    found = {"loss.event": event, "loss.field": field, "loss.x": x, "loss.filter": _filter(event, field)}

    val = _find(events, is_val)
    # the rows without event cannot be picked next to those of an event
    if val is None or (val[0] != event and "" in (val[0], event)):
        return found
    val_fields = events[val[0]]["fields"]
    val_x = x
    if x not in val_fields:
        if not ("epoch" in fields and "epoch" in val_fields):
            return found
        # the validation rows have no step: the last one of their epoch
        val_x = "_step"
        same_files = events[val[0]]["files"] <= events[event]["files"]
        found["val.groupby"] = ["_file", "epoch"] if same_files else ["epoch"]
    return {
        **found,
        "val.event": val[0],
        "val.field": val[1],
        "val.x": val_x,
        "val.filter": _filter(*val),
    }


def _throughput(events: dict) -> dict:
    """The throughput.* variables: samples per second over the epochs (else the steps)"""
    for pattern in _THROUGHPUT:
        found = _find(events, lambda _, field, pattern=pattern: bool(pattern.fullmatch(field)))
        if found is None:
            continue
        event, field = found
        x = next((name for name in ("epoch", *_STEPS) if name in events[event]["fields"]), None)
        if x is not None:
            return {
                "throughput.event": event,
                "throughput.field": field,
                "throughput.x": x,
                "throughput.title": field.replace("_", " "),
            }
    return {}


class _JobData:
    """What the layout files need to know of the data of a job"""

    def __init__(self, data: dict):
        # fields of every event; the number fields, rows and files of the plotted ones
        self.fields: dict[str, set] = {}
        events: dict[str, dict] = {}
        for i, f in enumerate(data.get("files") or []):
            for e in f.get("events") or []:
                fields = e.get("fields") or []
                self.fields.setdefault(e["event"], set()).update(x["name"] for x in fields)
                if e.get("role", METRIC) != METRIC:
                    continue
                found = events.setdefault(e["event"], {"count": 0, "fields": set(), "files": set()})
                found["count"] += e.get("count", 0)
                found["files"].add(i)
                found["fields"].update(x["name"] for x in fields if x.get("type") == "number")
        self.by_count = sorted(events, key=lambda name: -events[name]["count"])
        # "train" first, the others by number of rows: the order the fields are looked for
        ordered = {
            name: {**events[name], "fields": sorted(events[name]["fields"])}
            for name in sorted(self.by_count, key=lambda name: not name.lower().startswith("train"))
        }
        self.values = {**_loss(ordered), **_throughput(ordered)}

    def has(self, needs: dict | list) -> bool:
        """Whether the job has the fields of each event, or the variables"""
        if isinstance(needs, list):
            return all(name in self.values for name in needs)
        return all(event in self.fields and set(fields) <= self.fields[event] for event, fields in needs.items())


#
# Layout files
#
DEFAULT_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "defaults", "layouts", "default.yaml")
# <config folder>/<LAYOUTS>/<script>.yaml
LAYOUTS = "layouts"
_VARIABLE = re.compile(r"\$\{([^}]*)\}")
VARIABLES = frozenset(
    {f"{name}.{key}" for name in ("loss", "val") for key in ("event", "field", "x", "filter")}
    | {"val.groupby"}
    | {f"throughput.{key}" for key in ("event", "field", "x", "title")}
)


class _Missing(Exception):
    """A variable the data of the job does not have"""


def _fill(value, values: dict):
    """`value` with its ${variables} replaced; the list items that need a missing one are left out"""
    if isinstance(value, str):

        def get(match):
            name = match.group(1)
            if name not in VARIABLES:
                raise ValueError(f"layout: unknown variable ${{{name}}}")
            if name not in values:
                raise _Missing(name)
            return values[name]

        whole = _VARIABLE.fullmatch(value)
        return get(whole) if whole else _VARIABLE.sub(lambda m: str(get(m)), value)
    if isinstance(value, dict):
        return {key: _fill(item, values) for key, item in value.items()}
    if isinstance(value, list):
        out = []
        for item in value:
            try:
                out.append(_fill(item, values))
            except _Missing:
                continue
        return out
    return value


def _read_file(path: str) -> dict:
    """The content of a layout file: {"panels", "name", "jobs"} (ValueError when it is not one)"""
    with open(path, encoding="utf-8") as fp:
        try:
            content = yaml.safe_load(fp)
        except yaml.YAMLError as exc:
            raise ValueError(f"layout: not YAML: {exc}") from None
    if not isinstance(content, dict) or not isinstance(content.get("panels"), list):
        raise ValueError("layout: expected `panels: [...]`")
    if unknown := set(content) - {"panels", "name", "jobs"}:
        raise ValueError(f"layout: unknown keys {sorted(map(str, unknown))}")
    jobs = content.get("jobs", os.path.splitext(os.path.basename(path))[0])
    jobs = [jobs] if isinstance(jobs, str) else jobs
    if not isinstance(jobs, list) or not all(isinstance(pattern, str) for pattern in jobs):
        raise ValueError("layout: jobs: expected a pattern or a list of patterns")
    name = content.get("name")
    if name is not None and not isinstance(name, str):
        raise ValueError("layout: name must be a string")
    return {"panels": content["panels"], "name": name, "jobs": jobs}


def _named(panels: list) -> dict[str, dict]:
    """The panels that have an `id`, those of columns included"""
    found = {}
    for panel in panels:
        if not isinstance(panel, dict):
            continue
        if "id" in panel:
            found[panel["id"]] = panel
        if panel.get("kind") == "columns":
            for column in panel.get("columns") or []:
                found.update(_named(column if isinstance(column, list) else []))
    return found


def _expand(
    panels: list,
    job: _JobData,
    named: dict,
    *,
    data: dict | None = None,
    job_info: JobInfo | None = None,
    preview_fallback=None,
) -> list[dict]:
    """The panels of a layout file for a job: those without data left out, the specs filled"""
    out = []
    for panel in panels:
        if isinstance(panel, dict) and "use" in panel:
            if panel["use"] not in named:
                raise ValueError(f"layout: use: one of {', '.join(named)}")
            # the other keys (a title) win over those of the built-in panel
            panel = {**named[panel["use"]], **{k: v for k, v in panel.items() if k != "use"}}
        if not isinstance(panel, dict):
            raise ValueError("layout: a panel must be an object")
        needs = panel.get("needs") or {}
        if isinstance(needs, dict):
            valid = all(isinstance(fields, list) for fields in needs.values())
        else:
            valid = isinstance(needs, list) and VARIABLES.issuperset(map(str, needs))
        if not valid:
            raise ValueError("layout: needs: expected {event: [fields]}, or a list of variables")
        if not job.has(needs):
            continue
        panel = {k: v for k, v in panel.items() if k not in ("id", "needs")}
        kind = panel.get("kind")
        if kind == "events":
            out.append(panel)
        elif kind == "auto-previews":
            found = build_preview_panels(job_info) if job_info is not None else []
            if not found and preview_fallback is not None and job_info is not None:
                found = preview_fallback(job_info) or []
            out.extend(found)
        elif kind == "auto-loss-breakdown":
            if data is not None:
                out.extend(build_loss_breakdown_panels(data))
        elif kind == "auto-lr-loss":
            if data is not None:
                lr_p = build_lr_loss_panel(data)
                if lr_p is not None:
                    out.append(lr_p)
        elif kind == "health" and panel.get("only_with_metrics"):
            evs = _collect_event_fields(data or {})
            if evs.get("train") or evs.get("val") or evs.get("timing"):
                out.append({k: v for k, v in panel.items() if k != "only_with_metrics"})
        elif kind == "columns":
            if not isinstance(panel.get("columns"), list) or not all(isinstance(c, list) for c in panel["columns"]):
                raise ValueError("layout: columns must be a list of lists of panels")
            columns = [
                (
                    column,
                    _expand(column, job, named, data=data, job_info=job_info, preview_fallback=preview_fallback),
                )
                for column in panel["columns"]
            ]
            kept = [i for i, (column, expanded) in enumerate(columns) if expanded or not column]
            left = [columns[i][1] for i in kept]
            if len(left) == 1 and len(left) < len(columns):
                out.extend(left[0])  # the only one that has data: the whole width
            elif left:
                panel = {**panel, "columns": left}
                if "widths" in panel:
                    if not _valid_widths(panel["widths"], len(columns)):
                        raise ValueError("layout: widths must be a positive number (at most 100) per column")
                    panel["widths"] = [panel["widths"][i] for i in kept]
                out.append(panel)
        else:
            try:
                panel = _fill(panel, job.values)
            except _Missing:
                continue
            if isinstance(panel.get("event"), list):
                panel["event"] = ",".join(dict.fromkeys(str(event) for event in panel["event"]))
            out.append(panel)
    return out


def _prune_empty_sections(panels: list[dict]) -> list[dict]:
    """Drop any `section` header that has no non-section panels following it before the next section or end."""
    out: list[dict] = []
    for i, panel in enumerate(panels):
        if panel.get("kind") == "section":
            has_content = False
            for nxt in panels[i + 1 :]:
                if nxt.get("kind") == "section":
                    break
                has_content = True
                break
            if not has_content:
                continue
        out.append(panel)
    return out


def _events(panels: list[dict], job: _JobData) -> list[dict]:
    """`panels` with the `events` one replaced by a chart per plotted event the others do not draw, for a
    job with neither loss nor throughput"""
    blocks = [b for p in panels for b in (sum(p["columns"], []) if p["kind"] == "columns" else [p])]
    drawn = {e for b in blocks for e in (b.get("event") or "").split(",") if e}
    charts = [] if "loss.event" in job.values or "throughput.event" in job.values else job.by_count
    charts = [{"kind": "chart", "title": event or "records", "event": event} for event in charts if event not in drawn][
        :DEFAULT_CHARTS
    ]
    out = []
    for panel in panels:
        out.extend(charts if panel["kind"] == "events" else [panel])
    return out


def _layout(content: dict, data: dict, job_info: JobInfo | None = None, preview_fallback=None) -> dict:
    """The layout the content of a layout file gives a job (ValueError when it is not valid)"""
    job = _JobData(data)
    named = _named(_read_file(DEFAULT_FILE)["panels"])
    expanded = _expand(content["panels"], job, named, data=data, job_info=job_info, preview_fallback=preview_fallback)
    panels = _prune_empty_sections(_events(expanded, job))
    return validate({"panels": panels})


def layout_file(path: str, data: dict, job: JobInfo | None = None, preview_fallback=None) -> dict:
    """The layout a layout file (``layouts/*.yaml``, `use:` of the built-in panels included) gives a job
    whatever its ``jobs`` patterns: for a plugin's `overview_layout` (ValueError when it is not valid)"""
    return _layout(_read_file(path), data, job_info=job, preview_fallback=preview_fallback)


def default_layout(data: dict, job: JobInfo | None = None) -> dict:
    """The built-in layout (DEFAULT_FILE) for the data files of a job (`data`: GET /jobs/<id>/data)"""
    return _layout(_read_file(DEFAULT_FILE), data, job_info=job)


def default_blocks(data: dict) -> list[dict]:
    """The charts of the built-in layout, to add to another one: also those the job has no data for, unless
    their spec depends on it"""
    job = _JobData(data)
    blocks = []
    for panel in _named(_read_file(DEFAULT_FILE)["panels"]).values():
        if panel["kind"] == "chart":
            if isinstance(panel.get("needs"), dict):
                panel = {k: v for k, v in panel.items() if k != "needs"}
            blocks += _expand([panel], job, {})
    return blocks


def _layout_files(folder: str) -> list[str]:
    """The layout files of a config folder"""
    folder = os.path.join(folder, LAYOUTS)
    if not os.path.isdir(folder):
        return []
    names = sorted(name for name in os.listdir(folder) if name.endswith((".yaml", ".yml")) and name[0] != ".")
    return [os.path.join(folder, name) for name in names]


def script_key(job: JobInfo) -> str:
    """The name of the template the job was submitted from, else its job name"""
    template = job.meta(TEMPLATE_FILE)
    if template:
        name = template.replace("\\", "/").rsplit("/", 1)[-1]
        stem, ext = os.path.splitext(name)
        return stem if ext in (".sh", ".sbatch", ".bash") and stem else name
    return _JOB_SUFFIX.sub("", job.id)


def job_keys(job: JobInfo) -> dict:
    """The keys of a job's saved layouts: {"experiment": ... or None, "script": ...}"""
    return {"experiment": job.meta("experiment.txt") or None, "script": script_key(job)}


_AGGREGATE_LOSS_NAMES = frozenset({"loss", "loss_smooth", "loss_median", "loss_std", "loss_total", "loss_raw"})


def _collect_event_fields(data: dict) -> dict[str, set[str]]:
    events: dict[str, set[str]] = {}
    for f in (data or {}).get("files") or []:
        for e in f.get("events") or []:
            if not isinstance(e, dict):
                continue
            ev_name = e.get("event")
            if ev_name is None:
                continue
            fields = e.get("fields") or []
            events.setdefault(ev_name, set()).update(x["name"] for x in fields if isinstance(x, dict) and "name" in x)
    return events


def _loss_color_scale(comp_names: list[str]) -> dict:
    if comp_names:
        return {"domain": comp_names, "scheme": "tableau20"}
    return {"scheme": "tableau20"}


def build_loss_breakdown_panels(data: dict) -> list[dict]:
    """Generic Final Loss Breakdown (pie) + Loss Components Evolution (stacked) panels when `loss_*` fields exist."""
    events = _collect_event_fields(data)
    train_fields = events.get("train", set())
    val_fields = events.get("val", set())
    comp_fields = sorted(
        f for f in (train_fields | val_fields) if f.startswith("loss_") and f not in _AGGREGATE_LOSS_NAMES
    )
    train_comp_fields = sorted(f for f in train_fields if f.startswith("loss_") and f not in _AGGREGATE_LOSS_NAMES)
    comp_names = [f[5:] for f in comp_fields]

    has_breakdown_ev = "loss_breakdown" in events and {"component", "value"} <= events["loss_breakdown"]
    pie_panel: dict | None = None
    if has_breakdown_ev:
        pie_panel = {
            "kind": "chart",
            "title": "Final Loss Breakdown (pie)",
            "event": "loss_breakdown",
            "spec": {
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "data": {"name": "rows"},
                "params": [
                    {
                        "name": "phase",
                        "value": "train",
                        "bind": {"input": "select", "name": "phase ", "options": {"field": "phase"}},
                    }
                ],
                "transform": [
                    {"filter": "datum.phase === phase && datum.abs_value > 0"},
                    {"calculate": "datum.pct >= 6 ? format(datum.pct, '.0f') + '%' : ''", "as": "pct_label"},
                ],
                "layer": [
                    {
                        "mark": {
                            "type": "arc",
                            "innerRadius": 48,
                            "outerRadius": 108,
                            "padAngle": 0.02,
                            "cornerRadius": 3,
                            "tooltip": True,
                        },
                        "encoding": {
                            "theta": {"field": "abs_value", "type": "quantitative", "stack": True},
                            "order": {"field": "abs_value", "type": "quantitative", "sort": "descending"},
                            "color": {
                                "field": "component",
                                "type": "nominal",
                                "title": "component",
                                "scale": _loss_color_scale(comp_names),
                                "legend": {"orient": "bottom", "columns": 2, "labelLimit": 170},
                            },
                            "tooltip": [
                                {"field": "head", "title": "head"},
                                {"field": "component", "title": "component"},
                                {"field": "value", "title": "value", "format": ".4f"},
                                {"field": "pct", "title": "% share (|v|)", "format": ".1f"},
                                {"field": "phase", "title": "phase"},
                                {"field": "step", "title": "step"},
                            ],
                        },
                    },
                    {
                        "mark": {
                            "type": "text",
                            "radius": 80,
                            "fontSize": 11,
                            "fontWeight": "bold",
                            "color": "#ffffff",
                        },
                        "encoding": {
                            "theta": {"field": "abs_value", "type": "quantitative", "stack": True},
                            "order": {"field": "abs_value", "type": "quantitative", "sort": "descending"},
                            "text": {"field": "pct_label"},
                        },
                    },
                ],
                "width": "container",
                "height": 260,
                "autosize": {"type": "fit-x", "contains": "padding"},
            },
        }
    elif train_comp_fields and "step" in train_fields:
        # Pure-Vega fallback for any JSONL/SQLite job that logs `loss_*` columns on `train` without `loss_breakdown`
        pie_panel = {
            "kind": "chart",
            "title": "Final Loss Breakdown (pie)",
            "event": "train",
            "spec": {
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "data": {"name": "rows"},
                "transform": [
                    {"filter": "datum.type === 'train' && isValid(datum.step)"},
                    {"joinaggregate": [{"op": "max", "field": "step", "as": "_max_step"}]},
                    {"filter": "datum.step === datum._max_step"},
                    {"fold": train_comp_fields, "as": ["raw_component", "value"]},
                    {"filter": "isValid(datum.value)"},
                    {"calculate": "replace(datum.raw_component, /^loss_/, '')", "as": "component"},
                    {"calculate": "abs(datum.value)", "as": "abs_value"},
                    {"filter": "datum.abs_value > 0"},
                    {"joinaggregate": [{"op": "sum", "field": "abs_value", "as": "_tot"}]},
                    {"calculate": "datum._tot > 0 ? 100 * datum.abs_value / datum._tot : 0", "as": "pct"},
                    {"calculate": "datum.pct >= 6 ? format(datum.pct, '.0f') + '%' : ''", "as": "pct_label"},
                ],
                "layer": [
                    {
                        "mark": {
                            "type": "arc",
                            "innerRadius": 48,
                            "outerRadius": 108,
                            "padAngle": 0.02,
                            "cornerRadius": 3,
                            "tooltip": True,
                        },
                        "encoding": {
                            "theta": {"field": "abs_value", "type": "quantitative", "stack": True},
                            "order": {"field": "abs_value", "type": "quantitative", "sort": "descending"},
                            "color": {
                                "field": "component",
                                "type": "nominal",
                                "title": "component",
                                "scale": _loss_color_scale(comp_names),
                                "legend": {"orient": "bottom", "columns": 2, "labelLimit": 170},
                            },
                            "tooltip": [
                                {"field": "component", "title": "component"},
                                {"field": "value", "title": "value", "format": ".4f"},
                                {"field": "pct", "title": "% share (|v|)", "format": ".1f"},
                                {"field": "step", "title": "step"},
                            ],
                        },
                    },
                    {
                        "mark": {
                            "type": "text",
                            "radius": 80,
                            "fontSize": 11,
                            "fontWeight": "bold",
                            "color": "#ffffff",
                        },
                        "encoding": {
                            "theta": {"field": "abs_value", "type": "quantitative", "stack": True},
                            "order": {"field": "abs_value", "type": "quantitative", "sort": "descending"},
                            "text": {"field": "pct_label"},
                        },
                    },
                ],
                "width": "container",
                "height": 260,
                "autosize": {"type": "fit-x", "contains": "padding"},
            },
        }

    evol_panel: dict | None = None
    if train_comp_fields and "step" in train_fields:
        evol_panel = {
            "kind": "chart",
            "title": "Loss Components Evolution (last N steps)",
            "event": "train",
            "spec": {
                "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
                "data": {"name": "rows"},
                "params": [
                    {
                        "name": "last_n",
                        "value": 2000,
                        "bind": {
                            "input": "select",
                            "name": "last steps ",
                            "options": [500, 1000, 2000, 5000, 10000, 0],
                            "labels": ["500", "1,000", "2,000", "5,000", "10,000", "All"],
                        },
                    },
                    {
                        "name": "mode",
                        "value": "rel_latest",
                        "bind": {
                            "input": "select",
                            "name": "scale ",
                            "options": ["rel_latest", "pct", "raw"],
                            "labels": ["Relative to latest (×)", "100% share", "Raw value"],
                        },
                    },
                    {
                        "name": "smooth",
                        "value": 10,
                        "bind": {
                            "input": "select",
                            "name": "smooth ",
                            "options": [0, 10, 25],
                            "labels": ["Off", "10 pts", "25 pts"],
                        },
                    },
                ],
                "transform": [
                    {"filter": "datum.type === 'train' && isValid(datum.step)"},
                    {"joinaggregate": [{"op": "max", "field": "step", "as": "max_step"}]},
                    {"filter": "last_n === 0 || datum.step >= datum.max_step - last_n"},
                    {"fold": train_comp_fields, "as": ["raw_component", "raw_loss"]},
                    {"filter": "isValid(datum.raw_loss)"},
                    {
                        "window": [{"op": "mean", "field": "raw_loss", "as": "s10"}],
                        "frame": [-9, 0],
                        "groupby": ["raw_component"],
                        "sort": [{"field": "step", "order": "ascending"}],
                    },
                    {
                        "window": [{"op": "mean", "field": "raw_loss", "as": "s25"}],
                        "frame": [-24, 0],
                        "groupby": ["raw_component"],
                        "sort": [{"field": "step", "order": "ascending"}],
                    },
                    {
                        "calculate": "smooth === 25 ? datum.s25 : smooth === 10 ? datum.s10 : datum.raw_loss",
                        "as": "loss_val",
                    },
                    {"calculate": "replace(datum.raw_component, /^loss_/, '')", "as": "component"},
                    {"calculate": "abs(datum.loss_val)", "as": "abs_loss"},
                    {
                        "joinaggregate": [{"op": "sum", "field": "abs_loss", "as": "step_total_abs"}],
                        "groupby": ["step"],
                    },
                    {
                        "calculate": "datum.step_total_abs > 0 ? 100 * datum.abs_loss / datum.step_total_abs : 0",
                        "as": "share_pct",
                    },
                    {
                        "joinaggregate": [{"op": "argmax", "field": "step", "as": "latest_row"}],
                        "groupby": ["component"],
                    },
                    {
                        "calculate": (
                            "abs(datum.latest_row.loss_val) > 1e-9"
                            " ? datum.abs_loss / abs(datum.latest_row.loss_val) : 0"
                        ),
                        "as": "rel_latest",
                    },
                    {
                        "calculate": (
                            "mode === 'pct' ? datum.share_pct "
                            ": mode === 'rel_latest' ? datum.rel_latest : datum.loss_val"
                        ),
                        "as": "plot_val",
                    },
                ],
                "mark": {"type": "area", "opacity": 0.85, "tooltip": True},
                "encoding": {
                    "x": {"field": "step", "type": "quantitative", "title": "step", "scale": {"zero": False}},
                    "y": {
                        "field": "plot_val",
                        "type": "quantitative",
                        "title": "share (%) / × latest / loss",
                        "stack": "zero",
                    },
                    "color": {
                        "field": "component",
                        "type": "nominal",
                        "title": "component",
                        "scale": _loss_color_scale(comp_names),
                        "legend": {"orient": "bottom", "columns": 4, "labelLimit": 160},
                    },
                    "tooltip": [
                        {"field": "step", "title": "step"},
                        {"field": "component", "title": "component"},
                        {"field": "rel_latest", "title": "× latest", "format": ".2f"},
                        {"field": "share_pct", "title": "share (%)", "format": ".1f"},
                        {"field": "loss_val", "title": "raw value", "format": ".4f"},
                    ],
                },
                "width": "container",
                "height": 260,
                "autosize": {"type": "fit-x", "contains": "padding"},
            },
        }

    if pie_panel and evol_panel:
        return [{"kind": "columns", "widths": [1, 2], "columns": [[pie_panel], [evol_panel]]}]
    return [p for p in (pie_panel, evol_panel) if p is not None]


def build_preview_panels(job: JobInfo) -> list[dict]:
    """Generic Preview Row panels when `output/previews` contains step/epoch preview images."""
    folder = getattr(job, "path", None) or getattr(job, "folder", None)
    if not folder:
        return []
    pdir = os.path.join(folder, "output", "previews")
    if not os.path.isdir(pdir):
        return []
    has_any = False
    has_worst = False
    has_best = False
    try:
        for name in os.listdir(pdir):
            lower = name.lower()
            if lower.endswith((".png", ".jpg", ".jpeg", ".webp")):
                has_any = True
                if "_worst_" in lower:
                    has_worst = True
                elif "_best_" in lower:
                    has_best = True
    except OSError:
        return []
    if not has_any:
        return []

    main_preview: dict = {"kind": "preview-row", "title": "Previews", "step": "latest", "scale": 55}
    if has_worst or has_best:
        main_preview["glob"] = "!worst_*, !best_*"
    panels: list[dict] = [main_preview]
    if has_worst:
        panels.append(
            {"kind": "preview-row", "title": "Worst Examples", "step": "latest", "scale": 55, "glob": "worst_*"}
        )
    if has_best:
        panels.append(
            {"kind": "preview-row", "title": "Best Examples", "step": "latest", "scale": 55, "glob": "best_*"}
        )
    return panels


def build_lr_loss_panel(data: dict) -> dict | None:
    """Generic LR schedule (log right-axis) overlaid on train loss when `lr` and `loss` are logged."""
    events = _collect_event_fields(data)
    train_fields = events.get("train", set())
    if not {"loss", "lr"} <= train_fields:
        return None
    x_field = "step" if "step" in train_fields else ("epoch" if "epoch" in train_fields else None)
    if x_field is None:
        return None
    return {
        "kind": "chart",
        "title": "LR Schedule & Loss",
        "event": "train",
        "spec": {
            "$schema": "https://vega.github.io/schema/vega-lite/v5.json",
            "data": {"name": "rows"},
            "layer": [
                {
                    "transform": [{"filter": "datum.type === 'train' && isValid(datum.loss)"}],
                    "mark": {"type": "line", "opacity": 0.75, "tooltip": True},
                    "encoding": {
                        "x": {"field": x_field, "type": "quantitative", "title": x_field, "scale": {"zero": False}},
                        "y": {"field": "loss", "type": "quantitative", "title": "train loss", "scale": {"zero": False}},
                        "color": {"datum": "train loss"},
                        "detail": {"field": "_file", "type": "nominal"},
                    },
                },
                {
                    "transform": [{"filter": "datum.type === 'train' && isValid(datum.lr) && datum.lr > 0"}],
                    "mark": {"type": "line", "strokeDash": [4, 3], "strokeWidth": 1.8, "tooltip": True},
                    "encoding": {
                        "x": {"field": x_field, "type": "quantitative", "title": x_field, "scale": {"zero": False}},
                        "y": {
                            "field": "lr",
                            "type": "quantitative",
                            "title": "learning rate (log)",
                            "scale": {"type": "log"},
                            "axis": {"orient": "right", "grid": False, "format": ".1e"},
                        },
                        "color": {"datum": "lr"},
                        "detail": {"field": "_file", "type": "nominal"},
                    },
                },
            ],
            "resolve": {"scale": {"y": "independent"}},
            "width": "container",
            "height": 240,
            "autosize": {"type": "fit-x", "contains": "padding"},
        },
    }


def resolve(job: JobInfo, data: dict, saved, plugins=(), setting=None, folders=()) -> dict:
    """{"layout", "source": {"kind", "name"}, "label", "keys", "layouts"} of a job. `label`: the name a layout
    file gives itself, or None. `layouts`: every layout the page can show, as {"layout", "source", "label"}:
    the one of the job first, then those that come after it, then the layout files of the other jobs.

    `saved(scope, key)`: the saved layout or None; `data`: the data files of the job and their schema;
    `folders`: the user's config folders, highest priority first.
    """
    keys = job_keys(job)
    layouts: list[dict] = []
    others: list[dict] = []

    def entry(layout, kind, name, label=None):
        return {"layout": layout, "source": {"kind": kind, "name": name}, "label": label}

    def add(kind, name, layout, where):
        try:
            layouts.append(entry(validate(layout), kind, name))
        except ValueError as exc:
            log.warning("bujang: %s: %s", where, exc)

    def add_files(kind, folder, name_of):
        for path in _layout_files(folder):
            try:
                content = _read_file(path)
                found = entry(_layout(content, data, job_info=job), kind, name_of(path), content["name"])
            except (OSError, ValueError) as exc:
                log.warning("bujang: %s: %s", path, exc)
                continue
            mine = any(fnmatch.fnmatchcase(key, p) for p in content["jobs"] for key in (keys["script"], job.id))
            (layouts if mine else others).append(found)

    for scope in SCOPES:
        found = saved(scope, keys[scope]) if keys[scope] else None
        if found is not None:
            layouts.append(entry(found, scope, keys[scope]))
    for folder in dict.fromkeys(folders):
        add_files("file", folder, lambda path: path)
    for plugin, found in call_hook(plugins, "overview_layout", job, data):
        if found is not None:
            add("plugin", plugin.name, found, f"plugin {plugin.name}: overview_layout({job.id})")
    for plugin in plugins:
        if plugin.config_dir:
            add_files("plugin", plugin.config_dir, lambda path, p=plugin: f"{p.name}/{os.path.basename(path)}")
    if setting:
        add("setting", None, setting, "the overview_layout setting")
    built_in = _read_file(DEFAULT_FILE)
    layouts.append(entry(_layout(built_in, data, job_info=job), "default", None, built_in["name"]))
    return {**layouts[0], "keys": keys, "layouts": layouts + others}


#
# Overview of a collection of jobs: the jobs of an experiment, a group, a project compared
#
COLLECTION_CHARTS = 4


def collection_layout(data: dict) -> dict:
    """The built-in layout of a collection (`data`: its data files, every job's): a table comparing the jobs
    (their arguments, the last and best loss, the throughput), the loss and the throughput of each job"""
    job = _JobData(data)
    v = job.values
    charts, metrics = [], []

    def chart(title, event, x, y):
        return {"kind": "chart", "title": title, "event": event, "mark": "line", "x": x, "y": y, "color": "_job"}

    if "loss.event" in v:
        charts.append(chart("Train loss", v["loss.event"], v["loss.x"], v["loss.field"]))
        metrics += [
            {"event": v["loss.event"], "field": v["loss.field"], "stat": "last", "title": "loss"},
            {"event": v["loss.event"], "field": v["loss.field"], "stat": "min", "title": "best loss"},
        ]
        if "val.event" in v:
            if v["val.x"] != "_step":
                charts.append(chart("Validation loss", v["val.event"], v["val.x"], v["val.field"]))
            metrics += [
                {"event": v["val.event"], "field": v["val.field"], "stat": "last", "title": "val loss"},
                {"event": v["val.event"], "field": v["val.field"], "stat": "min", "title": "best val loss"},
            ]
    if "throughput.event" in v:
        charts.append(chart(v["throughput.title"], v["throughput.event"], v["throughput.x"], v["throughput.field"]))
        event, field = v["throughput.event"], v["throughput.field"]
        metrics.append({"event": event, "field": field, "stat": "mean", "title": v["throughput.title"]})
    if not charts:
        # the plotted events: the page guesses their fields, a line per job
        charts = [{"kind": "chart", "title": e or "records", "event": e, "color": "_job"} for e in job.by_count]
    charts = charts[:COLLECTION_CHARTS]
    panels: list[dict] = [{"kind": "compare", "title": "Jobs", "metrics": metrics}]
    for i in range(0, len(charts), 2):
        pair = charts[i : i + 2]
        panels.append({"kind": "columns", "columns": [[c] for c in pair]} if len(pair) > 1 else pair[0])
    return validate({"panels": panels})


def resolve_collection(organizer: str, value: str, data: dict, saved: dict | None) -> dict:
    """{"layout", "source", "label", "keys", "layouts", "blocks"} of a collection (the shape of `resolve`):
    the one saved for it, else the built-in comparison. `keys.collection`: what a layout is saved for"""
    built_in = collection_layout(data)
    layouts = []
    if saved is not None:
        try:
            layouts.append({"layout": validate(saved), "source": {"kind": organizer, "name": value}, "label": None})
        except ValueError as exc:
            log.warning("bujang: the layout saved for %s %s: %s", organizer, value, exc)
    layouts.append({"layout": built_in, "source": {"kind": "default", "name": None}, "label": "Comparison"})
    blocks = [b for p in built_in["panels"] for b in (sum(p["columns"], []) if p["kind"] == "columns" else [p])]
    return {
        **layouts[0],
        "keys": {"experiment": None, "script": "", "collection": {"scope": organizer, "key": value}},
        "layouts": layouts,
        "blocks": blocks,
    }


def save_template_name(meta_dir: str, template):
    """meta/template.txt: the template a job was submitted from"""
    if not isinstance(template, str) or not template.strip() or re.search(r"[\x00-\x1f]", template):
        return
    try:
        with open(os.path.join(meta_dir, TEMPLATE_FILE), "w") as fp:
            fp.write(template.strip()[:200])
    except OSError:
        log.warning("bujang: cannot save %s/%s", meta_dir, TEMPLATE_FILE)
