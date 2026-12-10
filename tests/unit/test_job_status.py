"""The periodic status check of a cluster (job status:<cluster>): the jobs that are not over are asked
about without a page open, so a cluster whose jobs ended stops being synced"""

import os
import time

from conftest import make_bujang

from bujang.server import slurm as S


def job(bujang, jr, cluster="alpha", slurm_id=None, ssh_state=None):
    folder = os.path.join(bujang.jobs_folder, jr)
    meta = os.path.join(folder, "meta")
    os.makedirs(meta)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write(cluster)
    if slurm_id:
        with open(os.path.join(meta, "job_id.txt"), "w") as fp:
            fp.write(str(slurm_id))
    if ssh_state:
        with open(os.path.join(meta, "executor.txt"), "w") as fp:
            fp.write("ssh dm1")
        with open(os.path.join(meta, "state"), "w") as fp:
            fp.write(ssh_state)
    return folder


def unsettled(bujang):
    return {r["jr_job_id"] for r in bujang.state.unsettled_jobs("alpha", default=True)}


def test_ended_jobs_settle_without_a_page(tmp_path):
    bujang = make_bujang(tmp_path, default_cluster="alpha")
    runner = bujang.runner
    # sacct says 101 is over; a step whose runner died; a step that runs; a failed submission, 2 days old
    job(bujang, "train_aaaa1111", slurm_id=101)
    job(bujang, "merge_bbbb2222", ssh_state="PENDING")
    job(bujang, "copy_cccc3333", ssh_state="RUNNING")
    broken = job(bujang, "broken_dddd4444")
    runner.rules.insert(0, (r"runner\.pid", "merge_bbbb2222 LOST dead\ncopy_cccc3333 RUNNING alive\n"))
    bujang.index_jobs(deep=True)
    assert unsettled(bujang) == {"train_aaaa1111", "merge_bbbb2222", "copy_cccc3333", "broken_dddd4444"}
    # 2 days later, the failed submission's folder has not changed: it is over by age
    old = time.time() - 2 * 86400
    for path in (os.path.join(broken, "meta"), broken):
        os.utime(path, (old, old))

    out = bujang.check_cluster_status(bujang.clusters["alpha"])

    assert out["checked"] == 4 and out["accounting"] == 1 and out["lost"] == 1
    assert unsettled(bujang) == {"copy_cccc3333"}
    # one sacct for the Slurm jobs, one ssh for the steps
    sacct = [c for c in runner.calls if c[0] == "remote" and "sacct --json -j 101" in c[2]]
    assert len(sacct) == 1
    (states,) = [c for c in runner.calls if c[0] == "remote" and "runner.pid" in c[2]]
    assert "merge_bbbb2222" in states[2] and "copy_cccc3333" in states[2]
    assert "train_aaaa1111" not in states[2]
    # the LOST state is in the local copy, shown as FAILED
    with open(os.path.join(bujang.jobs_folder, "merge_bbbb2222", "meta", "state")) as fp:
        assert fp.read().strip() == "LOST"
    assert S.ssh_state_as_slurm("LOST") == "FAILED" and "LOST" in S.SSH_FINAL_STATES


def test_nothing_to_check_is_not_recorded(bujang):
    class Task:
        discard = False

    task = Task()
    assert bujang.check_cluster_status(bujang.clusters["alpha"], task) is None
    assert task.discard
    assert not [c for c in bujang.runner.calls if c[0] == "remote"]


def test_unreachable_cluster_is_skipped(bujang, monkeypatch):
    job(bujang, "train_aaaa1111", slurm_id=101)
    bujang.index_jobs(deep=True)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": False, "reason": "MFA"})

    class Task:
        discard = False
        failed = None

        def fail(self, reason, status=None):
            self.failed = (reason, status)

    task = Task()
    assert bujang.check_cluster_status(bujang.clusters["alpha"], task) is None
    assert task.failed == ("MFA", "skipped")
    assert not [c for c in bujang.runner.calls if c[0] == "remote" and "sacct" in c[2]]


def test_the_status_task_is_registered_per_cluster(tmp_path):
    bujang = make_bujang(tmp_path)
    bujang._register_cluster_tasks()
    assert {f"status:{name}" for name in bujang.clusters} <= set(bujang.periodic.tasks)
    assert bujang.periodic.tasks["status:alpha"].name == "job status"

    off = make_bujang(tmp_path / "off", status_interval=0)
    off._register_cluster_tasks()
    assert not [t for t in off.periodic.tasks if t.startswith("status:")]


def test_the_ssh_step_check_on_the_login_node(tmp_path):
    """The script that checks the ssh steps, run by bash on a folder laid out like the remote one"""
    import socket
    import subprocess

    remote = tmp_path / "remote"
    clusters = {"alpha": {"ssh": "alpha-login", "remote_folder": str(remote)}}
    bujang = make_bujang(tmp_path, clusters=clusters, default_cluster="alpha")
    here = socket.gethostname().split(".")[0]
    # a process that looks like a runner, alive for the test
    # (two commands: bash does not exec the last one, it keeps its arguments)
    alive = subprocess.Popen(["bash", "-c", "sleep 30; true", "runner.sh"])
    dead = subprocess.Popen(["true"])
    dead.wait()

    def step(jr, state, pid, host=here):
        job(bujang, jr, ssh_state=state)
        meta = remote / jr / "meta"
        meta.mkdir(parents=True)
        (meta / "state").write_text(state + "\n")
        (meta / "runner.pid").write_text(f"{pid}\n")
        (meta / "prologue.txt").write_text(f"submit_host={host}.example.org\nuser=me\n")
        (meta / "control").write_text("wait\n")
        return meta

    gone = step("gone_aaaa1111", "PENDING", dead.pid)
    step("live_bbbb2222", "RUNNING", alive.pid)
    done = step("done_cccc3333", "COMPLETED", dead.pid)
    other = step("other_dddd4444", "PENDING", dead.pid, host="another-login")

    class Bash:
        calls = []

        def remote(self, host, command, timeout=5):
            self.calls.append(command)
            r = subprocess.run(f"bash -c {command}", shell=True, capture_output=True, text=True, timeout=timeout)
            return {"success": r.returncode == 0, "stdout": r.stdout, "stderr": r.stderr, "returncode": r.returncode}

    bujang.runner = Bash()
    try:
        with bujang.use_cluster("alpha"):
            lost = bujang._check_ssh_steps(["gone_aaaa1111", "live_bbbb2222", "done_cccc3333", "other_dddd4444"])
    finally:
        alive.kill()
    assert lost == ["gone_aaaa1111"]
    assert (gone / "state").read_text().strip() == "LOST"
    assert (gone / "control").read_text().strip() == "abort"
    # a runner that finished, a runner of another login node (its pid says nothing here): left alone
    assert (done / "state").read_text().strip() == "COMPLETED"
    assert (other / "state").read_text().strip() == "PENDING"
    with open(os.path.join(bujang.jobs_folder, "live_bbbb2222", "meta", "state")) as fp:
        assert fp.read().strip() == "RUNNING"
