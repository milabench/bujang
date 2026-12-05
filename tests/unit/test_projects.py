"""Projects: registered code repositories, the jobs tagged for them linked into the repository."""

from __future__ import annotations

import json
import os
import time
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
    assert check_folder(".jobs") == ".jobs"
    assert check_folder("results/.jobs") == "results/.jobs"
    for bad in ("", "../x", "a b", ".hidden"):
        with pytest.raises(ValueError):
            check_name(bad)
    for bad in ("/abs", "~/x", "a/../b", ".git", ".git/x", ".", "..", "a/./b"):
        with pytest.raises(ValueError):
            check_folder(bad)


#
# Registry and links in the repository
#
def test_register_submit_and_link_into_the_repository(bujang, runner, repo):
    entry = bujang.projects.register("myrepo", str(repo))
    folder = repo / "bujang"
    target = folder / "jobs"
    assert entry["folder"] == "bujang"
    assert 'project="myrepo"' in (folder / "README.md").read_text()
    assert not (folder / ".gitignore").exists(), "what git keeps is up to the repository"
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
    assert _link(repo / "results" / "runs" / "jobs" / jr) == Path(bujang.job_dir(jr)).resolve()

    # another folder: the links move
    bujang.projects.register("late", str(repo), "elsewhere")
    assert not os.path.lexists(repo / "results" / "runs" / "jobs" / jr)
    assert _link(repo / "elsewhere" / "jobs" / jr) == Path(bujang.job_dir(jr)).resolve()

    removed = bujang.projects.remove("late")
    assert removed["removed"] == [f"jobs/{jr}"]
    assert not os.path.lexists(repo / "elsewhere" / "jobs" / jr)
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
    links = [p for p in (repo / "bujang" / "jobs").iterdir() if p.is_symlink()]
    assert [_link(p) for p in links] == [run.resolve()]
    assert {p.resolve() for p in (repo / "bujang" / "jobs" / run_id).iterdir() if p.is_symlink()} == {step}


def test_rerun_keeps_the_project(bujang, runner, repo):
    bujang.projects.register("myrepo", str(repo))
    jr = bujang.submit_slurm({"cluster": "alpha", "script": "x", "project": "myrepo"})["jr_job_id"]
    job = Path(bujang.job_dir(jr))
    (job / "script.sbatch").write_text("#!/bin/bash\necho\n")
    (job / "cmd.sh").write_text(f"sbatch --job-name={jr} script.sbatch")
    new = bujang.rerun(jr)["jr_job_id"]
    assert (Path(bujang.job_dir(new)) / "meta" / "project.txt").read_text() == "myrepo"
    assert (repo / "bujang" / "jobs" / new).is_symlink()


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
    mcp_server.run_pipeline(reason=reason, definition={"type": "job", "script": "x.sh"}, project="p")
    assert sent[0][1]["project"] == "p"
    assert sent[1][1]["project"] == "p"
    [listed] = mcp_server.list_projects()
    assert listed["name"] == "p" and listed["target"] == "/r/bujang" and listed["jobs"] == 2
    assert mcp_server._scoped("train.sh", "p") == "p:train.sh" and mcp_server._scoped("q:x", "p") == "q:x"


#
# Configuration of a project: scripts, pipelines, profiles in <repo>/<folder>/
#
def _project_config(repo: Path):
    folder = repo / "bujang"
    (folder / "scripts" / "alpha" / "pipeline").mkdir(parents=True)
    (folder / "scripts" / "common").mkdir(parents=True)
    (folder / "scripts" / "alpha" / "train.sh").write_text("#!/bin/bash\necho project-train\n")
    # shadows the global alpha/run.sh inside the project
    (folder / "scripts" / "alpha" / "run.sh").write_text("#!/bin/bash\necho project-run\n")
    (folder / "scripts" / "common" / "prep.sh").write_text("#!/bin/bash\necho prep\n")
    (folder / "profiles.yaml").write_text("small: [--time=0:30:00]\n")
    (folder / "clusters.yaml").write_text("beta:\n  profiles:\n    big: [--gpus=4]\nnowhere:\n  profiles: {x: []}\n")
    pipeline = {
        "type": "pipeline",
        "name": "sweep",
        "definition": {"type": "job", "script": "run.sh", "profile": "small"},
    }
    (folder / "scripts" / "alpha" / "pipeline" / "sweep.json").write_text(json.dumps(pipeline))
    return folder


