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
    for bad, message in [
        ([], "expected"),
        ({"panels": [{"kind": "table"}]}, "kind logs or chart"),
        ({"panels": [{**CHART, "colour": "x"}]}, "unknown keys ['colour']"),
        ({"panels": [{**CHART, "x": 3}]}, "x must be a string"),
        ({"panels": [{**CHART, "spec": "bar"}]}, "Vega-Lite object"),
        ({"panels": [{"kind": "logs", "levels": "error"}]}, "list of strings"),
        ({"panels": [], "title": "x"}, "unknown keys"),
        ("{not json", "not JSON"),
    ]:
        with pytest.raises(ValueError, match=message.replace("[", r"\[").replace("]", r"\]")):
            overview.validate(bad)


def test_default_layout():
    data = {
        "files": [
            {"events": [{"event": "log", "role": "log", "count": 1}]},
            {
                "events": [
                    {"event": "train", "role": "metric", "count": 10},
                    {"event": "test", "role": "metric", "count": 2},
                    {"event": "line", "role": "other", "count": 50},
                ]
            },
            {"events": [{"event": "train", "role": "metric", "count": 5}]},
        ]
    }
    assert overview.default_layout(data) == {
        "panels": [
            {"kind": "logs", "title": "Logs"},
            {"kind": "chart", "title": "train", "event": "train"},
            {"kind": "chart", "title": "test", "event": "test"},
        ]
    }
    assert overview.default_layout({"files": []}) == {"panels": []}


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
    assert [p["kind"] for p in found["layout"]["panels"]] == ["logs", "chart", "chart"]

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
