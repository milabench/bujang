"""bujang.server.fakeslurm: the jobs run on this machine, its API and shims; a `local` cluster driven by bujang."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from bujang import fakeslurm_shim
from bujang.server import fakeslurm as F
from bujang.server.migration import move_fake_slurm_jobs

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


@pytest.fixture
def fs(tmp_path, slurm):
    """A fake slurm on $BUJANG_FAKE_SLURM_DB, its scheduler running"""
    fake = F.FakeSlurm()
    fake.start()
    yield fake
    fake.stop()


def _submit(fs, *argv) -> int:
    out = fs.sbatch(list(argv))
    return int(out.split()[-1])


def _wait(fs, job_id, states=F.FINAL, timeout=20.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        job = fs.load(job_id)
        # a final state with its end recorded (the scheduler records the exit code of a cancelled job)
        if job and job["state"] in states and (states is not F.FINAL or job["exit_code"] is not None or not job["pid"]):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} still {fs.load(job_id)['state']}")


def test_sbatch_runs_the_script(fs, slurm):
    (slurm / "job.sh").write_text(
        "#!/bin/bash\n#SBATCH --job-name=first\n#SBATCH --output=logs/out-%x-%j.log\n#SBATCH --comment=jr_job_id=abc\n"
        'echo "$SLURM_JOB_ID $SLURM_JOB_NAME $1 $(pwd)"\necho oops >&2\n'
    )
    job_id = _submit(fs, "job.sh", "arg1")
    job = _wait(fs, job_id)
    assert job["state"] == "COMPLETED" and job["exit_code"] == 0 and job["comment"] == "jr_job_id=abc"
    log = (slurm / "logs" / f"out-first-{job_id}.log").read_text()
    assert log == f"{job_id} first arg1 {slurm}\noops\n"

    # the command line wins over #SBATCH
    other = _submit(fs, "--job-name=cli", "--error=err.log", "job.sh")
    _wait(fs, other)
    assert fs.load(other)["name"] == "cli" and (slurm / "err.log").read_text() == "oops\n"
    assert fs.sbatch(["--parsable", "--wrap", "true"]).strip().isdigit()


def test_dependencies(fs, slurm):
    ok = _submit(fs, "--wrap", "sleep 0.3")
    bad = _submit(fs, f"--dependency=afterok:{ok}", "--wrap", "exit 3")
    never = _submit(fs, f"--dependency=afterok:{bad}", "--wrap", "echo never")
    anyway = _submit(fs, f"--dependency=afterany:{bad}", "--wrap", "echo anyway")
    rescue = _submit(fs, f"--dependency=afternotok:{bad}", "--wrap", "echo rescue")

    assert fs.load(bad)["state"] == "PENDING" and fs.load(bad)["reason"] == "Dependency"
    assert _wait(fs, bad)["state"] == "FAILED" and fs.load(bad)["exit_code"] == 3
    assert fs.load(bad)["start_time"] >= fs.load(ok)["end_time"]
    assert _wait(fs, never) | {} and fs.load(never)["state"] == "CANCELLED"
    assert fs.load(never)["reason"] == "DependencyNeverSatisfied" and fs.load(never)["start_time"] is None
    assert _wait(fs, anyway)["state"] == "COMPLETED" and _wait(fs, rescue)["state"] == "COMPLETED"

    with pytest.raises(F.SlurmError, match="dependency"):
        fs.sbatch(["--dependency=afterok:999", "--wrap", "true"])


def test_hold_and_release(fs, slurm):
    job_id = _submit(fs, "--hold", "--wrap", "echo released")
    time.sleep(0.3)
    assert fs.squeue(["-h", "-o", "%i|%T|%r", "-j", str(job_id)]) == f"{job_id}|PENDING|JobHeldUser\n"
    fs.scontrol(["release", str(job_id)])
    assert _wait(fs, job_id)["state"] == "COMPLETED"
    with pytest.raises(F.SlurmError, match="not pending"):
        fs.scontrol(["release", str(job_id)])


def test_priority(slurm):
    """The pending jobs start by priority (priority - nice), then in the order of their ids"""
    fs = F.FakeSlurm(max_running=1)
    blocker = _submit(fs, "--hold", "--wrap", "true")
    low = _submit(fs, "--nice=50", "--wrap", "true")
    mid = _submit(fs, "--wrap", "true")
    high = _submit(fs, "--priority", "5000", "--wrap", "true")
    last = _submit(fs, "--wrap", "true")
    fmt = ["-h", "-o", "%i %Q %y"]
    assert fs.squeue([*fmt, "-j", f"{low},{high}"]) == f"{low} 950 50\n{high} 5000 0\n"

    fs.scontrol(["update", f"JobId={last}", "Priority=6000"])
    fs.scontrol(["top", str(mid)])
    assert fs.load(mid)["priority"] == 6001
    fs.scontrol(["update", f"jobid={low}", "nice=-10"])
    order = []
    end = time.time() + 20
    while len(order) < 4 and time.time() < end:
        fs.tick()
        started = [j["job_id"] for j in fs.all_jobs() if j["state"] == F.RUNNING and j["job_id"] not in order]
        if started:
            order.extend(started)
            reasons = sorted(j["reason"] for j in fs.all_jobs() if j["state"] == F.PENDING and not j["held"])
            assert reasons == ["Priority"] * (len(reasons) - 1) + ["Resources"] * bool(reasons)
        time.sleep(0.05)
    assert order == [mid, last, high, low]
    assert '"priority": {"set": true, "infinite": false, "number": 1010}' in json.dumps(F.job_json(fs.load(low)))
    assert "Priority=1010 Nice=-10" in fs.scontrol(["show", "job", str(low)])

    with pytest.raises(F.SlurmError, match="not pending"):
        fs.scontrol(["update", f"JobId={low}", "Priority=1"])
    with pytest.raises(F.SlurmError, match="not supported"):
        fs.scontrol(["update", f"JobId={blocker}", "TimeLimit=10"])
    with pytest.raises(F.SlurmError, match="Invalid priority"):
        fs.sbatch(["--priority=high", "--wrap", "true"])
    fs.scancel([str(blocker)])
    fs.close()


def test_cancel_and_timeout(fs, slurm):
    running = _submit(fs, "--wrap", "sleep 30")
    _wait(fs, running, {"RUNNING"})
    pid = fs.load(running)["pid"]
    fs.scancel([str(running)])
    job = _wait(fs, running)
    assert job["state"] == "CANCELLED" and job["signal"] == signal.SIGTERM
    with pytest.raises(ProcessLookupError):
        os.killpg(pid, 0)

    pending = _submit(fs, "--hold", "--wrap", "true")
    fs.scancel([str(pending)])
    assert _wait(fs, pending)["state"] == "CANCELLED"

    slow = _submit(fs, "--time=0:1", "--wrap", "sleep 30")
    assert _wait(fs, slow, timeout=15)["state"] == "TIMEOUT"
    assert fs.sacct(["-n", "-P", "-o", "JobID,State,Timelimit", "-j", str(slow)]) == f"{slow}|TIMEOUT|00:01:00\n"


def test_a_new_server_takes_the_jobs_over(fs, slurm):
    running = _submit(fs, "--wrap", "sleep 1; exit 4")
    _wait(fs, running, {"RUNNING"})
    fs.stop()
    fs._procs.clear()  # this server is gone: the job is no child of the next one
    pending = _submit(fs, "--wrap", "echo later")

    other = F.FakeSlurm()
    other.start()
    try:
        job = _wait(other, running, timeout=10)
        assert job["state"] == "FAILED" and job["exit_code"] == 4
        assert _wait(other, pending)["state"] == "COMPLETED"
        assert (slurm / f"slurm-{pending}.out").read_text() == "later\n"
        # a job started without its pid recorded (the server died while starting it) failed
        lost = _submit(other, "--hold", "--wrap", "true")
        other.update(lost, state="RUNNING", held=False, start_time=time.time() - 3600)
        assert _wait(other, lost)["state"] == "NODE_FAIL"
    finally:
        other.stop()


def test_json_outputs(fs, slurm):
    job_id = _submit(fs, "--comment=jr_job_id=xyz;a=1", "--time=10", "--wrap", "true")
    _wait(fs, job_id)
    [acc] = json.loads(fs.sacct(["--json", "-j", str(job_id)]))["jobs"]
    assert acc["state"] == {"current": ["COMPLETED"], "reason": "None"}
    assert acc["comment"]["job"] == "jr_job_id=xyz;a=1" and acc["exit_code"]["return_code"]["number"] == 0
    assert acc["time"]["limit"]["number"] == 10

    [info] = json.loads(fs.scontrol(["show", "job", "--json", str(job_id)]))["jobs"]
    assert info["job_state"] == ["COMPLETED"] and info["batch_host"] and info["time_limit"]["number"] == 10
    # squeue only lists jobs that are not over
    assert json.loads(fs.squeue(["--json", "-u", "me"]))["jobs"] == []
    assert fs.sinfo(["-h"]).startswith("local*")

    from bujang.server import slurm as S

    assert S.parse_comment(info["comment"]).get("jr_job_id") == "xyz"
    assert S.is_acc_terminal(acc)


def test_errors(fs, slurm):
    with pytest.raises(F.SlurmError, match="arrays"):
        fs.sbatch(["--array=1-3", "--wrap", "true"])
    with pytest.raises(F.SlurmError, match="Unable to open"):
        fs.sbatch(["missing.sh"])
    with pytest.raises(F.SlurmError, match="Invalid job id"):
        fs.scancel(["12345"])


@contextmanager
def _serving(app):
    """`app` served by uvicorn from a thread: its URL"""
    uvicorn = pytest.importorskip("uvicorn")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    end = time.time() + 10
    while not server.started and time.time() < end:
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(5)
        sock.close()


def _fakeslurm_app(server):
    fastapi = pytest.importorskip("fastapi")
    from bujang.server.fakeslurm_api import create_fakeslurm_router

    app = fastapi.FastAPI()
    app.include_router(create_fakeslurm_router(server))
    return app


def test_execute_in_the_callers_folder(fs, slurm, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "job.sh").write_text('#!/bin/bash\necho "$PWD $FROM_CALLER"\n')
    env = {**os.environ, "FROM_CALLER": "x"}
    code, out, err = fs.execute("sbatch", ["--parsable", "job.sh"], cwd=str(other), env=env)
    assert code == 0 and err == ""
    job_id = int(out)
    _wait(fs, job_id)
    assert (other / f"slurm-{job_id}.out").read_text() == f"{other} x\n"
    assert fs.execute("scancel", ["999"])[0] == 1 and fs.execute("nope", [])[0] == 2
    assert fs.execute("sbatch", [])[0] == 1
    with pytest.raises(F.NeedsStdin):
        fs.execute("sbatch", [], ask_stdin=True)


def test_shims_forward_to_the_server(fs, slurm, tmp_path):
    from bujang.server.fakeslurm_api import FakeSlurmServer

    server = FakeSlurmServer(os.environ["BUJANG_FAKE_SLURM_DB"])
    with _serving(_fakeslurm_app(server)) as url:
        bin_dir = fakeslurm_shim.write_shims(str(tmp_path / "bin"), url=f"{url}/api/fakeslurm")
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FROM_SHIM": "env"}
        # the job runs in the folder and with the environment of the caller, not the server's
        out = subprocess.run(
            ["sbatch", "--wrap", "echo shim $FROM_SHIM"], env=env, capture_output=True, text=True, check=True
        )
        job_id = int(out.stdout.split()[-1])
        _wait(fs, job_id)
        assert (slurm / f"slurm-{job_id}.out").read_text() == "shim env\n"
        piped = subprocess.run(["sbatch"], input="#!/bin/bash\necho piped\n", env=env, capture_output=True, text=True)
        assert piped.returncode == 0, piped.stderr
        listed = subprocess.run(
            ["sacct", "-n", "-P", "-o", "State", "-j", str(job_id)], env=env, capture_output=True, text=True
        )
        assert listed.stdout == "COMPLETED\n"
        failed = subprocess.run(["scancel", "424242"], env=env, capture_output=True, text=True)
        assert failed.returncode == 1 and "Invalid job id" in failed.stderr
        # a pipe left open is not read: sbatch with a script does not wait for it
        held_open = dict(env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        with subprocess.Popen(["sbatch", "--wrap", "true"], **held_open) as p:
            assert p.wait(timeout=10) == 0

        from bujang.cli import main

        os.environ["BUJANG_FAKE_SLURM_URL"] = f"{url}/api/fakeslurm"
        try:
            assert main(["slurm", "sacct", "-n", "-P", "-o", "State", "-j", str(job_id)]) == 0
        finally:
            del os.environ["BUJANG_FAKE_SLURM_URL"]

    # no server: a clear error
    gone = subprocess.run(["squeue"], env=env, capture_output=True, text=True)
    assert gone.returncode == 1 and "not reachable" in gone.stderr
    bare = fakeslurm_shim.write_shims(str(tmp_path / "bare"))
    assert fakeslurm_shim.DEFAULT_URL in (Path(bare) / "squeue").read_text()


def test_the_api(fs, slurm, tmp_path):
    from bujang.server.fakeslurm_api import FakeSlurmServer, fakeslurm_blueprint

    enabled = [True]
    server = FakeSlurmServer(str(tmp_path / "api.db"), enabled=lambda: enabled[0])
    testclient = pytest.importorskip("fastapi.testclient")
    flask = pytest.importorskip("flask")
    app = flask.Flask("t")
    app.register_blueprint(fakeslurm_blueprint(server))
    clients = [testclient.TestClient(_fakeslurm_app(server)), app.test_client()]
    for client in clients:
        reply = client.post("/api/fakeslurm/sbatch", json={"args": ["--parsable", "--wrap", "true"], "cwd": str(slurm)})
        data = reply.json() if callable(reply.json) else reply.json  # starlette / flask
        assert reply.status_code == 200 and data["returncode"] == 0 and data["stdout"].strip().isdigit()
        assert client.post("/api/fakeslurm/rm", json={}).status_code == 404
        assert client.post("/api/fakeslurm/squeue", json={"args": "-h"}).status_code == 400
    # its own database, not $BUJANG_FAKE_SLURM_DB
    assert (tmp_path / "api.db").exists() and fs.all_jobs() == []
    enabled[0] = False
    assert all(c.post("/api/fakeslurm/squeue", json={}).status_code == 404 for c in clients)
    server.stop()


def test_standalone_app_and_bujang_serve(fs, slurm, tmp_path):
    testclient = pytest.importorskip("fastapi.testclient")
    from bujang.server.fakeslurm_api import create_app

    client = testclient.TestClient(create_app())
    reply = client.post("/api/fakeslurm/sinfo", json={"args": ["-h"]})
    assert reply.status_code == 200 and reply.json()["stdout"].startswith("local*")

    from conftest import make_bujang

    from bujang.cli.serve import app as serve_app

    on = serve_app.create_app(
        bujang=make_bujang(tmp_path / "on"), start=False, mcp=False, mcp_url="http://h:1", fake_slurm=True
    )
    assert on.state.bujang.server_info["fake_slurm"]["mounted"]
    assert on.state.bujang.fake_slurm.database == os.path.join(on.state.bujang.local_cache, "fakeslurm.db")
    with testclient.TestClient(on) as c:
        empty = {"returncode": 0, "stdout": "", "stderr": ""}
        assert c.post("/api/fakeslurm/squeue", json={"args": ["-h"]}).json() == empty
        assert "/api/fakeslurm/{command}" not in c.get("/openapi.json").json()["paths"]
    # off by default
    off = serve_app.create_app(bujang=make_bujang(tmp_path / "off"), start=False, mcp=False)
    with testclient.TestClient(off) as c:
        assert c.post("/api/fakeslurm/squeue", json={}).status_code in (404, 405)


def test_import_jobs_keeps_the_ids(fs, slurm, tmp_path):
    old = tmp_path / "state.db"
    db = sqlite3.connect(old)
    db.execute("CREATE TABLE slurm_jobs (job_id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)")
    db.execute("INSERT INTO slurm_jobs VALUES (41, ?)", (json.dumps({"job_id": 41, "state": "COMPLETED"}),))
    db.commit()
    db.close()
    assert move_fake_slurm_jobs(str(old), fs) == 1 and fs.load(41)["state"] == "COMPLETED"
    assert _submit(fs, "--hold", "--wrap", "true") == 42
    assert move_fake_slurm_jobs(str(old), fs) == 0


#
# A local cluster driven by bujang
#
@pytest.fixture
def local_bujang(tmp_path, monkeypatch):
    if shutil.which("rsync") is None or shutil.which("scp") is None:
        pytest.skip("needs rsync and scp")
    monkeypatch.setattr(F, "POLL", 0.05)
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
    # the fake slurm server the shims of the local shell forward to
    with _serving(_fakeslurm_app(bujang.fake_slurm)) as url:
        bujang.serve_fake_slurm(f"{url}/api/fakeslurm")
        yield bujang
    bujang.stop()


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


#
# One job at a time, and the idle command
#
def test_one_job_at_a_time(fs, slurm):
    assert fs.max_running == 1
    first = _submit(fs, "--wrap", "sleep 0.5")
    second = _submit(fs, "--wrap", "true")
    _wait(fs, first, {"RUNNING"})
    time.sleep(0.2)
    assert fs.load(second)["state"] == "PENDING" and fs.load(second)["reason"] == "Resources"
    assert _wait(fs, second)["state"] == "COMPLETED"
    assert fs.load(second)["start_time"] >= fs.load(first)["end_time"]

    # a held job does not take the machine: the next one runs
    held = _submit(fs, "--hold", "--wrap", "true")
    after = _submit(fs, "--wrap", "true")
    assert _wait(fs, after)["state"] == "COMPLETED" and fs.load(held)["state"] == "PENDING"
    fs.scancel([str(held)])


def test_no_limit(slurm):
    fake = F.FakeSlurm(max_running=0)
    fake.start()
    try:
        jobs = [_submit(fake, "--wrap", "sleep 1") for _ in range(3)]
        for job in jobs:
            _wait(fake, job, {"RUNNING"})
    finally:
        for job in jobs:
            _wait(fake, job)
        fake.stop()


def test_idle_command(slurm, tmp_path):
    marker = tmp_path / "idle-ran"
    # the idle command records its start, and its SIGTERM
    command = f"trap 'echo stopped >> {marker}; exit 0' TERM; echo started >> {marker}; while true; do sleep 0.05; done"
    fake = F.FakeSlurm(idle_command=command, idle_delay=0.2, idle_grace=5)
    fake.start()
    try:
        end = time.time() + 10
        while not fake.idle.alive() and time.time() < end:
            time.sleep(0.05)
        idle_pid = fake.idle.pid()
        assert idle_pid and marker.read_text() == "started\n"

        # a job: the idle command is stopped first, then the job runs, then it starts again
        job = _submit(fake, "--wrap", f"cat {marker}")
        assert _wait(fake, job)["state"] == "COMPLETED"
        assert (slurm / f"slurm-{job}.out").read_text() == "started\nstopped\n"
        with pytest.raises(ProcessLookupError):
            os.killpg(idle_pid, 0)
        end = time.time() + 10
        while not fake.idle.alive() and time.time() < end:
            time.sleep(0.05)
        assert fake.idle.alive() and fake.idle.pid() != idle_pid
    finally:
        fake.stop()
    # the scheduler stops it on its way out
    assert not fake.idle.alive() and not os.path.exists(fake.idle.pid_file)
    assert marker.read_text() == "started\nstopped\nstarted\nstopped\n"
