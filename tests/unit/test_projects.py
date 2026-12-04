"""Projects: registered code repositories, the jobs tagged for them linked into the repository."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import make_bujang

from bujang.organizer import JobInfo
from bujang.organizer.projects import ProjectsOrganizer
from bujang.server.projects import check_folder, check_name


def _client(bujang):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bujang.fastapi import create_router

    app = FastAPI()
    app.include_router(create_router(bujang))
    return TestClient(app)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    (path / ".git").mkdir(parents=True)
    return path


def _link(path: Path) -> Path:
    assert path.is_symlink(), path
    assert os.path.isabs(os.readlink(path)), "links in a repository are absolute"
    return path.resolve()


#
# The organizer
#
def test_organizer_reads_the_meta_file_then_the_script_argument(tmp_path):
    job = tmp_path / "j1"
    (job / "meta").mkdir(parents=True)
    (job / "meta" / "script.sh").write_text("export BUJANG_PROJECT=from-script\n")
    organizer = ProjectsOrganizer()
    assert organizer.paths(JobInfo("j1", str(job))) == ["from-script/j1"]
    (job / "meta" / "project.txt").write_text("myrepo\n")
    assert organizer.paths(JobInfo("j1", str(job))) == ["myrepo/j1"]
    assert ProjectsOrganizer(argument="OTHER").paths(JobInfo("j2", str(tmp_path / "none"))) == []


def test_names_and_folders_are_checked():
    assert check_name("my-repo_2") == "my-repo_2"
    assert check_folder(None) == "bujang"
    assert check_folder("results/bujang/") == "results/bujang"
    for bad in ("", "../x", "a b", ".hidden"):
        with pytest.raises(ValueError):
            check_name(bad)
    for bad in ("/abs", "~/x", "a/../b", ".git", ".git/x"):
        with pytest.raises(ValueError):
            check_folder(bad)


#
# Registry and links in the repository
#
def test_register_submit_and_link_into_the_repository(bujang, runner, repo):
    entry = bujang.projects.register("myrepo", str(repo))
    target = repo / "bujang"
    assert entry["folder"] == "bujang"
    assert 'project="myrepo"' in (target / "README.md").read_text()
    assert (target / ".gitignore").read_text() == "*\n"
    assert (Path(bujang.local_cache) / "projects.yaml").exists()

    jr = bujang.submit_slurm({"cluster": "alpha", "script": "x", "project": "myrepo"})["jr_job_id"]
    assert (Path(bujang.job_dir(jr)) / "meta" / "project.txt").read_text() == "myrepo"
    assert _link(target / jr) == Path(bujang.job_dir(jr)).resolve()
    # the view of the local cache too (the filters of the jobs page)
    assert (Path(bujang.local_cache) / "projects" / "myrepo" / jr).is_symlink()

    # nothing to do again
    assert bujang.projects.mirror() == {"myrepo": {"added": [], "removed": []}}

    # a file of the user stays, the job leaving the project takes its link with it
    (target / "notes.md").write_text("mine")
    (Path(bujang.job_dir(jr)) / "meta" / "project.txt").unlink()
    bujang.index_job(jr)
    bujang.organize_jobs()
    assert not os.path.lexists(target / jr)
    assert (target / "notes.md").read_text() == "mine"


def test_register_a_project_after_its_jobs(bujang, runner, repo):
    jr = bujang.submit_slurm({"cluster": "alpha", "script": "export BUJANG_PROJECT=late\necho\n"})["jr_job_id"]
    bujang.projects.register("late", str(repo), "results/runs")
    assert _link(repo / "results" / "runs" / jr) == Path(bujang.job_dir(jr)).resolve()

    # another folder: the links move
    bujang.projects.register("late", str(repo), "elsewhere")
    assert not os.path.lexists(repo / "results" / "runs" / jr)
    assert _link(repo / "elsewhere" / jr) == Path(bujang.job_dir(jr)).resolve()

    removed = bujang.projects.remove("late")
    assert removed["removed"] == [jr]
    assert not os.path.lexists(repo / "elsewhere" / jr)
    assert (repo / "elsewhere" / "README.md").exists(), "what is not a link stays"
    assert bujang.projects.names() == []


def test_register_rejects_bad_paths(bujang, repo, tmp_path):
    with pytest.raises(ValueError, match="not a folder"):
        bujang.projects.register("p", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="outside the bujang local cache"):
        bujang.projects.register("p", bujang.local_cache)
    bujang.projects.register("a", str(repo))
    with pytest.raises(ValueError, match="already the folder of project a"):
        bujang.projects.register("b", str(repo))


def test_submit_with_an_unknown_project_is_refused(bujang, runner):
    reply = _client(bujang).post("/api/slurm/submit", json={"cluster": "alpha", "script": "x", "project": "nope"})
    assert reply.status_code == 400
    assert "not registered" in reply.json()["error"]


def test_a_run_and_its_steps_go_in_the_project(bujang, runner, repo):
    bujang.projects.register("myrepo", str(repo))
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    started = bujang.run_pipeline_definition(definition, wait=True, project="myrepo")
    run_id = started["run_id"]
    assert started["project"] == "myrepo"

    run = Path(bujang.run_folder(run_id))
    [step] = [p.resolve() for p in run.iterdir() if p.is_symlink()]
    assert (step / "meta" / "project.txt").read_text() == "myrepo"
    assert json.loads((run / "pipeline.json").read_text())["project"] == "myrepo"
    # the run only, its steps inside it (through the step links of the run folder)
    links = [p for p in (repo / "bujang").iterdir() if p.is_symlink()]
    assert [_link(p) for p in links] == [run.resolve()]
    assert {p.resolve() for p in (repo / "bujang" / run_id).iterdir() if p.is_symlink()} == {step}


def test_rerun_keeps_the_project(bujang, runner, repo):
    bujang.projects.register("myrepo", str(repo))
    jr = bujang.submit_slurm({"cluster": "alpha", "script": "x", "project": "myrepo"})["jr_job_id"]
    job = Path(bujang.job_dir(jr))
    (job / "script.sbatch").write_text("#!/bin/bash\necho\n")
    (job / "cmd.sh").write_text(f"sbatch --job-name={jr} script.sbatch")
    new = bujang.rerun(jr)["jr_job_id"]
    assert (Path(bujang.job_dir(new)) / "meta" / "project.txt").read_text() == "myrepo"
    assert (repo / "bujang" / new).is_symlink()


#
# Routes and MCP
#
def test_routes(tmp_path, repo):
    bujang = make_bujang(tmp_path, settings_writable=True)
    client = _client(bujang)
    reply = client.post("/api/slurm/projects", json={"name": "myrepo", "path": str(repo)})
    assert reply.status_code == 200, reply.text
    assert reply.json()["project"]["name"] == "myrepo"

    listed = client.get("/api/slurm/projects").json()
    assert listed["enabled"] and listed["writable"] and listed["default_folder"] == "bujang"
    [project] = listed["projects"]
    assert project["target"] == str(repo / "bujang") and project["exists"] and project["git"]
    assert project["jobs"] == 0

    assert client.post("/api/slurm/projects", json={"name": "bad name", "path": str(repo)}).status_code == 400
    assert client.post("/api/slurm/projects/sync", json={}).json() == {"myrepo": {"added": [], "removed": []}}
    assert client.delete("/api/slurm/projects/myrepo").json() == {"name": "myrepo", "removed": []}
    assert client.delete("/api/slurm/projects/myrepo").status_code == 404


def test_registering_needs_a_writable_server(bujang, repo):
    client = _client(bujang)
    assert client.post("/api/slurm/projects", json={"name": "p", "path": str(repo)}).status_code == 403
    assert client.get("/api/slurm/projects").json()["writable"] is False


def test_mcp_tools_send_the_project(monkeypatch):
    from bujang import mcp_server

    sent = []

    def post(path, tool, reason, body=None, **kw):
        sent.append((path, body))
        return {"success": True, "jr_job_id": "j", "job_id": "1", "run_id": "r"}

    monkeypatch.setattr(mcp_server, "_post", post)
    monkeypatch.setattr(mcp_server, "_profiles", lambda cluster, tool=None: [{"name": "cpu", "sbatch_args": ["-c1"]}])
    monkeypatch.setattr(
        mcp_server,
        "_get",
        lambda path, tool, **kw: {"projects": [{"name": "p", "path": "/r", "target": "/r/bujang", "jobs": 2}]},
    )
    reason = "a test of the project field"
    mcp_server.submit_job(cluster="alpha", reason=reason, script="x", profile="cpu", project="p")
    mcp_server.run_pipeline(reason=reason, definition={"type": "job"}, project="p")
    assert sent[0][1]["project"] == "p"
    assert sent[1][1]["project"] == "p"
    assert mcp_server.list_projects() == [{"name": "p", "path": "/r", "target": "/r/bujang", "exists": None, "jobs": 2}]
