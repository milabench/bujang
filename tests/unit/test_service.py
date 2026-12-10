"""Submission, pipelines, book keeping and the CLI, with faked ssh / rsync."""

import json
import os
import time

from conftest import make_bujang
from fastapi.testclient import TestClient

from bujang.cli import main
from bujang.cli.cleanup import inspect_run
from bujang.server import slurm as S


def test_submit_uploads_scripts(bujang, runner):
    result = bujang.submit_slurm(
        {
            "cluster": "beta",
            "script": "#!/bin/bash\n#SBATCH -N 1\necho {{ secrets.TOKEN }}\n",
            "partition": "long",
            "nodes": 2,
        }
    )
    assert result["success"] and result["job_id"] == "4242"
    jr = result["jr_job_id"]

    uploads = {path.rsplit("/", 1)[1]: text for path, text in runner.uploads}
    assert uploads["cmd.sh"].startswith("sbatch --partition=long --nodes=2 --job-name=")
    assert f'--comment="jr_job_id={jr}"' in uploads["cmd.sh"]
    script = uploads["script.sbatch"]
    # secrets resolved, hooks after the #SBATCH header, proxy for beta
    assert "abcdefgh" in script and script.index("#SBATCH -N 1") < script.index("jobrunner proxy")
    assert "jobrunner epilogue" in script
    assert "bash ./cmd.sh" in uploads["prologue.sh"]

    meta = os.path.join(bujang.jobs_folder, jr, "meta")
    assert open(os.path.join(meta, "cluster.txt")).read() == "beta"
    assert open(os.path.join(meta, "job_id.txt")).read() == "4242"
    assert bujang.job_cluster(jr).name == "beta"


def test_submit_dependency_and_hold(bujang, runner):
    bujang.submit_slurm(
        {
            "cluster": "alpha",
            "script": "x",
            "sbatch_args": ["--dependency=old", "--time=1"],
            "dependency": [("afterok", 7)],
            "hold": True,
        }
    )
    cmd = dict((p.rsplit("/", 1)[1], t) for p, t in runner.uploads)["cmd.sh"]
    assert "--dependency=afterok:7" in cmd and "--dependency=old" not in cmd and "--hold" in cmd


def test_rerun_and_edit_drop_hold(bujang, runner):
    """A held pipeline step resubmitted alone: nothing would release it"""
    result = bujang.submit_slurm(
        {"cluster": "alpha", "script": "x", "sbatch_args": ["--time=1"], "dependency": [("afterok", 7)], "hold": True}
    )
    jr = result["jr_job_id"]
    with bujang.use_cluster(name="alpha"):
        script = bujang.job_script(jr)
        rerun = bujang._rerun(jr)
    assert "--hold" not in script["sbatch_args"] and "--time=1" in script["sbatch_args"]
    assert not any(a.startswith("--dependency") for a in script["sbatch_args"])
    new_cmd = open(os.path.join(bujang.jobs_folder, rerun["jr_job_id"], "cmd.sh")).read()
    assert "--hold" not in new_cmd and "--dependency" not in new_cmd and "--time=1" in new_cmd


def test_strip_hold():
    assert S.strip_hold("sbatch --hold --x -H --hold-y -Hz -- s.sh").split() == [
        "sbatch",
        "--x",
        "--hold-y",
        "-Hz",
        "--",
        "s.sh",
    ]


def test_sbatch_job_id():
    assert S.sbatch_job_id("Submitted batch job 123\n") == "123"
    assert S.sbatch_job_id("prologue says hi\nSubmitted batch job 7 on cluster c\n") == "7"
    # sbatch --parsable, with and without a cluster
    assert S.sbatch_job_id("setting up\n456\n") == "456"
    assert S.sbatch_job_id("456;mila\n") == "456"
    assert S.sbatch_job_id("") is None and S.sbatch_job_id(None) is None
    assert S.sbatch_job_id("no id here\n") is None


