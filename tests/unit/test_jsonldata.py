"""JSONL data of the artifact folders: GET /jobs/<jr>/data (files + schema) and /jobs/<jr>/data/rows."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import make_bujang
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from bujang.fastapi import create_router
from bujang.flask import register_flask
from bujang.server import jsonldata


def _lines(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def _job(bujang, name="bench_a1") -> Path:
    job = Path(bujang.jobs_folder) / name
    (job / "meta").mkdir(parents=True)
    run = job / "runs" / "run.1"
    run.mkdir(parents=True)
    (run / "net.0.data").write_text(
        _lines(
            {"event": "config", "data": {"name": "net"}},
            {"event": "line", "data": "hello\n"},
            {"event": "data", "data": {"test": "a", "rate": 1.5, "gpudata": {"0": {"memory": [1, 8], "power": 200}}}},
            {"event": "data", "data": {"test": "b", "rate": 3.0}},
        )
        + "not json\n"
    )
    (job / "output").mkdir()
    (job / "output" / "metrics.jsonl").write_text(_lines({"step": 1, "loss": 2.0}, {"step": 2, "loss": 1.0}))
    (job / "output" / "notes.txt").write_text("x")
    (job / "log.data").write_text(_lines({"secret": 1}))  # not an artifact folder
    os.symlink("../log.data", job / "output" / "leak.data")
    return job


@pytest.fixture(params=["fastapi", "flask"])
def http(request, tmp_path):
    bujang = make_bujang(tmp_path)
    _job(bujang)
    if request.param == "fastapi":
        app = FastAPI()
        app.include_router(create_router(bujang))
        return TestClient(app)
    app = Flask(__name__)
    register_flask(app, bujang)
    return app.test_client()


def _json(reply):
    return reply.json() if callable(getattr(reply, "json", None)) else reply.get_json()


def test_data_list(http):
    reply = _json(http.get("/api/slurm/jobs/bench_a1/data"))
    files = {f["path"]: f for f in reply["files"]}
    assert sorted(files) == ["output/metrics.jsonl", "runs/run.1/net.0.data"]

    net = files["runs/run.1/net.0.data"]
    assert net["rows"] == 4
    events = {e["event"]: e for e in net["events"]}
    assert {e: g["count"] for e, g in events.items()} == {"config": 1, "line": 1, "data": 2}
    fields = {f["name"]: f for f in events["data"]["fields"]}
    assert fields["rate"] == {"name": "rate", "type": "number", "count": 2, "min": 1.5, "max": 3.0}
    assert fields["test"]["values"] == ["a", "b"]
    assert fields["gpudata.0.memory.1"]["type"] == "number"
    assert fields["gpudata.0.power"]["count"] == 1

    metrics = files["output/metrics.jsonl"]
    assert [e["event"] for e in metrics["events"]] == [""]


def test_data_rows(http):
    rows = _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=runs/*&event=data&fields=rate,gpudata.0.power"))
    assert rows == [
        {
            "rate": 1.5,
            "gpudata": {"0": {"power": 200}},
            "type": "data",
            "_file": "runs/run.1/net.0.data",
            "_name": "net.0",
        },
        {"rate": 3.0, "type": "data", "_file": "runs/run.1/net.0.data", "_name": "net.0"},
    ]
    # the rows without the required field are skipped, they do not count in the limit
    rows = _json(
        http.get(
            "/api/slurm/jobs/bench_a1/data/rows?files=runs/*&event=data&fields=rate&require=gpudata.0.power&limit=1"
        )
    )
    assert [r["rate"] for r in rows] == [1.5]
    rows = _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=output/metrics.jsonl&limit=1"))
    assert rows == [{"step": 1, "loss": 2.0, "_file": "output/metrics.jsonl", "_name": "metrics"}]


def test_data_rows_only_artifact_folders(http):
    # the files outside the artifact folders and the links out of them are never read
    assert _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=log.data")) == []
    assert _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=output/leak.data")) == []
    assert http.get("/api/slurm/jobs/bench_a1/data/rows?limit=x").status_code == 400


def test_schema_cache(tmp_path):
    path = tmp_path / "a.jsonl"
    path.write_text(_lines({"x": 1}))
    cache = jsonldata.SchemaCache()
    first = cache.get(str(path))
    assert cache.get(str(path)) is first
    path.write_text(_lines({"x": 1}, {"x": 2, "y": "z"}))
    os.utime(path, ns=(1, 2))
    second = cache.get(str(path))
    assert second["rows"] == 2 and second is not first


def test_bujang_logs_lines(tmp_path):
    """The lines of bujang.instrumentation: grouped by type, data spread next to time / level / logger"""
    import logging

    from bujang.instrumentation import JsonlWriter, setup_jsonl

    # the two writers of bujang.logs in one file: a logging record and events
    path = tmp_path / "log.jsonl"
    log = logging.getLogger("bujang.test_jsonldata")
    handler = setup_jsonl(path, logger=log, propagate=False)
    try:
        log.info("starting")
    finally:
        log.removeHandler(handler)
        handler.close()
    with JsonlWriter(path) as writer:
        writer.event("train", epoch=1, loss=0.5)
        writer.event("train", {"epoch": 2, "loss": float("nan")})

    schema = jsonldata.scan(str(path))
    assert {e["event"]: e["count"] for e in schema["events"]} == {"log": 1, "train": 2}
    train = next(e for e in schema["events"] if e["event"] == "train")
    fields = {f["name"]: f for f in train["fields"]}
    assert fields["epoch"]["min"] == 1 and fields["epoch"]["max"] == 2 and fields["time"]["type"] == "number"
    assert fields["loss"]["type"] == "mixed", "nan is written as a string"

    rows = jsonldata.rows([("output/log.jsonl", str(path))], events="train", fields="epoch,loss")
    assert rows[0] == {"epoch": 1, "loss": 0.5, "type": "train", "_file": "output/log.jsonl", "_name": "log"}
    [row] = jsonldata.rows([("output/log.jsonl", str(path))], events="log")
    assert row["message"] == "starting" and row["level"] == "info" and "data" not in row


def test_unwrap_shapes():
    assert jsonldata.unwrap([1]) is None
    assert jsonldata.unwrap({"x": 1}) == ("", {"x": 1})
    assert jsonldata.unwrap({"type": "gpu", "time": 1.5, "data": {"util": 0.9}}) == (
        "gpu",
        {"type": "gpu", "time": 1.5, "util": 0.9},
    )
    # lines with an `event` and no `type` (files written before), a data that is not an object
    assert jsonldata.unwrap({"event": "line", "data": "hello"}) == ("line", {"type": "line", "value": "hello"})
