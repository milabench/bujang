"""The layout of the Overview tab: validation, the built-in layout, the order of its sources, the routes."""

from __future__ import annotations

import json
import os
import time
import types
from pathlib import Path

import pytest
import yaml
from conftest import make_bujang
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from bujang import BujangError, Plugin
from bujang.fastapi import create_router
from bujang.flask import register_flask
from bujang.organizer import JobInfo
from bujang.server import overview

CHART = {"kind": "chart", "title": "Loss", "event": "train", "x": "step", "y": "loss"}
LOGS = {"kind": "logs", "levels": ["warning", "error"]}


def _lines(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def _job(bujang, jr="mnist_0123abcd", experiment=None, template=None) -> Path:
    job = Path(bujang.jobs_folder) / jr
    (job / "meta").mkdir(parents=True)
    if experiment:
        (job / "meta" / "experiment.txt").write_text(experiment)
    if template:
        (job / "meta" / "template.txt").write_text(template)
    (job / "output").mkdir()
    (job / "output" / "data.jsonl").write_text(
        _lines(
            {"time": 1, "type": "train", "data": {"step": 1, "loss": 2.0}},
            {"time": 2, "type": "train", "data": {"step": 2, "loss": 1.0}},
            {"time": 3, "type": "test", "data": {"accuracy": 0.9}},
        )
    )
    (job / "output" / "log.jsonl").write_text(
        _lines({"time": 1, "type": "log", "level": "info", "logger": "mnist", "message": "start", "data": {}})
    )
    return job


@pytest.fixture(params=["fastapi", "flask"])
def http(request, tmp_path):
    bujang = make_bujang(tmp_path)
    if request.param == "fastapi":
        app = FastAPI()
        app.include_router(create_router(bujang))
        client = TestClient(app)
    else:
        app = Flask(__name__)
        register_flask(app, bujang)
        client = app.test_client()
    return bujang, client


def _json(reply):
    return reply.json() if callable(getattr(reply, "json", None)) else reply.get_json()


def test_validate():
    layout = {"panels": [LOGS, CHART, {"kind": "chart", "event": "test", "spec": {"mark": "bar"}}]}
    assert overview.validate(layout) == layout
    assert overview.validate(json.dumps(layout)) == layout
    stats = {
        "kind": "stats",
        "metrics": [{"event": "rate", "field": "rate"}, {"event": "gpu", "field": "a.b", "title": "x"}],
    }
    media = {"kind": "artifacts", "title": "Samples", "files": "output/*.png"}
    columns = {
        "panels": [
            {"kind": "columns", "columns": [[CHART, LOGS], [CHART, media], [{"kind": "files"}, stats]]},
            LOGS,
            media,
        ]
    }
    assert overview.validate(columns) == columns
    gantt = {
        "kind": "columns",
        "columns": [[CHART], [{**stats, "metrics": [{"event": "span", "field": "seconds", "by": "task,name"}]}]],
        "widths": [2, 1],
    }
    assert overview.validate({"panels": [{**CHART, "skip": 5}]}) == {"panels": [{**CHART, "skip": 5}]}
    gantt["columns"][1][0]["show"] = ["total", "busy"]
    assert overview.validate({"panels": [gantt]}) == {"panels": [gantt]}
    for bad, message in [
        ([], "expected"),
        (
            {"panels": [{"kind": "table"}]},
            "kind logs or chart or artifacts or files or stats or compare or preview-row or preview"
            " or preview-compare or section or health or text or columns",
        ),
        ({"panels": [{"kind": "stats", "metrics": "rate"}]}, "metrics must be"),
        ({"panels": [{"kind": "stats", "metrics": [{"event": "rate"}]}]}, "metrics must be"),
        ({"panels": [{"kind": "stats", "metrics": [{"event": "rate", "field": 3}]}]}, "metrics must be"),
        ({"panels": [{"kind": "artifacts", "files": ["a.png"]}]}, "files must be a string"),
        ({"panels": [{**stats, "show": ["sum"]}]}, "show must be"),
        ({"panels": [{"kind": "columns", "columns": [[], []], "widths": [2]}]}, "per column"),
        ({"panels": [{"kind": "columns", "columns": [[], []], "widths": [2, 0]}]}, "per column"),
        ({"panels": [{"kind": "columns", "columns": [[], []], "widths": [2, True]}]}, "per column"),
        ({"panels": [{"kind": "columns"}]}, "lists of panels"),
        ({"panels": [{"kind": "columns", "columns": []}]}, "lists of panels"),
        ({"panels": [{"kind": "columns", "columns": [[]] * 7}]}, "lists of panels"),
        ({"panels": [{"kind": "columns", "columns": [LOGS]}]}, "lists of panels"),
        ({"panels": [{"kind": "columns", "columns": [[]], "title": "x"}]}, "unknown keys"),
        ({"panels": [{"kind": "columns", "columns": [[], [{**CHART, "x": 3}]]}]}, "column 1: panel 0: x must"),
        (
            {"panels": [{"kind": "columns", "columns": [[{"kind": "columns", "columns": [[]]}]]}]},
            "kind logs or chart or artifacts or files or stats or compare",
        ),
        ({"panels": [{"kind": "columns", "columns": [[LOGS] * 30, [LOGS] * 20]}]}, "at most 50 panels"),
        ({"panels": [{**CHART, "colour": "x"}]}, "unknown keys ['colour']"),
        ({"panels": [{**CHART, "skip": -1}]}, "skip must be"),
        ({"panels": [{**CHART, "skip": True}]}, "skip must be"),
        ({"panels": [{**CHART, "x": 3}]}, "x must be a string"),
        ({"panels": [{**CHART, "spec": "bar"}]}, "Vega-Lite object"),
        ({"panels": [{"kind": "logs", "levels": "error"}]}, "list of strings"),
        ({"panels": [], "title": "x"}, "unknown keys"),
        ("{not json", "not JSON"),
    ]:
        with pytest.raises(ValueError, match=message.replace("[", r"\[").replace("]", r"\]")):
            overview.validate(bad)


def _event(name, *fields, role="metric", count=10):
    return {
        "event": name,
        "role": role,
        "count": count,
        "fields": [{"name": f, "type": "number", "count": count} for f in fields],
    }


def _sections(*files):
    """The panels of the default layout, section headers included"""
    layout = overview.default_layout({"files": [{"events": list(events)} for events in files]})
    *panels, header, last = overview.validate(layout)["panels"]
    # always at the end: the log view and the files, under their section
    assert header == {"kind": "section", "title": "Logs & Artifacts"}
    assert last == {"kind": "columns", "columns": [[LOG_VIEW], [FILES]]}
    return panels


def _default(*files):
    """The panels of the default layout without the section headers, the log view last"""
    return [p for p in _sections(*files) if p["kind"] != "section"] + [LOG_VIEW]


LOG_VIEW = {"kind": "logs", "title": "Logs"}
FILES = {"kind": "files", "title": "Files"}
HEALTH = {"kind": "health", "title": "Run Health"}


def test_default_layout():
    """Run health, losses | throughput, the learning rate against the loss, the log view under them"""
    health, columns, lr, logs = _default(
        [_event("log", role="log", count=100)],
        [
            _event("progress", "epoch", "step", "samples", count=500),
            _event("train", "epoch", "step", "loss", "lr"),
            _event("epoch", "epoch", "seconds", "samples_per_second"),
            _event("test", "epoch", "loss", "accuracy"),
        ],
    )
    assert health == HEALTH and logs == LOG_VIEW and columns["kind"] == "columns"
    assert (lr["title"], lr["event"]) == ("LR Schedule & Loss", "train")
    [loss], [throughput] = columns["columns"]
    assert loss["event"] == "train,test" and throughput["event"] == "epoch"
    train, val = loss["spec"]["layer"]
    # the test rows have no step: the last one of their epoch
    assert loss["spec"]["transform"][0]["groupby"] == ["_file", "epoch"]
    assert [layer["encoding"]["x"]["field"] for layer in (train, val)] == ["step", "_step"]
    assert [layer["encoding"]["y"]["title"] for layer in (train, val)] == ["train loss", "val loss"]
    assert val["encoding"]["y"]["axis"]["orient"] == "right"
    assert loss["spec"]["resolve"] == {"scale": {"y": "independent"}}
    assert train["transform"] == [{"filter": 'datum.type === "train" && isValid(datum["loss"])'}]
    encoding = throughput["spec"]["encoding"]
    assert (encoding["x"]["field"], encoding["y"]["field"]) == ("epoch", "samples_per_second")


def test_default_layout_progress_on_top():
    progress = _event("progress", "epoch", "global_current_step", "global_total_step", "elapsed")
    bar, health, loss, logs = _default([progress, _event("train", "step", "loss")])
    assert (bar["title"], bar["event"], bar["spec"]["height"]) == ("Progress", "progress", 60)
    assert health == HEALTH and loss["title"] == "Loss" and logs == LOG_VIEW


def test_default_layout_of_an_instrumented_job():
    instruments = [
        _event("gpu", "sampled", "device", "load", "power", "memory_used", "memory_total", count=240),
        _event("rate", "batch", "batch_size", "elapsed", "start", "end", count=2000),
        _event("span", "start", "end", "seconds", "name", role="other", count=4000),
    ]
    train = [_event("train", "step", "loss"), _event("epoch", "epoch", "samples_per_second")]
    panels = _default([*instruments, *train])
    assert [p.get("title") or [c[0]["title"] for c in p["columns"]] for p in panels] == [
        "Run Health",
        ["Loss", "Throughput"],
        ["GPU", "GPU memory"],
        ["Gantt", "Where the time goes"],
        "Logs",
    ]
    assert panels[3]["widths"] == [2, 1]
    # spans without name: the Gantt chart on the whole width
    [gantt, _] = _default([_event("span", "start", "seconds", role="other")])
    assert gantt["title"] == "Gantt"
    for [chart] in panels[2]["columns"]:
        assert chart["event"] == "gpu" and set(chart) == {"kind", "title", "event", "spec"}
    # no loss nor throughput: no second chart of the gpu events
    rate, gpus, gantt, logs = _default(instruments)
    assert [p["event"] for p in (rate, gpus["columns"][0][0], gantt["columns"][0][0])] == ["rate", "gpu", "span"]
    assert logs == LOG_VIEW
    # without the memory: the load and power on the whole width
    [gpu, _] = _default([_event("gpu", "sampled", "load", "power")])
    assert gpu["title"] == "GPU"


def test_default_layout_of_other_data():
    # both losses on the same rows, no throughput: the whole width
    loss, logs = _default([_event("metrics", "global_step", "train/loss", "val_loss")])
    assert loss["event"] == "metrics" and len(loss["spec"]["layer"]) == 2 and not loss["spec"]["transform"]
    assert logs == LOG_VIEW
    # in another file: the steps of the epoch, whatever the file
    # (train / val events: the run health on top)
    health, loss, _ = _default([_event("train", "epoch", "step", "loss")], [_event("val", "epoch", "loss")])
    assert health == HEALTH
    assert loss["spec"]["transform"][0]["groupby"] == ["epoch"]
    # a validation loss that cannot be placed on the steps
    _, loss, _ = _default([_event("train", "step", "loss"), _event("eval", "loss")])
    assert loss["event"] == "train" and len(loss["spec"]["layer"]) == 1
    # neither: a chart per plotted event
    data = [_event("gpu", "power"), _event("bench", "rate", count=30), _event("line", role="other")]
    assert _default(data) == [
        {"kind": "chart", "title": "bench", "event": "bench"},
        {"kind": "chart", "title": "gpu", "event": "gpu"},
        LOG_VIEW,
    ]
    assert _default() == [LOG_VIEW]


def test_default_layout_sections():
    """A section header over each group of panels, none over an empty group"""

    def headers(*files):
        return [p["title"] for p in _sections(*files) if p["kind"] == "section"]

    instruments = [
        _event("gpu", "sampled", "device", "load", "power", "memory_used", "memory_total", count=240),
        _event("span", "start", "end", "seconds", "name", role="other", count=4000),
    ]
    assert headers(*[[*instruments, _event("train", "step", "loss")]]) == [
        "Convergence & Metrics",
        "Hardware & Utilization",
        "Speed & Bottlenecks",
    ]
    assert headers([_event("gpu", "sampled", "load", "power")]) == ["Hardware & Utilization"]
    # the visuals (model previews) and the health need data this job does not have
    assert headers([_event("metrics", "global_step", "train/loss")]) == ["Convergence & Metrics"]
    assert HEALTH not in _sections([_event("metrics", "global_step", "train/loss")])
    assert headers() == []


def test_layout_files(http, monkeypatch, caplog, tmp_path):
    bujang, client = http
    _job(bujang, template="mila/mnist.sh")

    def found():
        reply = _json(client.get("/api/slurm/jobs/mnist_0123abcd/overview/layout"))
        return reply["source"], reply["layout"]["panels"], reply["blocks"]

    # the charts to add: the ones whose spec needs no field of the job, or has it
    assert [b["title"] for b in found()[2]] == [
        "Progress",
        "Loss",
        "GPU",
        "GPU memory",
        "Timing Gantt (cumulative s)",
        "Speed (avg ms / call)",
        "Gantt",
    ]

    plugin, user = tmp_path / "plugin", tmp_path / "user"
    for folder in (plugin, user):
        (folder / "layouts").mkdir(parents=True)

    class Mine(Plugin):
        name = "mine"
        config_dir = str(plugin)

    monkeypatch.setattr(bujang.config_sources, "plugins", [Mine()])
    monkeypatch.setattr(bujang.config, "user_config_dir", str(user))
    (plugin / "layouts" / "mnist.yaml").write_text("panels: [{use: logs}]")
    (plugin / "layouts" / "other.yaml").write_text("panels: []")
    assert found()[:2] == ({"kind": "plugin", "name": "mine/mnist.yaml"}, [LOG_VIEW])

    # the user's: built-in panels, a spec of its own, panels without data left out
    path = user / "layouts" / "mnist.yaml"
    path.write_text(
        """
panels:
  - use: gpu
  - kind: columns
    columns:
      - - {use: loss, title: Mine}
      - - use: throughput
  - kind: chart
    event: test
    needs: {test: [accuracy]}
    spec: {mark: bar, encoding: {"y": {field: accuracy}}}
  - {kind: chart, event: nope, needs: {nope: [x]}, spec: {mark: bar}}
  - use: events
"""
    )
    source, (loss, accuracy), _ = found()
    assert source == {"kind": "file", "name": str(path)}
    assert loss["title"] == "Mine" and len(loss["spec"]["layer"]) == 1  # the test rows have no loss
    assert accuracy == {
        "kind": "chart",
        "event": "test",
        "spec": {"mark": "bar", "encoding": {"y": {"field": "accuracy"}}},
    }

    # what the page can switch to: the one of the job, the next ones, the files of other scripts
    reply = _json(client.get("/api/slurm/jobs/mnist_0123abcd/overview/layout"))
    assert [(entry["source"]["kind"], entry["source"]["name"]) for entry in reply["layouts"]] == [
        ("file", str(path)),
        ("plugin", "mine/mnist.yaml"),
        ("default", None),
        ("plugin", "mine/other.yaml"),
    ]
    assert reply["layouts"][0] == {"layout": reply["layout"], "source": source, "label": None}

    # a name, and the jobs it is for: patterns of scripts or job ids (else the script of its name)
    for jobs, mine in [("mn*", True), ("[train, '*_0123abcd']", True), ("train", False)]:
        (user / "layouts" / "a.yaml").write_text(f"{{name: Short, jobs: {jobs}, panels: [{{use: logs}}]}}")
        reply = _json(client.get("/api/slurm/jobs/mnist_0123abcd/overview/layout"))
        assert (reply["label"] == "Short") is mine
        assert "Short" in [entry["label"] for entry in reply["layouts"]]
    (user / "layouts" / "a.yaml").unlink()

    # not valid: a warning, the next source
    for text, message in [
        ("panels: [{use: nope}]", "use: one of"),
        ("panels: [{kind: chart, title: '${loss.nope}'}]", "unknown variable"),
        ("panels: {", "not YAML"),
        ("panels: [{kind: logs, needs: [loss.nope]}]", "needs: expected"),
        ("panels: [{kind: logs, needs: {train: 3}}]", "needs: expected"),
        ("[]", "expected `panels"),
        ("{panels: [], jobs: 3}", "jobs: expected"),
        ("{panels: [], name: 3}", "name must be"),
        ("{panels: [], nme: x}", "unknown keys"),
        ("panels: [{kind: table}]", "expected an object with kind"),
        ("panels: [{kind: columns, columns: [1]}]", "lists of panels"),
    ]:
        path.write_text(text)
        caplog.clear()
        with caplog.at_level("WARNING"):
            assert found()[0]["kind"] == "plugin"
        assert message in caplog.text


def test_script_key(tmp_path):
    for template, key in [
        ("mila/mnist.sh", "mnist"),
        ("train.sbatch", "train"),
        ("notes.txt", "notes.txt"),
        (None, "mnist.cpu"),
    ]:
        job = tmp_path / f"job_{key}" / "mnist.cpu_0123abcd"
        (job / "meta").mkdir(parents=True)
        if template:
            (job / "meta" / "template.txt").write_text(template)
        assert overview.script_key(JobInfo(job.name, str(job))) == key


def test_sources_in_order(http, monkeypatch):
    bujang, client = http
    _job(bujang, experiment="lr sweep", template="mila/mnist.sh")

    def layout():
        reply = client.get("/api/slurm/jobs/mnist_0123abcd/overview/layout")
        assert reply.status_code == 200, _json(reply)
        return _json(reply)

    # 5. built-in
    found = layout()
    assert found["source"] == {"kind": "default", "name": None}
    assert found["keys"] == {"experiment": "lr sweep", "script": "mnist"}
    # the run health, train and test loss (no samples per second), then the log view, each group under its section
    assert [p["kind"] for p in found["layout"]["panels"]] == ["health", "section", "chart", "section", "columns"]

    # 4. the setting
    bujang.config.overview_layout = {"panels": [LOGS]}
    assert layout()["source"]["kind"] == "setting"

    # 3. a plugin (None: not this job; an invalid layout is skipped)
    seen = []

    class Skips(Plugin):
        name = "a_skips"

        def overview_layout(self, job, data):
            seen.append((job.id, sorted(e["event"] for f in data["files"] for e in f["events"])))
            return None

    class Invalid(Plugin):
        name = "b_invalid"

        def overview_layout(self, job, data):
            return {"panels": "nope"}

    class Mine(Plugin):
        name = "c_mine"

        def overview_layout(self, job, data):
            return {"panels": [CHART]} if job.meta("experiment.txt") == "lr sweep" else None

    monkeypatch.setattr(bujang.config_sources, "plugins", [Skips(), Invalid(), Mine()])
    found = layout()
    assert found["source"] == {"kind": "plugin", "name": "c_mine"}
    assert found["layout"] == {"panels": [CHART]}
    assert seen == [("mnist_0123abcd", ["log", "test", "train"])]

    # 2. saved for the script, 1. saved for the experiment
    for scope, key, panels in [("script", "mnist", [LOGS]), ("experiment", "lr sweep", [CHART, LOGS])]:
        reply = client.post(
            "/api/slurm/overview/layouts", json={"scope": scope, "key": key, "layout": {"panels": panels}}
        )
        assert _json(reply)["success"] is True
        found = layout()
        assert found["source"] == {"kind": scope, "name": key} and found["layout"] == {"panels": panels}

    saved = _json(client.get("/api/slurm/overview/layouts"))
    assert [(s["scope"], s["key"]) for s in saved] == [("experiment", "lr sweep"), ("script", "mnist")]

    # removed: the next source
    reply = client.post("/api/slurm/overview/layouts", json={"scope": "experiment", "key": "lr sweep", "layout": None})
    assert _json(reply)["removed"] is True
    assert layout()["source"] == {"kind": "script", "name": "mnist"}


def test_routes_refuse_bad_input(http):
    bujang, client = http
    for body, message in [
        ({"scope": "cluster", "key": "a", "layout": None}, "scope"),
        ({"scope": "script", "key": "a\nb", "layout": None}, "key"),
        ({"scope": "script", "key": "a", "layout": {"panels": [{"kind": "table"}]}}, "panel 0"),
    ]:
        reply = client.post("/api/slurm/overview/layouts", json=body)
        assert reply.status_code == 400 and message in _json(reply)["error"]
    assert client.get("/api/slurm/jobs/nope_0123abcd/overview/layout").status_code == 404
    assert client.get("/api/slurm/jobs/..%2Fx/overview/layout").status_code in (400, 404)


def test_submit_keeps_the_template(bujang, runner):
    app = FastAPI()
    app.include_router(create_router(bujang))
    client = TestClient(app)
    reply = client.post(
        "/api/slurm/submit",
        json={"cluster": "alpha", "script": "#!/bin/bash\necho\n", "job_name": "run", "template": "alpha/mnist.sh"},
    )
    jr = reply.json()["jr_job_id"]
    meta = Path(bujang.jobs_folder) / jr / "meta"
    assert (meta / "template.txt").read_text() == "alpha/mnist.sh"
    assert overview.job_keys(JobInfo(jr, str(meta.parent))) == {"experiment": None, "script": "mnist"}


def test_setting(tmp_path):
    bujang = make_bujang(tmp_path / "one", user_config_dir=str(tmp_path / "cfg"), settings_writable=True)
    out = bujang.settings.update({"overview_layout": {"panels": [LOGS]}})
    assert out["applied"] == ["overview_layout"] and bujang.config.overview_layout == {"panels": [LOGS]}
    assert yaml.safe_load((tmp_path / "cfg" / "config.yaml").read_text()) == {"overview_layout": {"panels": [LOGS]}}
    with pytest.raises(BujangError, match="overview_layout"):
        bujang.settings.update({"overview_layout": {"panels": [{"kind": "table"}]}})
    bujang.settings.update({"overview_layout": None})
    assert bujang.config.overview_layout is None


#
# Overview of a collection: the jobs of an experiment, a group, a project compared
#
def _collection_job(bujang, jr, experiment, lr, losses):
    job = _job(bujang, jr, experiment=experiment)
    (job / "arguments.json").write_text(json.dumps({"LR": lr}))
    (job / "output" / "data.jsonl").write_text(
        _lines(*({"time": i, "type": "train", "data": {"step": i, "loss": v}} for i, v in enumerate(losses)))
    )
    return job


def _client(bujang):
    app = FastAPI()
    app.include_router(create_router(bujang))
    return TestClient(app)


def test_collection_data_rows_and_layout(tmp_path):
    bujang = make_bujang(tmp_path)
    _collection_job(bujang, "train_aaaaaaaa", "sweep", "0.1", [3.0, 2.0])
    _collection_job(bujang, "train_bbbbbbbb", "sweep", "0.01", [3.0, 1.0, 0.5])
    _collection_job(bujang, "other_cccccccc", "elsewhere", "1", [9.0])
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    client = _client(bujang)

    data = client.get("/api/slurm/collections/experiments/sweep/data").json()
    assert {j["jr_job_id"]: j["args"] for j in data["jobs"]} == {
        "train_aaaaaaaa": {"LR": "0.1"},
        "train_bbbbbbbb": {"LR": "0.01"},
    }
    paths = {f["path"] for f in data["files"]}
    assert "train_aaaaaaaa/output/data.jsonl" in paths and not any(p.startswith("other_") for p in paths)
    train = next(e for f in data["files"] for e in f["events"] if e["event"] == "train")
    assert {"_job", "_label", "args.LR"} <= {x["name"] for x in train["fields"]}, "offered to the chart builder"

    rows = client.get(
        "/api/slurm/collections/experiments/sweep/data/rows", params={"event": "train", "fields": "step,loss,args.LR"}
    ).json()
    assert len(rows) == 5
    by_job = {}
    for row in rows:
        by_job.setdefault(row["_job"], []).append(row["loss"])
        assert row["args"]["LR"] in ("0.1", "0.01") and row["_label"] == row["_job"]
    assert by_job == {"train_aaaaaaaa": [3.0, 2.0], "train_bbbbbbbb": [3.0, 1.0, 0.5]}
    one = client.get(
        "/api/slurm/collections/experiments/sweep/data/rows", params={"files": "train_bbbbbbbb/*", "event": "train"}
    ).json()
    assert {r["_job"] for r in one} == {"train_bbbbbbbb"}

    # the built-in comparison: a table of the jobs, a line per job
    found = client.get("/api/slurm/collections/experiments/sweep/overview/layout").json()
    assert found["source"] == {"kind": "default", "name": None}
    assert found["keys"]["collection"] == {"scope": "experiments", "key": "sweep"}
    compare, chart = found["layout"]["panels"][0], found["layout"]["panels"][1]
    assert compare["kind"] == "compare" and {"field": "loss", "stat": "min"} == {
        k: compare["metrics"][1][k] for k in ("field", "stat")
    }
    assert chart == {"kind": "chart", "title": "Train loss", "event": "train", "mark": "line", "x": "step",
                     "y": "loss", "color": "_job"}  # fmt: skip

    # saved for the experiment
    layout = {"panels": [{"kind": "compare", "metrics": [{"event": "train", "field": "loss", "stat": "last"}],
                          "args": ["LR"]}]}  # fmt: skip
    reply = client.post("/api/slurm/overview/layouts", json={"scope": "experiments", "key": "sweep", "layout": layout})
    assert reply.status_code == 200, reply.text
    found = client.get("/api/slurm/collections/experiments/sweep/overview/layout").json()
    assert found["layout"] == layout and found["source"] == {"kind": "experiments", "name": "sweep"}
    assert client.get("/api/slurm/collections/experiments/nope/data").status_code == 404
    assert client.get("/api/slurm/collections/clusters/alpha/data").status_code == 404

    bad = {"panels": [{"kind": "compare", "metrics": [{"event": "train", "field": "loss", "stat": "p42"}]}]}
    assert (
        client.post("/api/slurm/overview/layouts", json={"scope": "groups", "key": "g", "layout": bad}).status_code
        == 400
    )

    # conditional formatting of a metric: a color scale and threshold rules
    rules = [{"op": ">", "value": 2.5, "color": "bad"}, {"op": "<=", "value": 0, "color": "warn"}]
    formatted = {"event": "train", "field": "loss", "stat": "min", "scale": "lower", "rules": rules}
    layout = {"panels": [{"kind": "compare", "metrics": [formatted]}]}
    reply = client.post("/api/slurm/overview/layouts", json={"scope": "groups", "key": "g", "layout": layout})
    assert reply.status_code == 200, reply.text
    for wrong in (
        {"scale": "up"},
        {"rules": [{"op": "~", "value": 1, "color": "bad"}]},
        {"rules": [{"op": ">", "value": "1", "color": "bad"}]},
        {"rules": [{"op": ">", "value": 1, "color": "purple"}]},
    ):
        bad = {"panels": [{"kind": "compare", "metrics": [{**formatted, **wrong}]}]}
        reply = client.post("/api/slurm/overview/layouts", json={"scope": "groups", "key": "g", "layout": bad})
        assert reply.status_code == 400, wrong


def test_a_project_overview_layout_is_saved_in_its_repository(tmp_path):
    bujang = make_bujang(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    bujang.projects.register("myrepo", str(repo))
    job = _collection_job(bujang, "train_aaaaaaaa", None, "0.1", [1.0])
    (job / "meta" / "project.txt").write_text("myrepo")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    client = _client(bujang)

    layout = {"panels": [{"kind": "chart", "event": "train", "x": "step", "y": "loss", "color": "args.LR"}]}
    assert client.post(
        "/api/slurm/overview/layouts", json={"scope": "projects", "key": "myrepo", "layout": layout}
    ).json()["success"]
    path = repo / "bujang" / "layouts" / "overview.yaml"
    assert yaml.safe_load(path.read_text()) == layout
    found = client.get("/api/slurm/collections/projects/myrepo/overview/layout").json()
    assert found["layout"] == layout and found["source"] == {"kind": "projects", "name": "myrepo"}
    assert not any(row["scope"] == "projects" for row in bujang.state.overview_layouts()), "not in state.db"

    client.post("/api/slurm/overview/layouts", json={"scope": "projects", "key": "myrepo", "layout": None})
    assert not path.exists()
    assert (
        client.post(
            "/api/slurm/overview/layouts", json={"scope": "projects", "key": "nope", "layout": layout}
        ).status_code
        == 404
    )


#
# The Markdown note of a collection: what the investigation is for, kept as a file
#
def test_collection_notes_are_markdown_files(tmp_path):
    bujang = make_bujang(tmp_path)
    _collection_job(bujang, "train_aaaaaaaa", "sweep", "0.1", [3.0, 2.0])
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    client = _client(bujang)

    base = "/api/slurm/collections/experiments/sweep/notes"
    empty = client.get(base).json()
    assert empty["markdown"] is None and empty["path"] is None, "no note yet"

    text = "# Why\n\nArm `b` is the control.\n"
    reply = client.post(base, json={"markdown": text})
    assert reply.status_code == 200, reply.text
    path = Path(reply.json()["path"])
    assert path.read_text(encoding="utf-8") == text, "a file on disk, not a row"
    assert path.name == "sweep.md" and path.parent.name == "experiments", "findable by its key"

    found = client.get(base).json()
    assert found["markdown"] == text and found["updated"] is not None

    # blank removes it, and an unrelated collection keeps its own
    assert client.post("/api/slurm/collections/groups/g/notes", json={"markdown": "other"}).status_code == 200
    assert client.post(base, json={"markdown": "   "}).json()["removed"]
    assert not path.exists()
    assert client.get("/api/slurm/collections/groups/g/notes").json()["markdown"] == "other"

    assert client.post(base, json={"markdown": 42}).status_code == 400
    assert client.post(base, json={"markdown": "x" * (300 * 1024)}).status_code == 400
    assert client.get("/api/slurm/collections/clusters/alpha/notes").status_code == 400


def test_a_project_note_is_saved_in_its_repository(tmp_path):
    bujang = make_bujang(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    bujang.projects.register("myrepo", str(repo))
    job = _collection_job(bujang, "train_aaaaaaaa", None, "0.1", [1.0])
    (job / "meta" / "project.txt").write_text("myrepo")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    client = _client(bujang)

    base = "/api/slurm/collections/projects/myrepo/notes"
    assert client.post(base, json={"markdown": "# myrepo\n"}).json()["success"]
    path = repo / "bujang" / "notes.md"
    assert path.read_text(encoding="utf-8") == "# myrepo\n", "versioned with the code it describes"
    assert client.get(base).json()["markdown"] == "# myrepo\n"

    client.post(base, json={"markdown": None})
    assert not path.exists()
    assert client.get("/api/slurm/collections/projects/nope/notes").status_code == 404


def test_a_note_key_that_is_not_a_file_name(tmp_path):
    from bujang.server import notes

    assert notes.file_name("rot2d_toys") == "rot2d_toys.md"
    assert (
        notes.file_name("lr 1e-4/warmup")
        == "lr-1e-4-warmup-" + __import__("hashlib").sha1(b"lr 1e-4/warmup").hexdigest()[:8] + ".md"
    )
    # two keys that slug the same keep separate files
    assert notes.file_name("a/b") != notes.file_name("a b")


def test_a_text_panel_carries_markdown():
    """`text` panels are how a layout explains itself: prose between the charts."""
    md = "## What this shows\n\nArm `b` is the control. Chance is 90 deg.\n"
    layout = {"panels": [{"kind": "text", "title": "Read me first", "text": md}, CHART]}
    assert overview.validate(layout) == layout

    for bad in ({}, {"text": ""}, {"text": "   "}, {"text": 42}):
        with pytest.raises(ValueError, match="text must be"):
            overview.validate({"panels": [{"kind": "text", **bad}]})
    with pytest.raises(ValueError, match="at most"):
        overview.validate({"panels": [{"kind": "text", "text": "x" * (overview.MAX_TEXT + 1)}]})
    with pytest.raises(ValueError, match="unknown keys"):
        overview.validate({"panels": [{"kind": "text", "text": "hi", "event": "train"}]})
    # inside a column too, where a report puts a caption next to its chart
    assert overview.validate({"panels": [{"kind": "columns", "columns": [[{"kind": "text", "text": "hi"}], [CHART]]}]})


def test_a_collection_layout_refuses_job_only_panels():
    """A collection serves no artifact, file, log or health endpoint: those panels would 404."""
    for kind in overview.JOB_ONLY_KINDS:
        layout = {"panels": [{"kind": kind, "title": "nope"}]}
        # fine on a job's page
        overview.validate(layout)
        # refused for an experiment / group / project / dashboard
        with pytest.raises(ValueError, match="expected an object with kind"):
            overview.validate(layout, collection=True)


def test_a_collection_layout_refuses_job_only_panels_inside_a_column():
    """The restriction has to reach into `columns`, or it is trivially sidestepped."""
    layout = {"panels": [{"kind": "columns", "columns": [[{"kind": "artifacts", "title": "nope"}]]}]}
    overview.validate(layout)
    with pytest.raises(ValueError, match="column 0"):
        overview.validate(layout, collection=True)


def test_a_collection_layout_keeps_the_kinds_it_can_serve():
    """chart, compare, stats, section and text all read /data/rows or nothing at all."""
    layout = {
        "panels": [
            {"kind": "text", "text": "prose"},
            {"kind": "section", "title": "a section"},
            {"kind": "chart", "event": "result", "x": "step", "y": "loss"},
            {"kind": "compare", "metrics": [{"event": "result", "field": "mean", "stat": "min"}]},
            {"kind": "columns", "columns": [[{"kind": "text", "text": "in a column"}]]},
        ]
    }
    assert overview.validate(layout, collection=True) == layout


def test_collection_rows_are_cached(tmp_path):
    bujang = make_bujang(tmp_path)
    job = _collection_job(bujang, "train_aaaaaaaa", "sweep", "0.1", [3.0, 2.0])
    _collection_job(bujang, "train_bbbbbbbb", "sweep", "0.01", [3.0, 1.0, 0.5])
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    client = _client(bujang)
    url, params = "/api/slurm/collections/experiments/sweep/data/rows", {"event": "train", "fields": "step,loss"}

    first = client.get(url, params=params)
    assert first.headers["x-bujang-cache"] == "miss" and len(first.json()) == 5
    entries = bujang.plot_cache.entries()
    assert len(entries) == 1 and entries[0][1]["value"] == "sweep"
    assert os.path.dirname(bujang.plot_cache.rows_path(entries[0][0])).endswith(os.path.join(".cache", "dashboard"))
    again = client.get(url, params=params)
    assert again.headers["x-bujang-cache"] == "hit" and again.json() == first.json()

    # a sync changed a file: the old rows at once, the new ones built in the background
    data = job / "output" / "data.jsonl"
    data.write_text(data.read_text() + _lines({"time": 9, "type": "train", "data": {"step": 2, "loss": 1.5}}))
    os.utime(data, ns=(time.time_ns() + 10**9,) * 2)
    bujang._collection_inputs_memo.clear()
    stale = client.get(url, params=params)
    assert stale.headers["x-bujang-cache"] == "stale" and len(stale.json()) == 5
    for _ in range(100):
        if not bujang.plot_cache.busy(entries[0][0]):
            break
        time.sleep(0.05)
    bujang._collection_inputs_memo.clear()
    fresh = client.get(url, params=params)
    assert fresh.headers["x-bujang-cache"] == "hit" and len(fresh.json()) == 6

    # the periodic task rebuilds a stale entry before a page asks for it
    data.write_text(data.read_text() + _lines({"time": 10, "type": "train", "data": {"step": 3, "loss": 1.0}}))
    os.utime(data, ns=(time.time_ns() + 2 * 10**9,) * 2)
    task = types.SimpleNamespace(discard=False)
    assert bujang._periodic_plot_cache(task, False) == {"rebuilt": 1, "removed": 0}
    bujang._collection_inputs_memo.clear()
    warm = client.get(url, params=params)
    assert warm.headers["x-bujang-cache"] == "hit" and len(warm.json()) == 7
    assert bujang._periodic_plot_cache(task, False) == {"rebuilt": 0, "removed": 0} and task.discard

    # not used for dashboard_cache_days: removed
    assert bujang.plot_cache.prune(0, now=time.time() + 1) == 1 and not bujang.plot_cache.entries()

    bujang.config.dashboard_cache = False
    off = client.get(url, params=params)
    assert "x-bujang-cache" not in off.headers and len(off.json()) == 7
