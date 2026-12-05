"""jobs/ as the only copy of a job, the organizer folders, the migration of the old layout."""

from __future__ import annotations

import json
import os
from pathlib import Path

from conftest import make_bujang

from bujang.organizer import JobInfo, Organizer
from bujang.server.organize import Organize, load_organizers, migrate


def _job(root: Path, name: str, cluster: str | None = "alpha", script: str | None = None) -> Path:
    folder = root / "jobs" / name
    (folder / "meta").mkdir(parents=True)
    if cluster:
        (folder / "meta" / "cluster.txt").write_text(cluster)
    if script is not None:
        (folder / "meta" / "script.sh").write_text(script)
    return folder


def _target(link: Path) -> Path:
    assert link.is_symlink(), link
    assert not os.path.isabs(os.readlink(link)), "links are relative: the cache can move"
    return link.resolve()


#
# Organizers
#
def test_builtin_organizers_link_jobs(tmp_path):
    a = _job(tmp_path, "train_a", "alpha", "#!/bin/bash\n# ---- Arguments\nexport EXPERIMENT=lr-sweep\n")
    b = _job(tmp_path, "train_b", "beta", "export EXPERIMENT='my exp/2'\n")
    _job(tmp_path, "plain_c", "beta")
    org = Organize(str(tmp_path), load_organizers(None))

    report = org.sync()
    assert _target(tmp_path / "clusters" / "alpha" / "train_a") == a
    assert _target(tmp_path / "clusters" / "beta" / "train_b") == b
    assert _target(tmp_path / "experiments" / "lr-sweep" / "train_a") == a
    # unsafe characters of a value: one folder, no traversal
    assert _target(tmp_path / "experiments" / "my_exp_2" / "train_b") == b
    assert not (tmp_path / "experiments" / "plain_c").exists()
    assert sorted(report["clusters"]["added"]) == [
        "clusters/alpha/train_a",
        "clusters/beta/plain_c",
        "clusters/beta/train_b",
    ]

    # nothing to do the second time
    empty = {"added": [], "removed": []}
    assert org.sync() == {"clusters": empty, "experiments": empty, "groups": empty, "projects": empty}


def test_sync_removes_stale_links_and_keeps_other_files(tmp_path):
    a = _job(tmp_path, "train_a", "alpha", "export EXPERIMENT=one\n")
    org = Organize(str(tmp_path), load_organizers(None))
    org.sync()
    (tmp_path / "experiments" / "notes.txt").write_text("mine")
    os.symlink("/etc", tmp_path / "experiments" / "elsewhere")

    # the experiment changed, then the job is removed
    (a / "meta" / "script.sh").write_text("export EXPERIMENT=two\n")
    report = org.sync()
    assert report["experiments"] == {"added": ["experiments/two/train_a"], "removed": ["experiments/one/train_a"]}
    assert not (tmp_path / "experiments" / "one").exists(), "empty folders go"

    import shutil

    shutil.rmtree(a)
    report = org.sync()
    assert report["clusters"]["removed"] == ["clusters/alpha/train_a"]
    assert not (tmp_path / "clusters" / "alpha").exists()
    # not bujang's: left alone
    assert (tmp_path / "experiments" / "notes.txt").read_text() == "mine"
    assert os.readlink(tmp_path / "experiments" / "elsewhere") == "/etc"


def test_dry_run_changes_nothing(tmp_path):
    _job(tmp_path, "train_a")
    org = Organize(str(tmp_path), load_organizers(["clusters"]))
    assert org.sync(dry_run=True)["clusters"]["added"] == ["clusters/alpha/train_a"]
    assert not (tmp_path / "clusters").exists()


def test_a_pipeline_run_is_placed_like_a_job(tmp_path):
    a = _job(tmp_path, "prep_a", "alpha", "export EXPERIMENT=e1\n")
    b = _job(tmp_path, "train_b", "beta", "export EXPERIMENT=e1\n")
    run = tmp_path / "jobs" / "pipe_r1"
    (run / "meta").mkdir(parents=True)
    (run / "meta" / "kind.txt").write_text("pipeline")
    (run / "pipeline.json").write_text(
        json.dumps(
            {
                "name": "pipe",
                "definition": {
                    "type": "sequential",
                    "name": "S",
                    "jobs": [{"type": "job", "job_id": "prep_a"}, {"type": "job", "job_id": "train_b"}],
                },
            }
        )
    )
    org = Organize(str(tmp_path), load_organizers(None))
    jobs = org.jobs()
    assert jobs["pipe_r1"].kind == "pipeline" and [s.id for s in jobs["pipe_r1"].steps] == ["prep_a", "train_b"]

    org.sync()
    # under every cluster it ran on, with the experiment of its steps
    assert _target(tmp_path / "clusters" / "alpha" / "pipe_r1") == run
    assert _target(tmp_path / "clusters" / "beta" / "pipe_r1") == run
    assert _target(tmp_path / "experiments" / "e1" / "pipe_r1") == run
    # the steps show inside their run, not next to it
    assert sorted(p.name for p in (tmp_path / "experiments" / "e1").iterdir()) == ["pipe_r1"]
    # the clusters keep every job
    assert _target(tmp_path / "clusters" / "alpha" / "prep_a") == a
    assert _target(tmp_path / "clusters" / "beta" / "train_b") == b