def test_project_scripts_and_pipelines_are_named_after_the_project(bujang, repo):
    bujang.projects.register("myrepo", str(repo))
    _project_config(repo)

    templates = bujang.templates.list_templates()
    assert {"myrepo:train.sh", "myrepo:run.sh", "myrepo:prep.sh"} <= set(templates)
    assert "run.sh" in templates, "the global one is still there"
    assert "train.sh" not in templates
    assert "myrepo:sweep" in bujang.templates.list_pipelines()

    client = _client(bujang)
    assert "project-train" in client.get("/api/slurm/templates/myrepo:train.sh").json()["content"]
    assert "project-run" in client.get("/api/slurm/templates/myrepo:alpha/run.sh").json()["content"]
    assert client.get("/api/slurm/templates/nope:train.sh").status_code == 404
    # in the scope of the project, a bare name finds the project's first, then the global ones
    assert "project-run" in bujang.templates.read_template("run.sh", scope="myrepo")
    assert "echo run" in bujang.templates.read_template("run.sh")
    assert bujang.templates.find_template("prep.sh", scope="myrepo").endswith("common/prep.sh")

    # saved into the project folder
    assert client.post("/api/slurm/save-template", json={"name": "myrepo:beta/eval.sh", "content": "echo e\n"}).json()[
        "success"
    ]
    assert (repo / "bujang" / "scripts" / "beta" / "eval.sh").read_text() == "echo e\n"
    client.post(
        "/api/slurm/pipeline/template/save",
        json={"name": "myrepo:p2", "type": "pipeline", "definition": {"type": "job", "script": "train.sh"}},
    )
    assert (repo / "bujang" / "scripts" / "alpha" / "pipeline" / "p2.json").exists(), "the default cluster"


def test_project_profiles(bujang, repo):
    bujang.projects.register("myrepo", str(repo))
    _project_config(repo)
    profiles = {p["name"]: p for p in bujang.all_profiles() if p.get("project") == "myrepo"}
    assert set(profiles) == {"myrepo:small", "myrepo:big"}, "the unknown cluster is left out"
    assert profiles["myrepo:small"]["cluster"] == "alpha" and profiles["myrepo:small"]["sbatch_args"] == [
        "--time=0:30:00"
    ]
    assert profiles["myrepo:big"]["cluster"] == "beta"

    reply = _client(bujang).post(
        "/api/slurm/save-profile", json={"name": "myrepo:tiny", "sbatch_args": ["-c1"], "cluster": "beta"}
    )
    assert reply.status_code == 200, reply.text
    assert "tiny" in (repo / "bujang" / "profiles.yaml").read_text()
    assert "myrepo:tiny" in {p["name"] for p in bujang.all_profiles()}

    listed = _client(bujang).get("/api/slurm/projects").json()["projects"][0]
    assert "myrepo:train.sh" in listed["templates"] and listed["pipelines"] == ["myrepo:sweep"]
    assert set(listed["profiles"]) == {"myrepo:small", "myrepo:big", "myrepo:tiny"}


def test_a_project_pipeline_uses_the_project_scripts_and_profiles(bujang, runner, repo):
    bujang.projects.register("myrepo", str(repo))
    _project_config(repo)
    reply = _client(bujang).post("/api/slurm/pipeline/run/myrepo:sweep", json={})
    assert reply.status_code == 200, reply.text
    run_id = reply.json()["run_id"]
    assert reply.json()["project"] == "myrepo", "a project pipeline tags its run"
    for _ in range(100):
        run = Path(bujang.run_folder(run_id))
        steps = [p.resolve() for p in run.iterdir() if p.is_symlink()] if run.exists() else []
        if steps:
            break
        time.sleep(0.05)
    [step] = steps
    assert "project-run" in (step / "meta" / "script.sh").read_text(), "run.sh of the project, not the global one"
    assert (step / "meta" / "project.txt").read_text() == "myrepo"


def test_submitting_a_project_script_tags_the_job(bujang, runner, repo):
    bujang.projects.register("myrepo", str(repo))
    _project_config(repo)
    reply = _client(bujang).post(
        "/api/slurm/submit", json={"cluster": "alpha", "script": "echo\n", "template": "myrepo:train.sh"}
    )
    jr = reply.json()["jr_job_id"]
    assert (Path(bujang.job_dir(jr)) / "meta" / "project.txt").read_text() == "myrepo"
    assert (repo / "bujang" / "jobs" / jr).is_symlink()


def test_links_at_the_top_of_the_folder_move_into_jobs(bujang, runner, repo):
    bujang.projects.register("myrepo", str(repo))
    jr = bujang.submit_slurm({"cluster": "alpha", "script": "x", "project": "myrepo"})["jr_job_id"]
    # the layout before jobs/: a link at the top of the folder
    (repo / "bujang" / jr).symlink_to(Path(bujang.job_dir(jr)).resolve())
    report = bujang.projects.mirror(["myrepo"])["myrepo"]
    assert report["removed"] == [jr]
    assert not os.path.lexists(repo / "bujang" / jr)
    assert (repo / "bujang" / "jobs" / jr).is_symlink()
