"""The layout of a job's Overview tab: its panels (the log view, the charts) and where it comes from.

A layout is JSON::

    {"panels": [
        {"kind": "logs", "title": "Logs", "levels": ["info", "warning", "error"]},
        {"kind": "chart", "title": "Loss", "event": "train", "x": "step", "y": "loss"},
        {"kind": "chart", "event": "test", "spec": {...Vega-Lite...}},
    ]}

* ``logs``: the rows of role ``log`` of the JSONL files (`bujang.server.jsonldata`); ``levels``: only
  these levels (all when absent).
* ``chart``: the rows of ``event`` (of the ``files``: comma separated paths or globs relative to the
  job folder, all when absent), drawn by a Vega-Lite ``spec`` (its data is the named dataset
  ``rows``), or by the fields of the page's chart builder (``mark``, ``x``, ``y``, ``aggregate`` of
  y, ``color``, ``column``, ``row``, ``log_x``, ``log_y``, ``zero``); neither: the page picks the
  fields as its builder does.

The layout of a job is the first of (`resolve`):

1. the one saved for its experiment (``meta/experiment.txt``)
2. the one saved for its script: the name of the template it was submitted from
   (``meta/template.txt``, without folder nor suffix: ``mila/mnist.sh`` is ``mnist``), else its job
   name (its id without the ``_<8 characters>`` suffix)
3. the first plugin whose ``overview_layout(job, data)`` returns one (None: not this job)
4. the ``overview_layout`` setting
5. the built-in one (`default_layout`): the log view when the job has logs, then a chart per
   plotted event
"""

from __future__ import annotations

import json
import logging
import os
import re

from ..organizer import JobInfo
from ..plugin import call_hook
from .jsonldata import LOG, METRIC

log = logging.getLogger("bujang")

SCOPES = ("experiment", "script")
PANEL_KINDS = ("logs", "chart")
MAX_PANELS = 50
MAX_BYTES = 256 * 1024
# charts of the built-in layout
DEFAULT_CHARTS = 8
# meta/<TEMPLATE_FILE>: the template a job was submitted from (its script key)
TEMPLATE_FILE = "template.txt"

_COMMON = {"kind", "title"}
_FIELDS = {
    "logs": _COMMON | {"levels", "files"},
    "chart": _COMMON
    | {"event", "files", "spec", "mark", "x", "y", "aggregate", "color", "column", "row", "log_x", "log_y", "zero"},
}
_STRINGS = {"title", "event", "files", "mark", "x", "y", "aggregate", "color", "column", "row"}
_BOOLS = {"log_x", "log_y", "zero"}
_JOB_SUFFIX = re.compile(r"_[0-9a-f]{8}$")


def validate(layout) -> dict:
    """The layout checked (ValueError when it is not one); JSON text is parsed"""
    if isinstance(layout, str):
        try:
            layout = json.loads(layout)
        except ValueError as exc:
            raise ValueError(f"layout: not JSON: {exc}") from None
    if not isinstance(layout, dict) or not isinstance(layout.get("panels"), list):
        raise ValueError('layout: expected {"panels": [...]}')
    if set(layout) - {"panels"}:
        raise ValueError(f"layout: unknown keys {sorted(set(layout) - {'panels'})}")
    panels = layout["panels"]
    if len(panels) > MAX_PANELS:
        raise ValueError(f"layout: at most {MAX_PANELS} panels")
    for i, panel in enumerate(panels):
        where = f"layout: panel {i}"
        if not isinstance(panel, dict) or panel.get("kind") not in PANEL_KINDS:
            raise ValueError(f"{where}: expected an object with kind {' or '.join(PANEL_KINDS)}")
        unknown = set(panel) - _FIELDS[panel["kind"]]
        if unknown:
            raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
        for key, value in panel.items():
            if key in _STRINGS and not isinstance(value, str):
                raise ValueError(f"{where}: {key} must be a string")
            if key in _BOOLS and not isinstance(value, bool):
                raise ValueError(f"{where}: {key} must be true or false")
        if "spec" in panel and not isinstance(panel["spec"], dict):
            raise ValueError(f"{where}: spec must be a Vega-Lite object")
        if "levels" in panel and not (
            isinstance(panel["levels"], list) and all(isinstance(v, str) for v in panel["levels"])
        ):
            raise ValueError(f"{where}: levels must be a list of strings")
    if len(json.dumps(layout)) > MAX_BYTES:
        raise ValueError(f"layout: at most {MAX_BYTES // 1024} KiB")
    return layout


def validate_key(scope, key) -> tuple[str, str]:
    if scope not in SCOPES:
        raise ValueError(f"scope: one of {', '.join(SCOPES)}")
    if not isinstance(key, str) or not key.strip() or len(key) > 200 or re.search(r"[\x00-\x1f]", key):
        raise ValueError("key: one line of text, at most 200 characters")
    return scope, key.strip()


def default_layout(data: dict) -> dict:
    """The built-in layout for the JSONL files of a job (`data`: GET /jobs/<id>/data)"""
    counts: dict[str, int] = {}
    has_logs = False
    for f in data.get("files") or []:
        for e in f.get("events") or []:
            if e.get("role") == LOG:
                has_logs = True
            elif e.get("role", METRIC) == METRIC:
                counts[e["event"]] = counts.get(e["event"], 0) + e.get("count", 0)
    panels: list[dict] = [{"kind": "logs", "title": "Logs"}] if has_logs else []
    for event, _ in sorted(counts.items(), key=lambda item: -item[1])[:DEFAULT_CHARTS]:
        panels.append({"kind": "chart", "title": event or "records", "event": event})
    return {"panels": panels}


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


def resolve(job: JobInfo, data: dict, saved, plugins=(), setting=None) -> dict:
    """{"layout", "source": {"kind", "name"}, "keys"} of a job.

    `saved(scope, key)`: the saved layout or None; `data`: the JSONL files of the job and their schema.
    """
    keys = job_keys(job)
    for scope in SCOPES:
        if keys[scope]:
            found = saved(scope, keys[scope])
            if found is not None:
                return {"layout": found, "source": {"kind": scope, "name": keys[scope]}, "keys": keys}
    for plugin, found in call_hook(plugins, "overview_layout", job, data):
        if found is None:
            continue
        try:
            return {"layout": validate(found), "source": {"kind": "plugin", "name": plugin.name}, "keys": keys}
        except ValueError as exc:
            log.warning("bujang plugin %s: overview_layout(%s): %s", plugin.name, job.id, exc)
    if setting:
        try:
            return {"layout": validate(setting), "source": {"kind": "setting", "name": None}, "keys": keys}
        except ValueError as exc:
            log.warning("bujang: the overview_layout setting: %s", exc)
    return {"layout": default_layout(data), "source": {"kind": "default", "name": None}, "keys": keys}


def save_template_name(meta_dir: str, template):
    """meta/template.txt: the template a job was submitted from"""
    if not isinstance(template, str) or not template.strip() or re.search(r"[\x00-\x1f]", template):
        return
    try:
        with open(os.path.join(meta_dir, TEMPLATE_FILE), "w") as fp:
            fp.write(template.strip()[:200])
    except OSError:
        log.warning("bujang: cannot save %s/%s", meta_dir, TEMPLATE_FILE)