def test_job_info_argument():
    job = JobInfo("x", "/nonexistent")
    job.__dict__["script"] = 'export A=1\nexport EXPERIMENT="first"\n  export EXPERIMENT=second\necho $EXPERIMENT\n'
    assert job.argument("EXPERIMENT") == "second" and job.argument("A") == "1" and job.argument("B") is None


#
# Plugging organizers in
#
ORGANIZER_FILE = """
from bujang.organizer import Organizer

class ByOwner(Organizer):
    name = "owners"

    def __init__(self, default="nobody"):
        self.default = default

    def paths(self, job):
        return [f"{job.argument('OWNER') or self.default}/{job.id}"]

class Escaping(Organizer):
    name = "escaping"

    def paths(self, job):
        return ["../../outside", "ok/" + job.id]
"""


def test_user_organizers_from_a_file(tmp_path, caplog):
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf" / "mine.py").write_text(ORGANIZER_FILE)
    _job(tmp_path, "train_a", script="export OWNER=ana\n")
    _job(tmp_path, "train_b")

    organizers = load_organizers(
        ["clusters", {"use": "mine.py:ByOwner", "default": "team"}, "mine.py:Escaping", "nope:Missing", "jobs"],
        base_dir=str(tmp_path / "conf"),
    )
    assert [o.name for o in organizers] == ["clusters", "owners", "escaping"]
    assert "nope:Missing failed to load" in caplog.text

    Organize(str(tmp_path), organizers).sync()
    assert (tmp_path / "owners" / "ana" / "train_a").is_symlink()
    assert (tmp_path / "owners" / "team" / "train_b").is_symlink()
    # a path out of the organizer folder is refused, the others are made
    assert not (tmp_path / "outside").exists() and (tmp_path / "escaping" / "ok" / "train_a").is_symlink()
    assert "is not a path inside" in caplog.text


def test_reserved_and_duplicate_names_are_refused(caplog):
    class Jobs(Organizer):
        name = "jobs"

        def paths(self, job):
            return []

    class Clusters2(Organizer):
        name = "clusters"

        def paths(self, job):
            return []

    class Mine(Organizer):
        name = "mine"

        def paths(self, job):
            return []

    # instances and classes are taken as they are (a host's own organizers)
    organizers = load_organizers(["clusters", Jobs(), Clusters2, Mine()])
    assert [o.name for o in organizers] == ["clusters", "mine"]
    assert "invalid folder name 'jobs'" in caplog.text and "clusters is already used" in caplog.text
    assert load_organizers([]) == []


def test_experiment_argument_setting(tmp_path):
    bujang = make_bujang(tmp_path, organizers=["experiments"], experiment_argument="RUN_GROUP")
    _job(tmp_path / "cache", "train_a", script="export RUN_GROUP=g1\nexport EXPERIMENT=no\n")
    bujang.organize_jobs()
    assert (tmp_path / "cache" / "experiments" / "g1" / "train_a").is_symlink()
    assert not (tmp_path / "cache" / "experiments" / "no").exists()


#
# The service
#
def test_a_submission_is_organized_right_away(bujang, runner):
    result = bujang.submit_slurm(
        {"cluster": "beta", "script": "#!/bin/bash\n# ---- Arguments\nexport EXPERIMENT=sweep1\n# {START}\necho\n"}
    )
    jr = result["jr_job_id"]
    cache = Path(bujang.local_cache)
    assert (cache / "jobs" / jr / "meta" / "script.sh").read_text().startswith("#!/bin/bash")
    assert _target(cache / "clusters" / "beta" / jr) == cache / "jobs" / jr
    assert _target(cache / "experiments" / "sweep1" / jr) == cache / "jobs" / jr


