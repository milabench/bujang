"""The job listing refreshes the accounting of the jobs that are not over: one batched sacct per cluster,
throttled, and the jobs whose accounting changed are reindexed (the next listing shows their state)."""

import json
import os
import threading


def _job(bujang, jr, slurm_id, cluster="alpha"):
    meta = os.path.join(bujang.jobs_folder, jr, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "job_id.txt"), "w") as fp:
        fp.write(slurm_id)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write(cluster)


def _sacct(*jobs):
    return json.dumps(
        {
            "jobs": [
                {"job_id": int(sid), "state": {"current": [state]}, "comment": {"job": f"jr_job_id={jr}"}}
                for jr, sid, state in jobs
            ]
        }
    )


def _sync_threads(monkeypatch):
    """Run the refresh threads inline"""

    class Inline:
        def __init__(self, target, args=(), daemon=None, name=None):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(threading, "Thread", Inline)


def test_one_sacct_per_cluster_then_reindexed(bujang, runner, monkeypatch):
    _sync_threads(monkeypatch)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": True})
    for i in range(3):
        _job(bujang, f"sweep_{i}", str(500 + i))
    runner.rules.insert(
        0,
        (
            r"sacct --json -j 500,501,502",
            _sacct(("sweep_0", "500", "RUNNING"), ("sweep_1", "501", "COMPLETED"), ("other", "502", "FAILED")),
        ),
    )

    bujang.persisted_limited()
    sacct = [c for c in runner.calls if c[0] == "remote" and "sacct" in c[2]]
    assert len(sacct) == 1

    states = {j["name"]: (j["acc"] or {}).get("state") for j in bujang.persisted_limited()}
    # reindexed at once: no rsync needed to see the new state
    assert states["sweep_0"] == {"current": ["RUNNING"]}
    assert states["sweep_1"] == {"current": ["COMPLETED"]}
    # the accounting of another job with the same id is not taken
    assert states["sweep_2"] is None


def test_throttled_per_cluster(bujang, runner, monkeypatch):
    _sync_threads(monkeypatch)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": True})
    bujang.config.min_refresh_interval = 30
    _job(bujang, "a_1", "600")
    runner.rules.insert(0, (r"sacct --json -j 600", _sacct(("a_1", "600", "PENDING"))))

    bujang.persisted_limited()
    bujang.persisted_limited()
    assert len([c for c in runner.calls if c[0] == "remote" and "sacct" in c[2]]) == 1


def test_no_connection_no_sacct(bujang, runner, monkeypatch):
    _sync_threads(monkeypatch)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": False})
    _job(bujang, "a_1", "600")
    bujang.persisted_limited()
    assert not [c for c in runner.calls if c[0] == "remote" and "sacct" in c[2]]
