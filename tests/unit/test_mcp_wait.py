"""wait_for_jobs / `bujang wait` and job_logs grep over the whole log (MCP tools, routes in process)"""

from __future__ import annotations

import asyncio
import json

import pytest
from conftest import make_bujang

pytest.importorskip("mcp")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from bujang import mcp_server as m  # noqa: E402
from bujang.fastapi import create_router  # noqa: E402


@pytest.fixture
def bujang(tmp_path, monkeypatch):
    b = make_bujang(tmp_path)
    api = FastAPI()
    api.include_router(create_router(b))
    monkeypatch.setattr(m, "_app", None)
    monkeypatch.setattr(m, "_client", TestClient(api))
    monkeypatch.setattr(m, "API", "/api/slurm")
    return b


@pytest.fixture
def states(monkeypatch):
    """Fake job states: each poll pops the next state of a job (the last one stays)"""
    timeline: dict[str, list] = {}
    polls = []

    monkeypatch.setattr(m, "_where", lambda jr, tool: {"cluster": "alpha", "executor": "slurm"})

    def state(jr, where, tool):
        polls.append(jr)
        seq = timeline[jr]
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(m, "_state", state)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    timeline["polls"] = polls
    return timeline


def test_wait_any_and_all(states):
    states.update(a=["RUNNING", "RUNNING", "COMPLETED"], b=["PENDING", "FAILED"])
    result = m.wait_jobs(["a", "b"], until="any")
    assert result["done"] == ["b"] and result["states"] == {"a": "RUNNING", "b": "FAILED"}
    assert not result["timed_out"]

    states.update(a=["RUNNING", "COMPLETED"], b=["FAILED"])
    result = m.wait_jobs(["a", "b", "a"], until="all")
    assert sorted(result["done"]) == ["a", "b"] and not result["timed_out"]


def test_wait_timeout_gives_background_command(states, monkeypatch):
    states.update(a=["RUNNING"])
    assert m.wait_jobs(["a"], timeout_s=0)["timed_out"]

    monkeypatch.setattr(m, "WAIT_MAX", 0)
    monkeypatch.setattr(m, "BASE_URL", "http://127.0.0.1:8765")
    result = asyncio.run(m.wait_for_jobs(["a"], until="all"))
    assert result["timed_out"] and result["states"] == {"a": "RUNNING"}
    assert result["background"] == "bujang wait a --all --url http://127.0.0.1:8765"

    single = asyncio.run(m.wait_for_job("a"))
    assert single["state"] == "RUNNING" and single["timed_out"] and "bujang wait a" in single["background"]


def test_wait_needs_ids():
    with pytest.raises(m.AgentToolError):
        m.wait_jobs([" "])


def test_wait_command_line(states, capsys):
    from bujang.cli import main

    states.update(a=["RUNNING", "COMPLETED"])
    assert main(["wait", "a", "--url", "http://127.0.0.1:1"]) == 0
    assert json.loads(capsys.readouterr().out)["done"] == ["a"]

    states.update(a=["RUNNING"])
    assert main(["wait", "a", "--timeout", "0"]) == 1


def test_wait_command_unreachable(monkeypatch, capsys):
    from bujang.cli import main

    monkeypatch.setattr(m, "_app", None)
    monkeypatch.setattr(m, "_client", None)
    monkeypatch.setattr(m, "BASE_URL", m.BASE_URL)
    assert main(["wait", "a", "--url", "http://127.0.0.1:1"]) == 2
    assert "unreachable" in json.loads(capsys.readouterr().out)["error"]


def test_grep_whole_log(bujang, tmp_path):
    folder = tmp_path / "cache" / "jobs" / "job_a"
    folder.mkdir(parents=True)
    lines = ["RESULT first run"] + [f"noise {i} " + "x" * 100 for i in range(5000)] + ["RESULT second run"]
    (folder / "log.stdout").write_text("\n".join(lines) + "\n")

    out = m.job_logs("job_a", grep="^RESULT")
    # the first match is ~500 kB before the end: found, numbered from the start
    assert out["matches"] == 2
    assert out["data"] == "1: RESULT first run\n5002: RESULT second run"
    assert m.job_logs("job_a", grep="^RESULT", tail_lines=1)["data"] == "5002: RESULT second run"
    assert m.job_logs("job_a", grep="^RESULT", tail_lines=1, from_start=True)["data"] == "1: RESULT first run"

    # a range: only the matches in it
    assert m.job_logs("job_a", grep="^RESULT", offset=0, max_bytes=1000)["matches"] == 1


def test_job_data(bujang, tmp_path):
    folder = tmp_path / "cache" / "jobs" / "job_a" / "output"
    folder.mkdir(parents=True)
    rows = [{"type": "result", "name": f"b{i}", "rate": i * 1.5, "mem": {"peak": 100 + i}} for i in range(5)]
    rows.append({"type": "start", "name": "b0"})
    (folder / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    found = m.job_data("job_a")
    [file] = found["files"]
    assert file["path"] == "output/results.jsonl"
    assert {e["event"] for e in file["events"]} >= {"result"}

    out = m.job_data("job_a", event="result", fields="name,rate,mem.peak", limit=3)
    assert out["count"] == 3 and out["truncated"] and [r["name"] for r in out["rows"]] == ["b2", "b3", "b4"]
    out = m.job_data("job_a", event="result", fields="name,rate,mem.peak", limit=3, order="first")
    assert out["count"] == 3 and out["truncated"]
    assert out["rows"][1]["name"] == "b1" and out["rows"][1]["rate"] == 1.5
    assert out["rows"][1]["mem"] == {"peak": 101} and out["rows"][1]["_file"] == "output/results.jsonl"

    assert not m.job_data("job_a", event="result")["truncated"]
