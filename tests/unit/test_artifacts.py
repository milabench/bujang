"""Artifacts: the files of output/ (and the legacy runs/, results/) of a job folder, delivered by the server."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from conftest import make_bujang
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from bujang.fastapi import create_router
from bujang.flask import register_flask


def _job(bujang, name="train_a1") -> Path:
    job = Path(bujang.jobs_folder) / name
    (job / "meta").mkdir(parents=True)
    (job / "results" / "img").mkdir(parents=True)
    (job / "results" / "report.html").write_text('<html><img src="img/plot.svg"><script>1</script></html>')
    (job / "results" / "img" / "plot.svg").write_text("<svg/>")
    (job / "results" / ".hidden").write_text("x")
    (job / "output").mkdir()
    (job / "output" / "metrics.json").write_text('{"loss": 1}')
    (job / "script.sbatch").write_text("export TOKEN=secret\n")
    os.symlink("../script.sbatch", job / "results" / "leak.txt")
    return job


@pytest.fixture(params=["fastapi", "flask"])
def client(request, tmp_path):
    bujang = make_bujang(tmp_path)
    _job(bujang)
    if request.param == "fastapi":
        app = FastAPI()
        app.include_router(create_router(bujang))
        return bujang, TestClient(app)
    app = Flask(__name__)
    register_flask(app, bujang)
    return bujang, app.test_client()


def test_list_artifacts(client):
    bujang, http = client
    reply = http.get("/api/slurm/jobs/train_a1/artifacts")
    data = reply.json() if callable(reply.json) else reply.json
    assert data["folders"] == ["output", "runs", "results"] and data["sandboxed"] is True
    assert [(f["path"], f["report"]) for f in data["files"]] == [
        ("results/report.html", True),
        ("output/metrics.json", False),
        ("results/img/plot.svg", False),
    ]


def _get(http, path):
    reply = http.get(path)
    body = reply.content if hasattr(reply, "content") else reply.data
    return reply.status_code, reply.headers, body


def test_a_report_is_delivered_sandboxed(client):
    _, http = client
    status, headers, body = _get(http, "/api/slurm/jobs/train_a1/artifacts/results/report.html")
    assert status == 200 and body.startswith(b"<html>")
    assert headers["content-type"].startswith("text/html")
    assert "sandbox allow-scripts" in headers["content-security-policy"]
    assert "allow-same-origin" not in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"

    # its relative assets resolve under the same route
    status, headers, body = _get(http, "/api/slurm/jobs/train_a1/artifacts/results/img/plot.svg")
    assert status == 200 and headers["content-type"].startswith("image/svg+xml") and body == b"<svg/>"


def test_a_part_of_a_file(client):
    """Seeking in a video: the part asked for, as 206 (not a 200 holding a part of the file)"""
    _, http = client
    reply = http.get("/api/slurm/jobs/train_a1/artifacts/results/img/plot.svg", headers={"Range": "bytes=0-3"})
    body = reply.content if hasattr(reply, "content") else reply.data
    assert reply.status_code == 206 and body == b"<svg"
    assert reply.headers["content-range"] == "bytes 0-3/6"


@pytest.mark.parametrize(
    "path",
    [
        "script.sbatch",  # not an artifact folder
        "results/../script.sbatch",
        "results/leak.txt",  # a link out of the folder
        "results/missing.html",
        "meta/cluster.txt",
    ],
)
def test_only_artifact_folders_are_served(client, path):
    _, http = client
    status, _, body = _get(http, f"/api/slurm/jobs/train_a1/artifacts/{path}")
    assert status in (400, 404) and b"secret" not in body


def test_settings(tmp_path):
    bujang = make_bujang(tmp_path, artifact_dirs=["reports"], artifact_sandbox=False)
    job = _job(bujang)
    (job / "reports").mkdir()
    (job / "reports" / "r.html").write_text("<p>")
    app = FastAPI()
    app.include_router(create_router(bujang))
    http = TestClient(app)
    assert [f["path"] for f in http.get("/api/slurm/jobs/train_a1/artifacts").json()["files"]] == ["reports/r.html"]
    reply = http.get("/api/slurm/jobs/train_a1/artifacts/reports/r.html")
    assert reply.status_code == 200 and "content-security-policy" not in reply.headers
    assert http.get("/api/slurm/jobs/train_a1/artifacts/results/report.html").status_code == 404
    assert http.get("/api/slurm/jobs/bad$id/artifacts").status_code == 400