def test_submitted_job_slurm_id(bujang, runner):
    """The job page finds the Slurm id of a job from its bujang id (GET /jobs/<id>/cluster), even when
    the submission did not show it: from the squeue row synced since"""
    jr = bujang.submit_slurm({"cluster": "alpha", "script": "x"})["jr_job_id"]
    assert bujang.job_cluster_info(jr)["slurm_id"] == "4242"

    runner.rules.insert(0, (r"prologue\.sh", "nothing useful\n"))
    result = bujang.submit_slurm({"cluster": "alpha", "script": "x"})
    jr = result["jr_job_id"]
    assert result["success"] and result["job_id"] is None
    assert bujang.job_cluster_info(jr)["slurm_id"] is None
    with open(os.path.join(bujang.jobs_folder, jr, "meta", "info.json"), "w") as fp:
        json.dump({"job_id": 5151}, fp)
    assert bujang.job_cluster_info(jr)["slurm_id"] == "5151"


def test_rsynced_job_slurm_id(bujang):
    """A job submitted elsewhere comes in by rsync without meta/job_id.txt: its slurm id is the one of
    meta/job_info.json (START hook snapshot), unless the snapshot is of another job (a rerun's copy)"""

    def job(jr, comment):
        meta = os.path.join(bujang.jobs_folder, jr, "meta")
        os.makedirs(meta)
        with open(os.path.join(meta, "job_info.json"), "w") as fp:
            json.dump({"job_id": 777, "comment": comment}, fp)
        return meta

    meta = job("own_1", "jr_job_id=own_1")
    job("copy_2", "jr_job_id=own_1")
    job("bare_3", None)
    assert S.meta_slurm_id(meta, "own_1") == "777"
    assert bujang.job_slurm_id("own_1") == "777"
    assert bujang.job_slurm_id("copy_2") is None
    assert bujang.job_slurm_id("bare_3") == "777"

    bujang.index_jobs(deep=True)
    rows = {r["jr_job_id"]: r for r in bujang.state.jobs()}
    assert rows["own_1"]["slurm_id"] == "777" and rows["copy_2"]["slurm_id"] is None
    # with a slurm id the job is not settled before its accounting is
    assert not rows["own_1"]["settled"]

    # job_id.txt (written at submission) wins
    with open(os.path.join(meta, "job_id.txt"), "w") as fp:
        fp.write("888\n")
    assert bujang.job_slurm_id("own_1") == "888"


def test_ssh_submit(bujang, runner):
    result = bujang.submit_ssh({"cluster": "alpha", "host": "dm1", "script": "echo", "slurm_deps": [5]})
    assert result["success"] and result["job_id"] is None
    assert any(c[0] == "remote" and c[1] == "dm1" for c in runner.calls)
    assert bujang.submit_ssh({"cluster": "alpha"}) == {"error": "An ssh job needs a host"}


def test_pipeline_submission(bujang, runner):
    definition = {
        "type": "pipeline",
        "name": "pipe",
        "definition": {
            "type": "sequential",
            "name": "S",
            "jobs": [
                {"type": "job", "script": "run.sh", "profile": "one-gpu"},
                {"type": "job", "script": "run.sh", "profile": "alpha/one-gpu"},
            ],
        },
    }
    result = bujang.run_pipeline_definition(definition, wait=True)
    run_id = result["run_id"]
    assert bujang._pipeline_submissions[run_id]["status"] == "submitted", bujang._pipeline_submissions[run_id]

    run = json.load(open(os.path.join(bujang.run_folder(run_id), "pipeline.json")))
    steps = run["definition"]["jobs"]
    assert [s["slurm_jobid"] for s in steps] == ["4242", "4242"]
    assert steps[1]["after"] == ["0.run"]
    cmds = [t for p, t in runner.uploads if p.endswith("/cmd.sh")]
    assert "--dependency=afterok:4242" in cmds[1]
    assert os.path.islink(os.path.join(bujang.run_folder(run_id), "0.run"))