def test_a_pipeline_run_is_a_job_folder(bujang, runner):
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    run_id = bujang.run_pipeline_definition(definition, wait=True, template="simple")["run_id"]
    run = Path(bujang.run_folder(run_id))

    assert run.parent == Path(bujang.jobs_folder)
    assert (run / "meta" / "kind.txt").read_text() == "pipeline"
    assert (run / "meta" / "cluster.txt").read_text() == "alpha"
    [(step_link, step)] = [(p, p.resolve()) for p in run.iterdir() if p.is_symlink()]
    assert step.parent == Path(bujang.jobs_folder)
    assert _target(Path(bujang.local_cache) / "clusters" / "alpha" / run_id) == run

    # listed as a run, not as a job
    assert [r["run_id"] for r in bujang.pipeline_runs()] == [run_id]
    assert run_id not in [job["name"] for job in bujang.persisted()]


def test_a_failed_run_leaves_no_folder(bujang, runner):
    runner.rules.insert(0, (r"prologue\.sh", {"success": False, "stdout": "", "stderr": "boom", "returncode": 1}))
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    run_id = bujang.run_pipeline_definition(definition, wait=True)["run_id"]
    assert bujang._pipeline_submissions[run_id]["status"] == "failed"
    assert not os.path.exists(bujang.run_folder(run_id))


#
# Migration
#
def test_old_layout_is_moved_into_jobs(tmp_path):
    cache = tmp_path / "cache"
    (cache / "train_a" / "meta").mkdir(parents=True)
    (cache / "train_a" / "meta" / "cluster.txt").write_text("alpha")
    (cache / "legacy_b").mkdir()
    (cache / "legacy_b" / "log.stdout").write_text("old")
    (cache / "scripts" / "alpha").mkdir(parents=True)
    (cache / "scripts" / "alpha" / "run.sh").write_text("x")
    (cache / "random_folder").mkdir()
    (cache / "profiles.yaml").write_text("{}")
    run = cache / ".pipelines" / "pipe_r1"
    run.mkdir(parents=True)
    (run / "pipeline.json").write_text(
        json.dumps(
            {"definition": {"type": "sequential", "jobs": [{"type": "job", "job_id": "train_a", "cluster": "alpha"}]}}
        )
    )
    (run / "agent.json").write_text("{}")
    os.symlink("../../train_a", run / "0.train")

    bujang = make_bujang(tmp_path)

    jobs = cache / "jobs"
    assert (jobs / "train_a" / "meta" / "cluster.txt").read_text() == "alpha"
    assert (jobs / "legacy_b" / "log.stdout").read_text() == "old"
    # not job folders: where they were
    assert (cache / "scripts" / "alpha" / "run.sh").exists() and (cache / "random_folder").is_dir()
    assert (cache / "profiles.yaml").exists() and not (jobs / "scripts").exists()
    # the run is a job folder, its link follows the job
    new_run = jobs / "pipe_r1"
    assert not (cache / ".pipelines").exists()
    assert (new_run / "0.train").resolve() == jobs / "train_a"
    assert (new_run / "meta" / "kind.txt").read_text() == "pipeline"
    assert (new_run / "meta" / "cluster.txt").read_text() == "alpha"
    assert (new_run / "meta" / "agent.json").exists()
    assert [r["run_id"] for r in bujang.pipeline_runs()] == ["pipe_r1"]
    assert bujang.job_cluster("train_a").name == "alpha"

    # a second start finds nothing to move
    assert migrate(str(cache)) == []


#
# The experiment given at submission
#
def test_submit_with_an_experiment(bujang, runner):
    client = _client(bujang)
    reply = client.post(
        "/api/slurm/submit",
        json={
            "cluster": "alpha",
            "script": "#!/bin/bash\nexport EXPERIMENT=from-script\necho\n",
            "experiment": "lr sweep",
        },
    )
    jr = reply.json()["jr_job_id"]
    cache = Path(bujang.local_cache)
    assert (cache / "jobs" / jr / "meta" / "experiment.txt").read_text() == "lr sweep"
    # the field wins over the script argument
    assert (cache / "experiments" / "lr_sweep" / jr).is_symlink()
    assert not (cache / "experiments" / "from-script").exists()

    bad = client.post("/api/slurm/submit", json={"cluster": "alpha", "script": "x", "experiment": "a\nb"})
    assert bad.status_code == 400 and "one line" in bad.json()["error"]


