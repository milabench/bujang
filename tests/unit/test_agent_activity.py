"""Activity log and job tags of the agents (MCP server), through the Flask adapter."""

import json
import time

import pytest
from conftest import make_bujang
from flask import Flask

from bujang.flask import register_flask

AGENT = {"X-Agent-Session": "s1", "X-Agent-Name": "claude", "X-Agent-Tool": "submit_job"}


@pytest.fixture
def setup(tmp_path):
    bujang = make_bujang(tmp_path)
    app = Flask(__name__)
    register_flask(app, bujang)
    return bujang, app.test_client()


def _submit(client, headers=None, **body):
    return client.post(
        "/api/slurm/submit", json={"cluster": "alpha", "script": "echo hi", **body}, headers=headers or {}
    )


def test_person_requests_are_not_logged(setup):
    bujang, client = setup
    r = _submit(client)
    assert r.status_code == 200
    assert bujang.agent.read_events() == []
    assert json.loads(r.data)["jr_job_id"]


def test_submit_is_logged_and_tagged(setup):
    bujang, client = setup
    headers = {**AGENT, "X-Agent-Reason": "baseline%20run%20on%20h100"}
    r = _submit(client, headers)
    jr = r.get_json()["jr_job_id"]

    [event] = bujang.agent.read_events()
    assert event["kind"] == "call" and event["write"] and event["ok"]
    assert event["reason"] == "baseline run on h100"
    assert event["request"]["script"] == "echo hi"
    assert event["result"]["jr_job_id"] == jr

    tag = json.loads(open(f"{bujang.job_dir(jr)}/meta/agent.json").read())
    assert tag["session"] == "s1" and tag["job_id"] == "4242" and tag["reason"] == "baseline run on h100"


def test_logs_are_summarized_not_stored(setup, tmp_path):
    bujang, client = setup
    (tmp_path / "cache" / "jobs" / "job_a").mkdir(parents=True)
    (tmp_path / "cache" / "jobs" / "job_a" / "log.stdout").write_text("x" * 50)
    client.get("/api/slurm/jobs/job_a/stdout/0/50", headers={**AGENT, "X-Agent-Tool": "job_logs"})
    [event] = bujang.agent.read_events()
    assert not event["write"]
    assert event["result"] == {"size": 50, "status": "rsynced", "bytes": 50}


def test_notes_sessions_and_jobs(setup):
    bujang, client = setup
    client.post("/api/slurm/agent/note", json={"message": "plan: sweep bs", "level": "plan"}, headers=AGENT)
    jr = _submit(client, {**AGENT, "X-Agent-Reason": "sweep"}).get_json()["jr_job_id"]
    client.post("/api/slurm/submit", json={}, headers={**AGENT, "X-Agent-Reason": "sweep"})  # 400
    client.get("/api/slurm/clusters", headers=AGENT)

    writes = client.get("/api/slurm/agent/activity?writes=1").get_json()
    assert [e["kind"] for e in writes] == ["note", "call", "call"]

    [session] = client.get("/api/slurm/agent/sessions").get_json()
    assert session["calls"] == 3 and session["writes"] == 2 and session["errors"] == 1 and session["notes"] == 1
    assert session["jobs"] == [{"jr_job_id": jr, "job_id": "4242"}]
    assert session["last_note"] == "plan: sweep bs"

    jobs = client.get("/api/slurm/agent/jobs").get_json()
    assert [(j["jr_job_id"], j["job_id"]) for j in jobs] == [(jr, "4242")]

    # the agent routes do not log themselves as calls
    assert all(e["kind"] == "note" or "/agent/" not in e["path"] for e in bujang.agent.read_events())


def test_secrets_are_not_logged(setup):
    bujang, client = setup
    client.post("/api/slurm/secrets/set", json={"key": "K", "value": "secret"}, headers=AGENT)
    assert bujang.agent.read_events() == []


def test_note_requires_message(setup):
    _, client = setup
    assert client.post("/api/slurm/agent/note", json={}, headers=AGENT).status_code == 400


def test_activity_since(setup):
    bujang, client = setup
    client.post("/api/slurm/agent/note", json={"message": "one"}, headers=AGENT)
    [first] = bujang.agent.read_events()
    client.post("/api/slurm/agent/note", json={"message": "two"}, headers=AGENT)
    after = client.get(f"/api/slurm/agent/activity?since={first['ts']}").get_json()
    assert [e["message"] for e in after] == ["two"]


def test_pipeline_run_and_its_steps_are_tagged(setup):
    bujang, client = setup
    headers = {**AGENT, "X-Agent-Tool": "run_pipeline", "X-Agent-Reason": "sweep"}
    definition = {
        "type": "pipeline",
        "name": "simple",
        "definition": {"type": "job", "script": "run.sh", "profile": "one-gpu"},
    }
    r = client.post("/api/slurm/pipeline/run", json={"definition": definition}, headers=headers)
    run_id = r.get_json()["run_id"]
    deadline = time.time() + 10
    while bujang._pipeline_submissions[run_id]["status"] == "submitting" and time.time() < deadline:
        time.sleep(0.05)
    assert bujang._pipeline_submissions[run_id]["status"] == "submitted"

    [run] = bujang.pipeline_runs()
    assert run["agent"]["agent"] == "claude" and run["agent"]["reason"] == "sweep"
    status = client.get(f"/api/slurm/pipeline/runs/{run_id}").get_json()
    assert status["agent"]["session"] == "s1"

    with open(f"{bujang.run_folder(run_id)}/pipeline.json") as fp:
        [step] = [json.load(fp)["definition"]]
    tag = json.loads(open(f"{bujang.job_dir(step['job_id'])}/meta/agent.json").read())
    assert tag["session"] == "s1" and tag["run_id"] == run_id
