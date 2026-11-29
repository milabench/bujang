"""The FastAPI router and the Flask adapter answer the same calls with the same status and body."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest
from conftest import make_bujang
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Blueprint, Flask

from bujang.fastapi import create_router
from bujang.flask import register_flask
from bujang.server.routes import ROUTES

# values that depend on the time of the call
VOLATILE = {
    "ts",
    "id",
    "event",
    "started",
    "last",
    "creation_time",
    "last_modified",
    "last_accessed",
    "freshness",
    "created_time",
    "modified_time",
    "next_run_time",
    "submitted_at",
    "last_run_time",
    "duration_ms",
}

AGENT = {"X-Agent-Session": "s1", "X-Agent-Name": "claude", "X-Agent-Tool": "submit_job"}


def _strip(value):
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in VOLATILE}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


class Both:
    """The same Bujang setup behind Flask and FastAPI, in two folders"""

    def __init__(self, tmp_path):
        self.flask_base = tmp_path / "flask"
        self.fastapi_base = tmp_path / "fastapi"
        self.flask_base.mkdir()
        self.fastapi_base.mkdir()

        self.flask_bujang = make_bujang(self.flask_base)
        app = Flask(__name__)
        bp = Blueprint("dev", __name__)
        register_flask(bp, self.flask_bujang)
        app.register_blueprint(bp)
        self.flask = app.test_client()

        self.fastapi_bujang = make_bujang(self.fastapi_base)
        api = FastAPI()
        api.include_router(create_router(self.fastapi_bujang))
        self.fastapi = TestClient(api)

    def call(self, method, path, json_body=None, headers=None):
        kwargs = {"headers": headers or {}}
        if json_body is not None:
            kwargs["json"] = json_body
        f = self.flask.open(path, method=method, **kwargs)
        a = self.fastapi.request(method, path, **kwargs)

        f_body = f.get_data().decode().replace(str(self.flask_base), "<base>")
        a_body = a.content.decode().replace(str(self.fastapi_base), "<base>")

        assert f.status_code == a.status_code, (path, f_body, a_body)
        assert f.mimetype == a.headers["content-type"].split(";")[0]

        f_data, a_data = json.loads(f_body), json.loads(a_body)
        if _strip(f_data) == f_data:
            # nothing time dependent: byte for byte
            assert f_body == a_body, path
        else:
            assert _strip(f_data) == _strip(a_data), path
        return f.status_code, f_data


@pytest.fixture
def both(tmp_path, monkeypatch):
    counter = iter(range(1, 10_000))
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=next(counter)))
    return Both(tmp_path)


def _job_folder(bujang, name, cluster="alpha", info=None, acc=None, job_id=None, files=None):
    folder = Path(os.path.join(bujang.jobs_folder, name))
    meta = folder / "meta"
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "cluster.txt").write_text(cluster)
    if job_id:
        (meta / "job_id.txt").write_text(str(job_id))
    if info is not None:
        (meta / "info.json").write_text(json.dumps(info))
    if acc is not None:
        (meta / "acc.json").write_text(json.dumps(acc))
    for rel, text in (files or {}).items():
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _seed(both):
    for b in (both.flask_bujang, both.fastapi_bujang):
        _job_folder(
            b,
            "train_aaaa1111",
            info={"job_id": 101, "job_state": ["COMPLETED"], "comment": "jr_job_id=train_aaaa1111"},
            acc={"job_id": 101, "state": {"current": ["COMPLETED"]}, "comment": {"job": "jr_job_id=train_aaaa1111"}},
            job_id=101,
            files={
                "log.stdout": "hello stdout\n" * 10,
                "log.stderr": "oops\n",
                "script.sbatch": "#!/bin/bash\necho hi\n",
                "cmd.sh": 'sbatch --time=1:00:00 --job-name=train --comment="jr_job_id=train_aaaa1111" '
                "--output=log.stdout --error=log.stderr -- ~/scratch/bujang/train_aaaa1111/script.sbatch",
            },
        )
        _job_folder(b, "dm_bbbb2222", files={"meta/executor.txt": "ssh dm1", "meta/state": "COMPLETED"})
        # distinct mtimes: the job list is sorted by them
        os.utime(os.path.join(b.jobs_folder, "train_aaaa1111"), (1_000_000, 1_000_000))
        os.utime(os.path.join(b.jobs_folder, "dm_bbbb2222"), (2_000_000, 2_000_000))


READ_CALLS = [
    "/api/slurm/clusters",
    "/api/slurm/config/sources",
    "/api/slurm/profiles",
    "/api/slurm/templates",
    "/api/slurm/templates/run.sh",
    "/api/slurm/templates/alpha/run.sh",
    "/api/slurm/templates/missing.sh",
    "/api/slurm/status",
    "/api/slurm/status?cluster=beta",
    "/api/slurm/jobs",
    "/api/slurm/jobs?cluster=alpha",
    "/api/slurm/jobs?cluster=nope",
    "/api/slurm/jobs/all",
    "/api/slurm/jobs/101",
    "/api/slurm/jobs/old/101",
    "/api/slurm/jobs/persited",
    "/api/slurm/jobs/persited/1",
    "/api/slurm/jobs/persited/old",
    "/api/slurm/jobs/train_aaaa1111/script",
    "/api/slurm/jobs/train_aaaa1111/cluster",
    "/api/slurm/jobs/dm_bbbb2222/cluster",
    "/api/slurm/jobs/train_aaaa1111/info",
    "/api/slurm/jobs/train_aaaa1111/info/101",
    "/api/slurm/jobs/train_aaaa1111/acc/101",
    "/api/slurm/jobs/train_aaaa1111/status/101",
    "/api/slurm/jobs/train_aaaa1111/status/0",
    "/api/slurm/jobs/dm_bbbb2222/ssh/status",
    "/api/slurm/jobs/bad$id/ssh/status",
    "/api/slurm/jobs/train_aaaa1111/stdout/size",
    "/api/slurm/jobs/train_aaaa1111/stdout",
    "/api/slurm/jobs/train_aaaa1111/stdout/0/0",
    "/api/slurm/jobs/train_aaaa1111/stdout/5/20",
    "/api/slurm/jobs/train_aaaa1111/stderr/size",
    "/api/slurm/jobs/train_aaaa1111/stderr",
    "/api/slurm/jobs/train_aaaa1111/stderr/0/2",
    "/api/slurm/jobs/train_aaaa1111/stdout/tail",
    "/api/slurm/jobs/train_aaaa1111/stderr/tail",
    "/api/slurm/jobs/train_aaaa1111/earlysync/101",
    "/api/slurm/secrets/list",
    "/api/slurm/secrets/test/TOKEN",
    "/api/slurm/secrets/test/NOPE",
    "/api/slurm/pipeline/template/list",
    "/api/slurm/pipeline/template/load/simple",
    "/api/slurm/pipeline/template/load/nope",
    "/api/slurm/pipeline/runs",
    "/api/slurm/pipeline/runs/unknown",
    "/api/slurm/pipeline/runs/bad$id",
    "/api/slurm/agent/activity",
    "/api/slurm/agent/sessions",
    "/api/slurm/agent/jobs",
    "/api/slurm/scheduled/list",
    "/api/slurm/scheduled/1/runs",
    "/api/slurm/scheduled/1/template-diff",
]


@pytest.mark.parametrize("path", READ_CALLS)
def test_read_routes(both, path):
    _seed(both)
    both.call("GET", path)


def test_routes_are_unique():
    assert len({(r.method, r.path) for r in ROUTES}) == len(ROUTES)


def test_submit_rerun_cancel(both):
    _seed(both)
    status, result = both.call(
        "POST",
        "/api/slurm/submit",
        {"cluster": "alpha", "script": "#!/bin/bash\necho {{ secrets.TOKEN }}\n", "sbatch_args": ["--time=1:00:00"]},
        headers={**AGENT, "X-Agent-Reason": "baseline"},
    )
    assert status == 200 and result["success"] and result["job_id"] == "4242"
    jr = result["jr_job_id"]

    assert both.call("POST", "/api/slurm/submit", {})[0] == 400
    assert both.call("POST", "/api/slurm/submit", {"cluster": "nope", "script": "x"})[0] == 500
    assert both.call("POST", "/api/slurm/submit", {"cluster": "alpha", "script": "{{ secrets.NOPE }}"})[0] == 500

    both.call("GET", f"/api/slurm/jobs/{jr}/cluster")
    both.call("GET", f"/api/slurm/jobs/{jr}/script")
    # the local copy of a new job has no script yet (synced later): the rerun fails the same way
    assert both.call("GET", f"/api/slurm/rerun/{jr}")[0] == 500
    status, rerun = both.call("GET", "/api/slurm/rerun/train_aaaa1111", headers={**AGENT, "X-Agent-Reason": "again"})
    assert status == 200 and rerun["success"]

    both.call("POST", "/api/slurm/cancel/4242")
    both.call("POST", "/api/slurm/cancel/4242?cluster=beta")
    both.call("POST", "/api/slurm/cancel/notanumber")
    both.call("GET", "/api/slurm/agent/activity?writes=1")
    both.call("GET", "/api/slurm/agent/sessions")
    both.call("GET", "/api/slurm/agent/jobs")
    both.call("GET", "/api/slurm/jobs/persited")


def test_secrets_templates_profiles(both):
    both.call("POST", "/api/slurm/secrets/set", {"key": "NEW", "value": "value123"})
    both.call("POST", "/api/slurm/secrets/set", {"key": ""})
    both.call("GET", "/api/slurm/secrets/list")
    both.call("DELETE", "/api/slurm/secrets/delete/NEW")
    both.call("DELETE", "/api/slurm/secrets/delete/NEW")

    both.call("POST", "/api/slurm/save-template", {"name": "beta/new.sh", "content": "echo new"})
    both.call("POST", "/api/slurm/save-template", {"name": "x.sh"})
    both.call("GET", "/api/slurm/templates")
    both.call("GET", "/api/slurm/templates/new.sh")

    both.call("POST", "/api/slurm/save-profile", {"name": "p1", "sbatch_args": ["--time=1", "--dependency=x"]})
    both.call("POST", "/api/slurm/save-profile", {"name": "p2", "cluster": "beta", "sbatch_args": ["--mem=1G"]})
    both.call("POST", "/api/slurm/save-profile", {"sbatch_args": []})
    both.call("GET", "/api/slurm/profiles")

    both.call("POST", "/api/slurm/pipeline/template/save", {"name": "saved", "type": "pipeline"})
    both.call("GET", "/api/slurm/pipeline/template/list")
    both.call("GET", "/api/slurm/pipeline/template/load/saved")


def test_pipeline_run(both):
    status, run = both.call(
        "POST", "/api/slurm/pipeline/run", {"definition": {"type": "job", "script": "run.sh", "profile": "nope"}}
    )
    assert status == 200 and run["success"]
    status, run = both.call("POST", "/api/slurm/pipeline/run", {"definition": {"type": "bogus"}})
    assert status == 400
    both.call("POST", "/api/slurm/pipeline/run/nope", {})


def test_agent_note(both):
    both.call("POST", "/api/slurm/agent/note", {"message": "plan: sweep", "level": "plan"}, headers=AGENT)
    both.call("POST", "/api/slurm/agent/note", {}, headers=AGENT)
    both.call("GET", "/api/slurm/agent/activity?session=s1&limit=5")
    both.call("GET", "/api/slurm/agent/activity?since=abc&limit=xyz")
    both.call("GET", "/api/slurm/agent/sessions")


def test_scheduled_crud(both):
    status, job = both.call(
        "POST",
        "/api/slurm/scheduled/create",
        {
            "name": "nightly",
            "cron_expression": "0 0 * * *",
            "script": "echo hi",
            "cluster": "alpha",
            "source_template": "run.sh",
        },
    )
    assert status == 201 and job["template_missing"] is False
    both.call("POST", "/api/slurm/scheduled/create", {"name": "x", "cron_expression": "bad", "script": "echo"})
    both.call("POST", "/api/slurm/scheduled/create", {})
    both.call("GET", "/api/slurm/scheduled/list")
    both.call("PUT", "/api/slurm/scheduled/1", {"cron_expression": "0 1 * * *", "sbatch_args": ["--time=1"]})
    both.call("PUT", "/api/slurm/scheduled/99", {"name": "x"})
    both.call("POST", "/api/slurm/scheduled/1/toggle")
    both.call("POST", "/api/slurm/scheduled/1/toggle")
    both.call("GET", "/api/slurm/scheduled/1/template-diff")
    both.call("POST", "/api/slurm/scheduled/1/sync-template")
    status, run = both.call("POST", "/api/slurm/scheduled/1/run-now")
    assert run["status"] == "submitted" and run["slurm_job_id"] == "4242"
    both.call("GET", "/api/slurm/scheduled/1/runs")
    both.call("DELETE", "/api/slurm/scheduled/1")
    both.call("DELETE", "/api/slurm/scheduled/1")