def test_a_run_and_its_jobs_share_the_experiment(bujang, runner):
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    started = bujang.run_pipeline_definition(definition, wait=True, experiment="ablation-3")
    run_id = started["run_id"]
    assert started["experiment"] == "ablation-3"

    run = Path(bujang.run_folder(run_id))
    [step] = [p.resolve() for p in run.iterdir() if p.is_symlink()]
    assert (step / "meta" / "experiment.txt").read_text() == "ablation-3"
    assert json.loads((run / "pipeline.json").read_text())["experiment"] == "ablation-3"
    folder = Path(bujang.local_cache) / "experiments" / "ablation-3"
    # the run only: its step is inside it
    assert {p.resolve() for p in folder.iterdir()} == {run}
    # the filters of the jobs page still find the step under the experiment
    (group,) = [g for g in bujang.state.groups("experiments") if g["value"] == "ablation-3"]
    assert set(group["jobs"]) == {run_id, step.name}
    assert [r["experiment"] for r in bujang.pipeline_runs()] == ["ablation-3"]

    # through the route of a saved pipeline
    reply = _client(bujang).post("/api/slurm/pipeline/run/simple", json={"experiment": "ablation-4"})
    assert reply.json()["experiment"] == "ablation-4"


def test_mcp_tools_send_the_experiment(monkeypatch):
    from bujang import mcp_server

    sent = []

    def post(path, tool, reason, body=None, **kw):
        sent.append((path, body))
        return {"success": True, "jr_job_id": "j", "job_id": "1", "run_id": "r"}

    monkeypatch.setattr(mcp_server, "_post", post)
    monkeypatch.setattr(mcp_server, "_profiles", lambda cluster, tool=None: [{"name": "cpu", "sbatch_args": ["-c1"]}])
    reason = "a test of the experiment field"
    mcp_server.submit_job(cluster="alpha", reason=reason, script="x", profile="cpu", experiment="e1")
    mcp_server.run_pipeline(reason=reason, definition={"type": "job", "script": "x.sh"}, experiment="e1")
    assert sent[0] == ("/submit", {"cluster": "alpha", "script": "x", "sbatch_args": ["-c1"], "experiment": "e1"})
    assert sent[1][1]["experiment"] == "e1"


def _client(bujang):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bujang.fastapi import create_router

    app = FastAPI()
    app.include_router(create_router(bujang))
    return TestClient(app)


def test_organizer_groups_route(bujang, runner):
    a = bujang.submit_slurm({"cluster": "alpha", "script": "x", "experiment": "e1"})["jr_job_id"]
    b = bujang.submit_slurm({"cluster": "beta", "script": "x", "experiment": "e1"})["jr_job_id"]
    c = bujang.submit_slurm({"cluster": "beta", "script": "x"})["jr_job_id"]
    # not bujang's: not listed
    (Path(bujang.local_cache) / "experiments" / "notes.txt").write_text("mine")

    reply = _client(bujang).get("/api/slurm/organizers").json()
    assert reply == [
        {
            "name": "clusters",
            "groups": [{"value": "alpha", "jobs": [a]}, {"value": "beta", "jobs": sorted([b, c])}],
        },
        {"name": "experiments", "groups": [{"value": "e1", "jobs": sorted([a, b])}]},
        {"name": "groups", "groups": []},
        {"name": "projects", "groups": []},
    ]


#
# Marks: important, manual groups (groups/<group>/<job id>)
#
def test_mark_a_job_important_and_group_it(bujang, runner):
    a = bujang.submit_slurm({"cluster": "alpha", "script": "x"})["jr_job_id"]
    b = bujang.submit_slurm({"cluster": "alpha", "script": "x"})["jr_job_id"]
    http = _client(bujang)
    cache = Path(bujang.local_cache)

    marks = http.get(f"/api/slurm/jobs/{a}/marks").json()
    assert marks == {"jr_job_id": a, "important": False, "groups": [], "all_groups": {}, "git": False}

    marks = http.post(
        f"/api/slurm/jobs/{a}/marks", json={"important": True, "groups": ["baselines", "my run/2"]}
    ).json()
    assert marks["important"] is True and marks["groups"] == ["baselines", "my_run_2"]
    assert marks["all_groups"] == {"baselines": 1, "my_run_2": 1}
    assert _target(cache / "groups" / "baselines" / a) == Path(bujang.job_dir(a)).resolve()
    assert (Path(bujang.job_dir(a)) / "meta" / "groups.txt").read_text() == "baselines\nmy_run_2\n"
    http.post(f"/api/slurm/jobs/{b}/marks", json={"groups": ["baselines"]})

    # the jobs page: the marks of each job; the groups and the filter of the organizers
    jobs = {j["name"]: j for j in http.get("/api/slurm/jobs/persited").json()}
    assert (jobs[a]["important"], jobs[a]["groups"]) == (True, ["baselines", "my_run_2"])
    assert (jobs[b]["important"], jobs[b]["groups"]) == (False, ["baselines"])
    assert http.get("/api/slurm/groups").json() == [{"name": "baselines", "jobs": 2}, {"name": "my_run_2", "jobs": 1}]
    groups = {o["name"]: o["groups"] for o in http.get("/api/slurm/organizers").json()}["groups"]
    assert groups == [{"value": "baselines", "jobs": sorted([a, b])}, {"value": "my_run_2", "jobs": [a]}]

    # out of a group: its link goes (and the folder left empty); a field left out is kept
    marks = http.post(f"/api/slurm/jobs/{a}/marks", json={"groups": ["baselines"]}).json()
    assert marks["groups"] == ["baselines"] and marks["important"] is True
    assert not (cache / "groups" / "my_run_2").exists()
    marks = http.post(f"/api/slurm/jobs/{a}/marks", json={"important": False, "groups": []}).json()
    assert marks["important"] is False and marks["groups"] == []
    assert not (cache / "groups" / "baselines" / a).exists() and (cache / "groups" / "baselines" / b).is_symlink()