def test_pipeline_run_keeps_its_template(bujang, runner):
    """The runs of a saved pipeline name it (`template`): the UI lists the runs of each pipeline"""
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    run_id = bujang.run_pipeline_definition(definition, wait=True, template="simple")["run_id"]

    run = json.load(open(os.path.join(bujang.run_folder(run_id), "pipeline.json")))
    assert run["template"] == "simple"
    bujang._pipeline_submissions.clear()  # as after a restart: read back from pipeline.json
    assert [(r["run_id"], r["template"]) for r in bujang.pipeline_runs()] == [(run_id, "simple")]

    # a definition sent as is has none
    other = bujang.run_pipeline_definition(definition, wait=True)["run_id"]
    assert {r["run_id"]: r["template"] for r in bujang.pipeline_runs()}[other] is None

    started = bujang.pipeline_run_template("simple")
    assert started["template"] == "simple"
    assert bujang._pipeline_submissions[started["run_id"]]["template"] == "simple"


def test_pipeline_runs_show_the_last_known_state(bujang, runner, monkeypatch):
    """The runs list carries the state of the jobs of each run, saved when its status was last read"""
    with open(bujang.templates.find_pipeline("simple")) as fp:
        definition = json.load(fp)
    run_id = bujang.run_pipeline_definition(definition, wait=True, template="simple")["run_id"]
    bujang._pipeline_submissions.clear()
    assert bujang.pipeline_runs()[0]["state"] is None

    monkeypatch.setattr(bujang, "_fetch_run_status", lambda rid, run: {"state": "completed", "steps": [], "log": ""})
    assert bujang.pipeline_run_status(run_id)["state"] == "completed"
    assert bujang.pipeline_runs()[0]["state"] == "completed"


def test_book_keeping_removes_finished_jobs(bujang, runner, tmp_path):
    folder = tmp_path / "cache" / "jobs" / "done_job" / "meta"
    folder.mkdir(parents=True)
    (folder / "cluster.txt").write_text("alpha")
    (folder / "job_id.txt").write_text("9")
    runner.rules.insert(0, (r"for d in", "done_job -\ntrain_aaaa1111 -\n"))

    bujang.book_keeping()
    removed = [c for c in runner.calls if c[0] == "remote" and "rm -rf" in c[2]]
    assert len(removed) == 1 and "done_job" in removed[0][2]


def test_state_helpers():
    assert S.is_acc_terminal({"state": {"current": ["COMPLETED"]}})
    assert not S.is_acc_terminal([])
    assert S.parse_comment("a=1;b=2;junk") == {"a": "1", "b": "2"}
    assert S.generate_unique_job_name({"job_name": "x"}).startswith("x_")
    assert S.parse_sbatch_args(["--nodes=2", "--exclusive", "--gpus=4", "-w cn1"]) == {
        "nodes": 2,
        "exclusive": True,
        "extra": ["--gpus=4"],
        "nodelist": "cn1",
    }
    assert S.ssh_state_as_slurm("DEPENDENCY_FAILED") == "CANCELLED"


def test_belongs_to_job(bujang):
    assert bujang.belongs_to_job("a", {"comment": "jr_job_id=a"})
    assert not bujang.belongs_to_job("a", {"comment": "jr_job_id=b"})
    assert not bujang.belongs_to_job("a", {"cluster": "beta"})  # default cluster is alpha


