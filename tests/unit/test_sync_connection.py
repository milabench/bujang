"""No jobs, no sync; no connection, no sync: the full sync and the book keeping ask the connection
of a cluster first (ssh -O check, then a BatchMode probe kept connection_recheck seconds)."""

from __future__ import annotations

import os

import pytest
from conftest import make_bujang

from bujang.server import janitor as J


def _active_job(bujang, jr="run_a", cluster="alpha"):
    meta = os.path.join(bujang.jobs_folder, jr, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write(cluster)
    with open(os.path.join(meta, "job_id.txt"), "w") as fp:
        fp.write("7")
    bujang.index_jobs(deep=True)


class Ssh:
    """The answers of `ssh -O check` (master) and of the BatchMode probe, per host; the rest of
    the local commands go to the fake runner"""

    def __init__(self, runner, master="none", probe=None):
        self.runner = runner
        self.local = runner.local
        self.master = master
        # None: the probe works, else its stderr
        self.probe = probe
        runner.local = self

    def __call__(self, *args, timeout=10):
        if args[0] == "ssh" and "-O" in args:
            self.runner.calls.append(("local",) + args)
            if self.master == "open":
                return {"success": True, "stdout": "", "stderr": "", "returncode": 0, "timed_out": False}
            stderr = 'No ControlPath specified for "-O" command' if self.master == "none" else "No such file"
            return {"success": False, "stdout": "", "stderr": stderr, "returncode": 255, "timed_out": False}
        if args[0] == "ssh" and "BatchMode=yes" in args:
            self.runner.calls.append(("local",) + args)
            if self.probe is None:
                return {"success": True, "stdout": "", "stderr": "", "returncode": 0, "timed_out": False}
            return {"success": False, "stdout": "", "stderr": self.probe, "returncode": 255, "timed_out": False}
        return self.local(*args, timeout=timeout)


def _calls(runner, what):
    if what == "probe":
        return [c for c in runner.calls if c[0] == "local" and c[1] == "ssh" and "BatchMode=yes" in c]
    return [c for c in runner.calls if c[0] == "local" and c[1] == what]


@pytest.fixture
def quick(tmp_path):
    # no min_refresh_interval: every sync would rsync
    return make_bujang(tmp_path, min_refresh_interval=0)


def test_no_jobs_no_sync(quick):
    runner = quick.runner
    Ssh(runner, master="open")
    out = quick.sync_jobs(force=False)
    assert out["synced"] == {}
    assert not _calls(runner, "rsync") and not _calls(runner, "ssh")


def test_unreachable_cluster_is_skipped_and_asked_again_later(quick):
    runner = quick.runner
    ssh = Ssh(runner, master="none", probe="ssh: Could not resolve hostname alpha-login: Name or service not known")
    _active_job(quick)

    out = quick.sync_jobs(force=False)
    assert out["synced"] == {"alpha": "not connected"}
    assert not _calls(runner, "rsync")
    assert len(_calls(runner, "probe")) == 1
    (run,) = quick.state.task_runs(name="full sync")
    assert run["status"] == J.SKIPPED and "Could not resolve hostname" in run["error"]

    # within connection_recheck: no new probe, still no rsync
    quick.sync_jobs(force=False)
    assert len(_calls(runner, "probe")) == 1 and not _calls(runner, "rsync")

    # the host is set up: a Refresh asks again at once
    ssh.probe = None
    assert quick.sync_jobs(force=True)["synced"] == {"alpha": True}
    assert len(_calls(runner, "probe")) == 2 and len(_calls(runner, "rsync")) == 1


def test_open_master_syncs_without_a_probe(quick):
    runner = quick.runner
    Ssh(runner, master="open")
    _active_job(quick)
    assert quick.sync_jobs(force=False)["synced"] == {"alpha": True}
    assert not _calls(runner, "probe")


def test_mfa_cluster_waits_for_connect(quick):
    runner = quick.runner
    ssh = Ssh(runner, master="no", probe="me@alpha: Permission denied (keyboard-interactive).")
    _active_job(quick)
    assert quick.sync_jobs(force=False)["synced"] == {"alpha": "not connected"}
    assert "Connect" in quick.known_connection("alpha")["reason"]

    # the Connect login succeeded: the master is up, the next sync goes
    ssh.master = "open"
    quick.forget_connection("alpha-login")
    assert quick.known_connection("alpha") is None
    assert quick.sync_jobs(force=False)["synced"] == {"alpha": True}


def test_key_only_host_with_controlmaster_reconnects_by_itself(quick):
    # master down (ControlPersist expired), the key works: the probe opens it again, the sync goes
    runner = quick.runner
    Ssh(runner, master="no", probe=None)
    _active_job(quick)
    assert quick.sync_jobs(force=False)["synced"] == {"alpha": True}
    # a master that is still down is probed again (a working probe is kept for ControlPath-less hosts only)
    quick.sync_jobs(force=False)
    assert len(_calls(runner, "probe")) == 2


def test_book_keeping_skips_an_unreachable_cluster(quick):
    runner = quick.runner
    Ssh(runner, master="none", probe="ssh: connect to host alpha-login port 22: Connection refused")
    _active_job(quick)
    quick.book_keeping()
    assert not _calls(runner, "rsync")
    runs = [r for r in quick.state.task_runs(name="book_keeping")]
    assert runs and runs[0]["status"] == J.SKIPPED and "Connection refused" in runs[0]["error"]


def test_book_keeping_without_jobs_does_nothing(quick):
    runner = quick.runner
    Ssh(runner, master="open")
    quick.book_keeping()
    assert not _calls(runner, "rsync") and not _calls(runner, "ssh")


def test_connections_route_reports_jobs_and_reachability(quick):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bujang.fastapi import create_router
    from bujang.sshlogin import LoginManager

    Ssh(quick.runner, master="none", probe="ssh: Could not resolve hostname alpha-login: Name or service not known")
    quick.ssh_logins = LoginManager(master=lambda host: "none")
    _active_job(quick)
    quick.sync_jobs(force=False)

    api = FastAPI()
    api.include_router(create_router(quick))
    hosts = {h["cluster"]: h for h in TestClient(api).get("/api/slurm/ssh/connections").json()["hosts"]}
    assert hosts["alpha"]["active_jobs"] is True and hosts["alpha"]["reachable"] is False
    assert "Could not resolve hostname" in hosts["alpha"]["reason"]
    assert hosts["beta"]["active_jobs"] is False and hosts["beta"]["reachable"] is None


def test_jobs_page_does_not_squeue_an_unreachable_cluster(quick):
    runner = quick.runner
    Ssh(runner, master="none", probe="ssh: Could not resolve hostname alpha-login: Name or service not known")
    for _ in range(3):
        out = quick.jobs(cluster="alpha")
    assert not [c for c in runner.calls if c[0] == "remote" and "squeue" in c[2]]
    # one probe for the three polls
    assert len(_calls(runner, "probe")) == 1
    text = str(out)
    assert "Could not resolve hostname" in text


# MFA: nothing that could reach the passcode prompt runs until the user logs in again. A background
# ssh answers the prompt empty, every empty answer counts against the OTP fail counter


def _remote(runner):
    return [c for c in runner.calls if c[0] == "remote"]


def test_mfa_cluster_blocks_every_command_until_login(quick):
    runner = quick.runner
    ssh = Ssh(runner, master="no", probe="me@alpha: Permission denied (keyboard-interactive).")
    _active_job(quick)
    quick.sync_jobs(force=False)

    # the pages (squeue, sacct, tail, rsync of a job) send nothing to the cluster
    with quick.use_cluster(quick.clusters["alpha"]):
        out = quick.remote_command(quick.ssh_host(), "'sacct -j 7 --json'")
        assert not out["success"] and out.get("not_connected") and "Connect" in out["stderr"]
        quick.rsync_jobrunner_job("run_a")
    assert not _remote(runner) and not _calls(runner, "rsync")
    runs = quick.state.task_runs(name="ssh sacct")
    assert runs and runs[0]["status"] == J.SKIPPED

    # no new probe when connection_recheck runs out: a refused login waits for the user
    quick._connections["alpha"]["checked"] -= 10 * float(quick.config.connection_recheck)
    quick.sync_jobs(force=False)
    assert len(_calls(runner, "probe")) == 1

    # the user logged in from a terminal: the master is open, everything goes again
    ssh.master = "open"
    with quick.use_cluster(quick.clusters["alpha"]):
        assert quick.remote_command(quick.ssh_host(), "'sacct -j 7 --json'")["success"]
    assert len(_remote(runner)) == 1


def test_refused_command_blocks_the_next_ones(quick):
    runner = quick.runner
    Ssh(runner, master="no")
    runner.rules.insert(
        0, (r"sinfo", {"success": False, "stdout": "", "returncode": 255,
                       "stderr": "me@alpha: Permission denied (keyboard-interactive)."}),
    )  # fmt: skip
    with quick.use_cluster(quick.clusters["alpha"]):
        assert not quick.remote_command(quick.ssh_host(), "sinfo -h")["success"]
        out = quick.remote_command(quick.ssh_host(), "'squeue --json -u $USER'")
    assert out.get("not_connected")
    assert len(_remote(runner)) == 1
    assert quick.known_connection("alpha")["kind"] == "auth"


def test_jobs_lists_nothing_without_an_error_when_not_connected(quick):
    Ssh(quick.runner, master="no", probe="me@alpha: Permission denied (keyboard-interactive).")
    _active_job(quick)
    assert quick.jobs() == []
    assert [j["name"] for j in quick.persisted()] == ["run_a"]
