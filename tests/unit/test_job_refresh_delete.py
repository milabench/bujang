"""The Refresh button of a job page (POST /jobs/<id>/refresh: rsync + state now, past the throttle) and
the deletion of a job without a Slurm job (DELETE /jobs/<id>)"""

import os

import pytest
from conftest import make_bujang


def job(bujang, jr, slurm_id=None, ssh_state=None):
    folder = os.path.join(bujang.jobs_folder, jr)
    meta = os.path.join(folder, "meta")
    os.makedirs(meta)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write("alpha")
    if slurm_id:
        with open(os.path.join(meta, "job_id.txt"), "w") as fp:
            fp.write(str(slurm_id))
    if ssh_state:
        with open(os.path.join(meta, "executor.txt"), "w") as fp:
            fp.write("ssh dm1")
        with open(os.path.join(meta, "state"), "w") as fp:
            fp.write(ssh_state)
    return folder


@pytest.fixture
def bujang(tmp_path, monkeypatch):
    bujang = make_bujang(tmp_path, default_cluster="alpha", min_refresh_interval=600)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": True})
    return bujang


def call(bujang, name, jr):
    with bujang.use_cluster(jr_job_id=jr):
        return getattr(bujang, name)(jr)


def rsyncs(bujang, jr):
    return [c for c in bujang.runner.calls if c[0] == "local" and c[1] == "rsync" and any(jr in str(a) for a in c)]


def removals(bujang):
    return [c for c in bujang.runner.calls if c[0] == "remote" and "rm -rf" in c[2]]


def test_refresh_rsyncs_and_asks_past_the_throttle(bujang):
    job(bujang, "train_aaaa1111", slurm_id=101)
    bujang.index_jobs(deep=True)

    first = call(bujang, "job_refresh", "train_aaaa1111")
    second = call(bujang, "job_refresh", "train_aaaa1111")

    assert first["synced"] and second["synced"]
    assert first["status"] == "COMPLETED" and first["job_id"] == "101"
    # min_refresh_interval is 10 min: both clicks rsync the folder and ask sacct
    assert len(rsyncs(bujang, "train_aaaa1111")) == 2
    assert len([c for c in bujang.runner.calls if c[0] == "remote" and "sacct" in c[2]]) == 2


def test_refresh_of_an_unreachable_cluster_says_so(bujang, monkeypatch):
    job(bujang, "train_aaaa1111", slurm_id=101)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": False, "reason": "MFA"})

    out = call(bujang, "job_refresh", "train_aaaa1111")

    assert out["synced"] is False and "MFA" in out["error"]
    assert not rsyncs(bujang, "train_aaaa1111")


def test_delete_a_job_without_slurm_id(bujang):
    folder = job(bujang, "broken_dddd4444")
    bujang.index_jobs(deep=True)

    out = call(bujang, "job_delete", "broken_dddd4444")

    assert out["deleted"] == "broken_dddd4444"
    assert not os.path.exists(folder)
    assert bujang.state.job("broken_dddd4444") is None
    (rm,) = removals(bujang)
    assert rm[2] == "'rm -rf ~/scratch/bujang/broken_dddd4444'"


def test_delete_refuses_a_job_with_a_slurm_id(bujang):
    folder = job(bujang, "train_aaaa1111", slurm_id=101)

    out, status = call(bujang, "job_delete", "train_aaaa1111")

    assert status == 409 and "101" in out["error"]
    assert os.path.isdir(folder) and not removals(bujang)


def test_delete_refuses_a_job_squeue_lists(bujang):
    # no job_id.txt yet, but squeue has it (its comment names it)
    folder = job(bujang, "train_aaaa1111")
    bujang.runner.rules.insert(0, (r"sacct", '{"jobs": []}'))

    out, status = call(bujang, "job_delete", "train_aaaa1111")

    assert status == 409 and "squeue" in out["error"]
    assert os.path.isdir(folder) and not removals(bujang)


def test_delete_refuses_a_running_ssh_step(bujang):
    # the fake cluster says meta/state is RUNNING
    folder = job(bujang, "copy_cccc3333", ssh_state="RUNNING")

    out, status = call(bujang, "job_delete", "copy_cccc3333")

    assert status == 409 and "RUNNING" in out["error"]
    assert os.path.isdir(folder) and not removals(bujang)


def test_delete_refuses_when_the_cluster_is_unreachable(bujang, monkeypatch):
    folder = job(bujang, "broken_dddd4444")
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": False, "reason": "MFA"})

    out, status = call(bujang, "job_delete", "broken_dddd4444")

    assert status == 503 and os.path.isdir(folder) and not removals(bujang)
