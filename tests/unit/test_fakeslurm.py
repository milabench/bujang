"""bujang.fakeslurm: the jobs run on this machine; and a `local` cluster driven by bujang."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from bujang import fakeslurm as F

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@pytest.fixture
def slurm(tmp_path, monkeypatch):
    monkeypatch.setenv("BUJANG_FAKE_SLURM_DB", str(tmp_path / "state" / "slurm.db"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache-home"))
    monkeypatch.setenv("BUJANG_FAKE_SLURM_POLL", "0.05")
    monkeypatch.setattr(F, "POLL", 0.05)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def _submit(*argv) -> int:
    out = F.sbatch(list(argv))
    return int(out.split()[-1])


def _wait(job_id, states=F.FINAL, timeout=20.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        job = F.load(job_id)
        if job and job["state"] in states:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} still {F.load(job_id)['state']}")


def test_sbatch_runs_the_script(slurm):
    (slurm / "job.sh").write_text(
        "#!/bin/bash\n#SBATCH --job-name=first\n#SBATCH --output=logs/out-%x-%j.log\n#SBATCH --comment=jr_job_id=abc\n"
        'echo "$SLURM_JOB_ID $SLURM_JOB_NAME $1 $(pwd)"\necho oops >&2\n'
    )
    job_id = _submit("job.sh", "arg1")
    job = _wait(job_id)
    assert job["state"] == "COMPLETED" and job["exit_code"] == 0 and job["comment"] == "jr_job_id=abc"
    log = (slurm / "logs" / f"out-first-{job_id}.log").read_text()
    assert log == f"{job_id} first arg1 {slurm}\noops\n"

    # the command line wins over #SBATCH
    other = _submit("--job-name=cli", "--error=err.log", "job.sh")
    _wait(other)
    assert F.load(other)["name"] == "cli" and (slurm / "err.log").read_text() == "oops\n"
    assert F.sbatch(["--parsable", "--wrap", "true"]).strip().isdigit()


def test_dependencies(slurm):
    ok = _submit("--wrap", "sleep 0.3")
    bad = _submit(f"--dependency=afterok:{ok}", "--wrap", "exit 3")
    never = _submit(f"--dependency=afterok:{bad}", "--wrap", "echo never")
    anyway = _submit(f"--dependency=afterany:{bad}", "--wrap", "echo anyway")
    rescue = _submit(f"--dependency=afternotok:{bad}", "--wrap", "echo rescue")

    assert F.load(bad)["state"] == "PENDING" and F.load(bad)["reason"] == "Dependency"
    assert _wait(bad)["state"] == "FAILED" and F.load(bad)["exit_code"] == 3
    assert F.load(bad)["start_time"] >= F.load(ok)["end_time"]
    assert _wait(never) | {} and F.load(never)["state"] == "CANCELLED"
    assert F.load(never)["reason"] == "DependencyNeverSatisfied" and F.load(never)["start_time"] is None
    assert _wait(anyway)["state"] == "COMPLETED" and _wait(rescue)["state"] == "COMPLETED"

    with pytest.raises(F.SlurmError, match="dependency"):
        F.sbatch(["--dependency=afterok:999", "--wrap", "true"])


def test_hold_and_release(slurm):
    job_id = _submit("--hold", "--wrap", "echo released")
    time.sleep(0.3)
    assert F.squeue(["-h", "-o", "%i|%T|%r", "-j", str(job_id)]) == f"{job_id}|PENDING|JobHeldUser\n"
    F.scontrol(["release", str(job_id)])
    assert _wait(job_id)["state"] == "COMPLETED"
    with pytest.raises(F.SlurmError, match="not pending"):
        F.scontrol(["release", str(job_id)])


def test_cancel_and_timeout(slurm):
    running = _submit("--wrap", "sleep 30")
    _wait(running, {"RUNNING"})
    pid = F.load(running)["pid"]
    F.scancel([str(running)])
    job = _wait(running)
    assert job["state"] == "CANCELLED" and job["signal"] == signal.SIGTERM
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)

    pending = _submit("--hold", "--wrap", "true")
    F.scancel([str(pending)])
    assert _wait(pending)["state"] == "CANCELLED"

    slow = _submit("--time=0:1", "--wrap", "sleep 30")
    assert _wait(slow, timeout=15)["state"] == "TIMEOUT"
    assert F.sacct(["-n", "-P", "-o", "JobID,State,Timelimit", "-j", str(slow)]) == f"{slow}|TIMEOUT|00:01:00\n"


def test_a_dead_waiter_is_a_node_failure(slurm):
    job_id = _submit("--hold", "--wrap", "true")
    waiter = F.load(job_id)["waiter_pid"]
    os.kill(waiter, signal.SIGKILL)
    time.sleep(0.3)
    assert [j["state"] for j in F.all_jobs() if j["job_id"] == job_id] == ["NODE_FAIL"]


def test_json_outputs(slurm):
    job_id = _submit("--comment=jr_job_id=xyz;a=1", "--time=10", "--wrap", "true")
    _wait(job_id)
    [acc] = json.loads(F.sacct(["--json", "-j", str(job_id)]))["jobs"]
    assert acc["state"] == {"current": ["COMPLETED"], "reason": "None"}
    assert acc["comment"]["job"] == "jr_job_id=xyz;a=1" and acc["exit_code"]["return_code"]["number"] == 0
    assert acc["time"]["limit"]["number"] == 10

    [info] = json.loads(F.scontrol(["show", "job", "--json", str(job_id)]))["jobs"]
    assert info["job_state"] == ["COMPLETED"] and info["batch_host"] and info["time_limit"]["number"] == 10
    # squeue only lists jobs that are not over
    assert json.loads(F.squeue(["--json", "-u", "me"]))["jobs"] == []
    assert F.sinfo(["-h"]).startswith("local*")

    from bujang.server import slurm as S

    assert S.parse_comment(info["comment"]).get("jr_job_id") == "xyz"
    assert S.is_acc_terminal(acc)


def test_errors(slurm):
    with pytest.raises(F.SlurmError, match="arrays"):
        F.sbatch(["--array=1-3", "--wrap", "true"])
    with pytest.raises(F.SlurmError, match="Unable to open"):
        F.sbatch(["missing.sh"])
    with pytest.raises(F.SlurmError, match="Invalid job id"):
        F.scancel(["12345"])


def test_shims_and_cli(slurm, tmp_path):
    bin_dir = F.write_shims(str(tmp_path / "bin"))
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    out = subprocess.run(["sbatch", "--wrap", "echo shim"], env=env, capture_output=True, text=True, check=True)
    job_id = int(out.stdout.split()[-1])
    _wait(job_id)
    assert (slurm / f"slurm-{job_id}.out").read_text() == "shim\n"
    piped = subprocess.run(["sbatch"], input="#!/bin/bash\necho piped\n", env=env, capture_output=True, text=True)
    assert piped.returncode == 0, piped.stderr

    from bujang.cli import main

    assert main(["slurm", "sacct", "-n", "-P", "-o", "State", "-j", str(job_id)]) == 0


#
# A local cluster driven by bujang
#
@pytest.fixture
def local_bujang(tmp_path, monkeypatch):
    if shutil.which("rsync") is None or shutil.which("scp") is None:
        pytest.skip("needs rsync and scp")
    monkeypatch.setenv("BUJANG_FAKE_SLURM_POLL", "0.05")
    monkeypatch.delenv("BUJANG_FAKE_SLURM_DB", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache-home"))
    from bujang import Bujang, BujangConfig

    scripts = tmp_path / "scripts" / "here"
    scripts.mkdir(parents=True)
    (scripts / "step.sh").write_text('#!/bin/bash\necho "step $MESSAGE"\n')
    bujang = Bujang(
        BujangConfig(
            local_cache=str(tmp_path / "cache"),
            plugins=[],
            user_config_dir=None,
            clusters={"here": {"ssh": "local"}},
            profiles={"tiny": {"cluster": "here", "args": ["--time=0:05:00"]}},
            cluster_scripts=str(tmp_path / "scripts"),
            secrets_dir=str(tmp_path / "secrets"),
            book_keeping_interval=0,
            scheduled_jobs=False,
        )
    )
    return bujang


def _sacct_state(bujang, job_id):
    out = bujang.remote_command("local", f"'sacct -n -P -X -o State -j {job_id}'")
    return out["stdout"].strip()


def _wait_state(bujang, job_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        state = _sacct_state(bujang, job_id)
        if state in F.FINAL:
            return state
        time.sleep(0.1)
    raise AssertionError(f"slurm job {job_id}: {_sacct_state(bujang, job_id)}")


def test_local_cluster_end_to_end(local_bujang):
    bujang = local_bujang
    cluster = bujang.clusters["here"]
    assert cluster.remote_folder == os.path.join(bujang.local_cache, ".cluster") and not cluster.proxy
    assert bujang.status() == {"status": "online"}

    script = "#!/bin/bash\n# {START}\necho hi from $SLURM_JOB_ID\nmkdir -p output && echo 42 > output/answer\n# {END}\n"
    result = bujang.submit_slurm({"cluster": "here", "script": script, "sbatch_args": ["--time=1"], "experiment": "e"})
    assert result["success"], result
    assert _wait_state(bujang, result["job_id"]) == "COMPLETED"

    bujang.book_keeping()
    job = Path(bujang.jobs_folder) / result["jr_job_id"]
    assert (job / "log.stdout").read_text().startswith(f"hi from {result['job_id']}")
    assert (job / "output" / "answer").read_text() == "42\n"
    # the hooks ran here: scontrol snapshot at start, the epilogue without ssh
    assert (job / "meta" / "job_info.json").exists() and "exit_code=0" in (job / "meta" / "epilogue.txt").read_text()
    # finished and copied: gone from the "remote" folder
    assert not os.path.exists(os.path.join(cluster.remote_folder, result["jr_job_id"]))
    assert (Path(bujang.local_cache) / "experiments" / "e" / result["jr_job_id"]).is_symlink()


def test_local_cluster_pipeline(local_bujang):
    bujang = local_bujang
    definition = {
        "type": "pipeline",
        "name": "two",
        "definition": {
            "type": "sequential",
            "name": "S",
            "jobs": [
                {"type": "job", "script": "step.sh", "profile": "here/tiny", "env": {"MESSAGE": "one"}},
                {"type": "job", "script": "step.sh", "profile": "here/tiny", "env": {"MESSAGE": "two"}},
            ],
        },
    }
    run_id = bujang.run_pipeline_definition(definition, wait=True)["run_id"]
    assert bujang._pipeline_submissions[run_id]["status"] == "submitted", bujang._pipeline_submissions[run_id]
    steps = json.loads((Path(bujang.run_folder(run_id)) / "pipeline.json").read_text())["definition"]["jobs"]
    first, second = (s["slurm_jobid"] for s in steps)
    assert _wait_state(bujang, second) == "COMPLETED" and _sacct_state(bujang, first) == "COMPLETED"

    status = bujang.pipeline_run_status(run_id)
    assert status["state"] == "completed", status
