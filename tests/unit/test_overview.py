"""The layout of the Overview tab: validation, the built-in layout, the order of its sources, the routes."""

from __future__ import annotations

import json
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
        ({"panels": [{"kind": "table"}]}, "kind logs or chart or artifacts or files or stats or columns"),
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
            "kind logs or chart or artifacts or files or stats",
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


def _default(*files):
    layout = overview.default_layout({"files": [{"events": list(events)} for events in files]})
    *panels, last = overview.validate(layout)["panels"]
    assert last == {"kind": "columns", "columns": [[LOG_VIEW], [FILES]]}  # always at the end
    return [*panels, LOG_VIEW]


LOG_VIEW = {"kind": "logs", "title": "Logs"}
FILES = {"kind": "files", "title": "Files"}


def test_default_layout():
    """Losses | throughput, the log view under them"""
    columns, logs = _default(
        [_event("log", role="log", count=100)],
        [
            _event("progress", "epoch", "step", "samples", count=500),
            _event("train", "epoch", "step", "loss", "lr"),
            _event("epoch", "epoch", "seconds", "samples_per_second"),
            _event("test", "epoch", "loss", "accuracy"),
        ],
    )
    assert logs == LOG_VIEW and columns["kind"] == "columns"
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
    bar, loss, logs = _default([progress, _event("train", "step", "loss")])
    assert (bar["title"], bar["event"], bar["spec"]["height"]) == ("Progress", "progress", 60)
    assert loss["title"] == "Loss" and logs == LOG_VIEW


def test_default_layout_of_an_instrumented_job():
    instruments = [
        _event("gpu", "sampled", "device", "load", "power", "memory_used", "memory_total", count=240),
        _event("rate", "batch", "batch_size", "elapsed", "start", "end", count=2000),
        _event("span", "start", "end", "seconds", "name", role="other", count=4000),
    ]
    train = [_event("train", "step", "loss"), _event("epoch", "epoch", "samples_per_second")]
    panels = _default([*instruments, *train])
    assert [p.get("title") or [c[0]["title"] for c in p["columns"]] for p in panels] == [
        ["Loss", "Throughput"],
        ["GPU", "GPU memory"],
        ["Gantt", "Where the time goes"],
        "Logs",
    ]
    assert panels[2]["widths"] == [2, 1]
    # spans without name: the Gantt chart on the whole width
    [gantt, _] = _default([_event("span", "start", "seconds", role="other")])
    assert gantt["title"] == "Gantt"
    for [chart] in panels[1]["columns"]:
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
    loss, _ = _default([_event("train", "epoch", "step", "loss")], [_event("val", "epoch", "loss")])
    assert loss["spec"]["transform"][0]["groupby"] == ["epoch"]
    # a validation loss that cannot be placed on the steps
    loss, _ = _default([_event("train", "step", "loss"), _event("eval", "loss")])
    assert loss["event"] == "train" and len(loss["spec"]["layer"]) == 1
    # neither: a chart per plotted event
    data = [_event("gpu", "power"), _event("bench", "rate", count=30), _event("line", role="other")]
    assert _default(data) == [
        {"kind": "chart", "title": "bench", "event": "bench"},
        {"kind": "chart", "title": "gpu", "event": "gpu"},
        LOG_VIEW,
    ]
    assert _default() == [LOG_VIEW]


def test_layout_files(http, monkeypatch, caplog, tmp_path):
    bujang, client = http
    _job(bujang, template="mila/mnist.sh")

    def found():
        reply = _json(client.get("/api/slurm/jobs/mnist_0123abcd/overview/layout"))
        return reply["source"], reply["layout"]["panels"], reply["blocks"]

    # the charts to add: the ones whose spec needs no field of the job, or has it
    assert [b["title"] for b in found()[2]] == ["Progress", "Loss", "GPU", "GPU memory", "Gantt"]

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
    # train and test loss (no samples per second), then the log view
    assert [p["kind"] for p in found["layout"]["panels"]] == ["chart", "columns"]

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