def test_cleanup_cli(tmp_path):
    data = tmp_path / "data"
    old = time.time() - 30 * 86400
    for name, files in {
        "empty": {},
        "stub": {"output/r.yaml": "version: 1\n"},
        "full": {"output/r.yaml": "bench: 1\n"},
    }.items():
        (data / name).mkdir(parents=True)
        for rel, text in files.items():
            (data / name / rel).parent.mkdir(parents=True, exist_ok=True)
            (data / name / rel).write_text(text)
        (data / name / "cmd.sh").write_text("sbatch")
        os.utime(data / name / "cmd.sh", (old, old))

    assert inspect_run(str(data), "full").has_data
    assert not inspect_run(str(data), "stub").has_data
    assert main(["cleanup", "--data-dir", str(data), "--dry-run"]) == 0
    assert sorted(os.listdir(data)) == ["empty", "full", "stub"]
    assert main(["cleanup", "--data-dir", str(data), "--yes"]) == 0
    assert sorted(os.listdir(data)) == ["full"]


def test_standalone_app(tmp_path, monkeypatch):
    from bujang.cli.serve import app as app_module

    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>bujang</html>")
    (static / "assets" / "a.js").write_text("js")
    monkeypatch.setattr(app_module, "_BUNDLED_STATIC", static)

    bujang = make_bujang(tmp_path / "b")
    with TestClient(app_module.create_app(bujang=bujang, start=False)) as client:
        assert [c["name"] for c in client.get("/api/slurm/clusters").json()] == ["alpha", "beta"]
        assert client.get("/jobs/submit").text == "<html>bujang</html>"
        assert client.get("/assets/a.js").text == "js"
        assert client.get("/api/unknown").status_code == 404


class FakeProc:
    def __init__(self, cmd, cwd=None, env=None, **kwargs):
        self.cmd, self.cwd, self.env = cmd, cwd, env
        self.stdout = None
        self.code = None
        self.signals = []
        FakeProc.started.append(self)

    def poll(self):
        return self.code

    def send_signal(self, sig):
        self.signals.append(sig)
        self.code = -sig

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


def test_dev_starts_both_and_stops_on_exit(tmp_path, monkeypatch):
    import subprocess

    from bujang.cli import dev

    ui = tmp_path / "ui"
    (ui / "node_modules").mkdir(parents=True)
    (ui / "package.json").write_text("{}")

    FakeProc.started = []
    monkeypatch.setattr(dev.shutil, "which", lambda name: "/usr/bin/npm")
    monkeypatch.setattr(subprocess, "Popen", FakeProc)

    # the api dies: the ui is stopped and the exit code is not zero
    def sleep(_):
        FakeProc.started[0].code = 3

    monkeypatch.setattr(dev.time, "sleep", sleep)
    monkeypatch.delenv("BUJANG_CONFIG", raising=False)

    code = dev.run_dev("127.0.0.1", 8123, 5199, ["conf.yaml"], "mila", ui_dir=ui)
    assert code == 3

    api, front = FakeProc.started
    assert api.cmd[1:4] == ["-m", "uvicorn", "bujang.cli.serve.app:create_app"]
    assert "--reload" in api.cmd and api.cmd[-4:] == ["--host", "127.0.0.1", "--port", "8123"]
    assert front.cmd == ["/usr/bin/npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", "5199", "--strictPort"]
    assert front.cwd == ui
    assert front.env["BUJANG_API"] == "http://127.0.0.1:8123"
    assert api.env["BUJANG_CONFIG"] == os.path.abspath("conf.yaml") and api.env["BUJANG_PLUGINS"] == "mila"
    assert front.signals, "the ui was not stopped"


def test_dev_without_checkout(tmp_path, capsys):
    from bujang.cli import dev

    assert dev.run_dev(ui_dir=tmp_path / "missing") == 2
    assert "source checkout" in capsys.readouterr().err


def test_dev_runs_npm_install(tmp_path, monkeypatch):
    import subprocess

    from bujang.cli import dev

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package.json").write_text("{}")
    calls = []
    monkeypatch.setattr(dev.shutil, "which", lambda name: "npm")
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd) or subprocess.CompletedProcess(cmd, 1))
    assert dev.run_dev(ui_dir=ui) == 1
    assert calls == [["npm", "install"]]
