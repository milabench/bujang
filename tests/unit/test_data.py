"""Data files of the artifact folders: GET /jobs/<jr>/data (files + schema) and /jobs/<jr>/data/rows."""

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
from bujang.instrumentation import reader as D


def _lines(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def _job(bujang, name="bench_a1") -> Path:
    job = Path(bujang.jobs_folder) / name
    (job / "meta").mkdir(parents=True)
    run = job / "output" / "run.1"
    run.mkdir(parents=True)
    (run / "net.0.jsonl").write_text(
        _lines(
            {"type": "config", "data": {"name": "net"}},
            {"type": "line", "data": "hello\n"},
            {"type": "data", "data": {"test": "a", "rate": 1.5, "gpudata": {"0": {"memory": [1, 8], "power": 200}}}},
            {"type": "data", "data": {"test": "b", "rate": 3.0}},
        )
        + "not json\n"
    )
    (job / "output" / "metrics.jsonl").write_text(_lines({"step": 1, "loss": 2.0}, {"step": 2, "loss": 1.0}))
    (job / "output" / "notes.txt").write_text("x")
    (job / "log.jsonl").write_text(_lines({"secret": 1}))  # not an artifact folder
    os.symlink("../log.jsonl", job / "output" / "leak.jsonl")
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
    assert sorted(files) == ["output/metrics.jsonl", "output/run.1/net.0.jsonl"]

    net = files["output/run.1/net.0.jsonl"]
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
    query = "files=output/run.1/*&event=data&fields=rate,gpudata.0.power"
    rows = _json(http.get(f"/api/slurm/jobs/bench_a1/data/rows?{query}"))
    assert rows == [
        {
            "rate": 1.5,
            "gpudata": {"0": {"power": 200}},
            "type": "data",
            "_file": "output/run.1/net.0.jsonl",
            "_name": "net.0",
        },
        {"rate": 3.0, "type": "data", "_file": "output/run.1/net.0.jsonl", "_name": "net.0"},
    ]
    # the rows without the required field are skipped, they do not count in the limit
    rows = _json(
        http.get(
            "/api/slurm/jobs/bench_a1/data/rows?files=output/run.1/*&event=data&fields=rate&require=gpudata.0.power&limit=1"
        )
    )
    assert [r["rate"] for r in rows] == [1.5]
    # the latest rows by default, the first ones with order=first
    rows = _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=output/metrics.jsonl&limit=1"))
    assert rows == [{"step": 2, "loss": 1.0, "_file": "output/metrics.jsonl", "_name": "metrics"}]
    rows = _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=output/metrics.jsonl&limit=1&order=first"))
    assert rows == [{"step": 1, "loss": 2.0, "_file": "output/metrics.jsonl", "_name": "metrics"}]


def test_data_rows_only_artifact_folders(http):
    # the files outside the artifact folders and the links out of them are never read
    assert _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=log.jsonl")) == []
    assert _json(http.get("/api/slurm/jobs/bench_a1/data/rows?files=output/leak.jsonl")) == []
    assert http.get("/api/slurm/jobs/bench_a1/data/rows?limit=x").status_code == 400


def test_schema_cache(tmp_path):
    path = tmp_path / "a.jsonl"
    path.write_text(_lines({"x": 1}))
    cache = D.SchemaCache()
    first = cache.get(str(path))
    assert cache.get(str(path)) is first
    path.write_text(_lines({"x": 1}, {"x": 2, "y": "z"}))
    os.utime(path, ns=(1, 2))
    second = cache.get(str(path))
    assert second["rows"] == 2 and second is not first


def test_bujang_logs_lines(tmp_path):
    """The lines of bujang.instrumentation: grouped by type, data spread next to time / level / logger"""
    import logging

    from bujang.instrumentation import JsonlWriter

    # a logging record and events in one file
    path = tmp_path / "log.jsonl"
    log = logging.getLogger("bujang.test_jsonldata")
    with JsonlWriter(path) as writer:
        writer.attach_logging(log, propagate=False)
        log.info("starting")
        writer.event("train", epoch=1, loss=0.5)
        writer.event("train", {"epoch": 2, "loss": float("nan")})

    schema = D.scan(str(path))
    assert {e["event"]: e["count"] for e in schema["events"]} == {"log": 1, "train": 2}
    train = next(e for e in schema["events"] if e["event"] == "train")
    fields = {f["name"]: f for f in train["fields"]}
    assert fields["epoch"]["min"] == 1 and fields["epoch"]["max"] == 2 and fields["time"]["type"] == "number"
    assert fields["loss"]["type"] == "mixed", "nan is written as a string"

    rows = D.rows([("output/log.jsonl", str(path))], events="train", fields="epoch,loss")
    assert rows[0] == {"epoch": 1, "loss": 0.5, "type": "train", "_file": "output/log.jsonl", "_name": "log"}
    [row] = D.rows([("output/log.jsonl", str(path))], events="log")
    assert row["message"] == "starting" and row["level"] == "info" and "data" not in row


def test_unwrap_shapes():
    assert D.unwrap([1]) is None
    assert D.unwrap({"x": 1}) == ("", {"x": 1})
    assert D.unwrap({"type": "gpu", "time": 1.5, "data": {"util": 0.9}}) == (
        "gpu",
        {"type": "gpu", "time": 1.5, "util": 0.9},
    )
    # a data that is not an object; `event` is a field like the others, not the type
    assert D.unwrap({"type": "line", "data": "hello"}) == ("line", {"type": "line", "value": "hello"})
    assert D.unwrap({"event": "line", "data": "hello"}) == ("", {"event": "line", "value": "hello"})


def test_rows_latest_over_the_files(tmp_path):
    a, b = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    a.write_text(_lines(*[{"time": t, "type": "x", "data": {"v": t}} for t in (1, 3, 5)]))
    b.write_text(_lines(*[{"time": t, "type": "x", "data": {"v": t}} for t in (2, 4, 6)]))
    files = [("a.jsonl", str(a)), ("b.jsonl", str(b))]
    assert [r["v"] for r in D.rows(files, limit=3)] == [1, 3, 5]
    # the 3 latest times, in the order of the files
    assert [r["v"] for r in D.rows(files, limit=3, latest=True)] == [5, 4, 6]
    assert [r["v"] for r in D.rows(files, limit=10, latest=True)] == [1, 3, 5, 2, 4, 6]
    assert [r["v"] for r in D.rows(files, limit=2, latest=True, events="x", require="v")] == [5, 6]


def test_live_data_follows_the_file(tmp_path):
    from bujang.instrumentation.reader.live import LiveData

    path = tmp_path / "data.jsonl"
    path.write_text(
        _lines({"time": 1, "type": "train", "data": {"loss": 2.0}}, {"type": "log", "level": "info", "message": "m"})
    )
    live = LiveData()
    assert live.schema(str(path), D.JSONL) == D.scan(str(path))
    files = [("data.jsonl", str(path))]
    first = D.rows(files, read=live.read)
    assert first == D.rows(files) and "_file" not in next(iter(live.read(str(path), D.JSONL)))[1]
    # a sync adds lines, the last one cut in half
    with open(path, "a") as fp:
        fp.write(_lines({"time": 2, "type": "train", "data": {"loss": 1.0, "acc": 0.5}}) + '{"time": 3, "ty')
    assert live.schema(str(path), D.JSONL) == D.scan(str(path))
    assert [r.get("loss") for r in D.rows(files, read=live.read, events="train")] == [2.0, 1.0]
    # the job restarted: the file rewritten
    path.write_text(_lines({"time": 9, "type": "train", "data": {"loss": 5.0}}))
    assert live.schema(str(path), D.JSONL)["rows"] == 1
    assert [r["loss"] for r in D.rows(files, read=live.read)] == [5.0]


def test_live_data_limits(tmp_path):
    from bujang.instrumentation.reader.live import LiveData, tails

    big, small = tmp_path / "big.jsonl", tmp_path / "small.jsonl"
    big.write_text(_lines(*[{"time": t, "type": "x", "data": {"v": t}} for t in range(10)]))
    small.write_text(_lines({"time": 0, "type": "x", "data": {"v": 0}}))
    live = LiveData(max_rows=12, max_file_rows=4)
    # the last 4 rows in memory; the first rows asked: the file is read again
    assert [row["v"] for _, row in live.read(str(big), D.JSONL, complete=False)] == [6, 7, 8, 9]
    assert len(list(live.read(str(big), D.JSONL))) == 10
    assert live.schema(str(big), D.JSONL)["rows"] == 10
    live.max_rows = 4
    live.read(str(small), D.JSONL)
    # over the budget: the least recently read file is dropped
    assert list(live.files) == [str(small.resolve())]
    assert tails(D.JSONL) and not tails(D.CsvProcessor())


@pytest.mark.parametrize("tail", [False, True])
def test_data_routes_with_the_tail_reader(tmp_path, tail):
    bujang = make_bujang(tmp_path, data_tail_reader=tail)
    job = _job(bujang)
    metrics = job / "output" / "metrics.jsonl"
    schema = bujang.data_list("bench_a1")
    assert {f["path"]: f["rows"] for f in schema["files"]}["output/metrics.jsonl"] == 2
    assert (bujang.live_data() is not None) is tail
    with open(metrics, "a") as fp:
        fp.write(_lines(*[{"step": s, "loss": 1 / s} for s in range(3, 10)]))
    assert {f["path"]: f["rows"] for f in bujang.data_list("bench_a1")["files"]}["output/metrics.jsonl"] == 9
    # the latest rows by default, the first ones when asked
    rows = bujang.data_rows("bench_a1", files="output/metrics.jsonl", limit="3")
    assert [r["step"] for r in rows] == [7, 8, 9]
    rows = bujang.data_rows("bench_a1", files="output/metrics.jsonl", limit="3", order="first")
    assert [r["step"] for r in rows] == [1, 2, 3]
    assert bujang.data_rows("bench_a1", order="sideways")[1] == 400
    bujang.config.data_rows_latest = False
    assert [r["step"] for r in bujang.data_rows("bench_a1", files="output/metrics.jsonl", limit="2")] == [1, 2]
    # turned off at run time
    bujang.config.data_tail_reader = False
    assert bujang.live_data() is None