def test_marks_are_checked(bujang, runner):
    a = bujang.submit_slurm({"cluster": "alpha", "script": "x"})["jr_job_id"]
    http = _client(bujang)
    assert http.post(f"/api/slurm/jobs/{a}/marks", json={"groups": "baselines"}).status_code == 400
    assert http.post(f"/api/slurm/jobs/{a}/marks", json={"groups": ["../.."]}).status_code == 400
    assert http.post("/api/slurm/jobs/nope_1234/marks", json={"important": True}).status_code == 404


def test_save_needs_git(bujang, runner):
    a = bujang.submit_slurm({"cluster": "alpha", "script": "x"})["jr_job_id"]
    assert bujang.save_job(a, "msg")[1] == 400
    import subprocess

    subprocess.run(["git", "init", "-q", bujang.local_cache], check=True)
    bujang._in_git = None
    assert bujang.save_job(a, 'it"s; rm -rf /') == {}
    command = [c[1] for c in runner.calls if c[0] == "shell" and "git commit" in c[1]][-1]
    # the message is one quoted argument of the shell command
    assert "git commit -m 'it\"s; rm -rf /' && git push" in command

    # a local cache ignored by its repository (data/ of a project): no commit
    (Path(bujang.local_cache) / ".gitignore").write_text("jobs/\n")
    bujang._in_git = None
    assert bujang.save_job(a, "msg")[1] == 400


def test_the_steps_of_a_run_link_to_it(bujang, runner):
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    run_id = bujang.run_pipeline_definition(definition, wait=True, template="simple")["run_id"]
    [step] = [p.resolve().name for p in Path(bujang.run_folder(run_id)).iterdir() if p.is_symlink()]

    jobs = {job["name"]: job for job in bujang.persisted()}
    assert jobs[step]["pipeline"] == {"run_id": run_id, "name": "simple"}
    assert all(job["pipeline"] is None for name, job in jobs.items() if name != step)


def test_organizer_values_route_pages_and_searches(bujang, runner):
    for i in range(7):
        for _ in range(i % 3 + 1):
            bujang.submit_slurm({"cluster": "alpha", "script": "x", "experiment": f"exp-{i}"})
    client = _client(bujang)
    page = client.get("/api/slurm/organizers/experiments/values", params={"limit": 3}).json()
    assert page["total"] == 7 and len(page["values"]) == 3
    # the most recent first
    assert page["values"][0]["value"] == "exp-6" and page["values"][0]["jobs"] == 1
    assert page["values"][0]["last"] >= page["values"][1]["last"]

    nxt = client.get("/api/slurm/organizers/experiments/values", params={"limit": 3, "offset": 6}).json()
    assert [v["value"] for v in nxt["values"]] == ["exp-0"]

    by_jobs = client.get("/api/slurm/organizers/experiments/values", params={"sort": "jobs", "limit": 2}).json()
    assert [v["jobs"] for v in by_jobs["values"]] == [3, 3]

    found = client.get("/api/slurm/organizers/experiments/values", params={"search": "EXP-4"}).json()
    assert found["total"] == 1 and found["values"][0]["value"] == "exp-4"
    assert client.get("/api/slurm/organizers/groups/values").json()["total"] == 0
    assert client.get("/api/slurm/organizers/nope/values").status_code == 404
