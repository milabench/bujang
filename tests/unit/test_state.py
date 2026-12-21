"""state.db: the index of jobs/, small state instead of .sys/ files, the agent log, the sync."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from conftest import make_bujang

from bujang.server import state as St
from bujang.server.service import _rsync_changed
from bujang.server.state import StateDB


def _job(bujang, name, cluster="alpha", slurm_id="7", state="COMPLETED") -> Path:
    folder = Path(bujang.jobs_folder) / name
    (folder / "meta").mkdir(parents=True)
    (folder / "meta" / "cluster.txt").write_text(cluster)
    if slurm_id:
        (folder / "meta" / "job_id.txt").write_text(slurm_id)
        acc = {"job_id": int(slurm_id), "comment": {"job": f"jr_job_id={name}"}, "state": {"current": [state]}}
        (folder / "meta" / "acc.json").write_text(json.dumps(acc))
    return folder


#
# StateDB
#
def test_claim_is_a_shared_rate_limit(tmp_path):
    db = StateDB(str(tmp_path / "s.db"))
    other = StateDB(str(tmp_path / "s.db"))
    assert db.claim("k", 30) is True
    assert other.claim("k", 30) is False, "seen by another connection"
    assert db.claim("k", 0) is True

    wins = []
    threads = [threading.Thread(target=lambda: wins.append(db.claim("race", 30))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wins.count(True) == 1


def test_jobs_per_cluster_keeps_every_cluster(tmp_path):
    db = StateDB(str(tmp_path / "s.db"))

    # a busy cluster with many recent jobs, a quiet one with older jobs, one job without a cluster
    def row(name, cluster, modified, settled=True):
        return {"jr_job_id": name, "folder": "/x", "kind": "job", "cluster": cluster, "modified": modified,
                "settled": settled}

    rows = [row(f"busy{i}", "busy", 100 + i) for i in range(10)]
    rows += [row(f"quiet{i}", "quiet", i) for i in range(3)] + [row("none", None, 50)]
    db.upsert_jobs(rows)

    assert [r["jr_job_id"] for r in db.jobs(limit=4)] == ["busy9", "busy8", "busy7", "busy6"]

    listed = [r["jr_job_id"] for r in db.jobs(per_cluster=2)]
    assert listed == ["busy9", "busy8", "none", "quiet2", "quiet1"], "most recent first, at most 2 per cluster"
    assert db.jobs(per_cluster=2)[0]["cluster"] == "busy", "the rows keep their columns"

    # a long queue: the jobs that are not over are listed past the limit
    db.upsert_jobs([row("busy-queued", "busy", -1, settled=False)])
    listed = [r["jr_job_id"] for r in db.jobs(per_cluster=2)]
    assert listed == ["busy9", "busy8", "none", "quiet2", "quiet1", "busy-queued"]


def test_lease(tmp_path):
    db = StateDB(str(tmp_path / "s.db"))
    with db.lease("work") as first:
        with db.lease("work") as second:
            assert first is True and second is False
    with db.lease("work") as again:
        assert again is True
    # a holder that died: free after its ttl
    db.set("lease:stale", {"token": "x", "until": time.time() - 1})
    with db.lease("stale") as got:
        assert got is True


def test_the_index_is_rebuilt_on_a_schema_change(tmp_path, monkeypatch):
    db = StateDB(str(tmp_path / "s.db"))
    db.upsert_jobs([{"jr_job_id": "a", "folder": "/x", "kind": "job"}])
    db.add_activity({"id": "e1", "ts": 1.0, "kind": "note"})
    monkeypatch.setattr(St, "INDEX_VERSION", St.INDEX_VERSION + 1)
    again = StateDB(str(tmp_path / "s.db"))
    assert again.rebuilt and again.count_jobs() == 0
    assert [e["id"] for e in again.activity()] == ["e1"], "the activity is not derived: kept"


#
# The index
#
def test_listing_reads_the_index(tmp_path):
    bujang = make_bujang(tmp_path)
    _job(bujang, "train_a")
    _job(bujang, "train_b", slurm_id=None)
    assert sorted(j["name"] for j in bujang.persisted()) == ["train_a", "train_b"]
    assert bujang.state.job("train_a")["settled"] is True and bujang.state.job("train_b")["cluster"] == "alpha"

    # without the background sync, a request notices new and removed folders
    _job(bujang, "train_c", cluster="beta")
    import shutil

    shutil.rmtree(Path(bujang.jobs_folder) / "train_b")
    assert sorted(j["name"] for j in bujang.persisted()) == ["train_a", "train_c"]
    assert {c.name for c in bujang.clusters_in_use(active_only=False)} == {"alpha", "beta"}


def test_a_running_job_keeps_its_cluster_in_use(tmp_path):
    bujang = make_bujang(tmp_path)
    _job(bujang, "done_a", cluster="alpha")
    _job(bujang, "run_b", cluster="beta", slurm_id="8", state="RUNNING")
    assert [c.name for c in bujang.clusters_in_use()] == ["beta"]
    assert bujang.find_cluster_of_slurm_job(8).name == "beta"


def test_deep_scan_sees_changed_files(tmp_path):
    bujang = make_bujang(tmp_path)
    folder = _job(bujang, "run_b", slurm_id="8", state="RUNNING")
    bujang.persisted()
    assert bujang.state.job("run_b")["settled"] is False

    time.sleep(0.01)
    acc = {"job_id": 8, "comment": {"job": "jr_job_id=run_b"}, "state": {"current": ["COMPLETED"]}}
    (folder / "meta" / "acc.json").write_text(json.dumps(acc))
    assert bujang.index_jobs(deep=True) == {"run_b"}
    assert bujang.state.job("run_b")["settled"] is True
    assert bujang.index_jobs(deep=True) == set()


def test_rsync_changes_name_the_job_folders():
    out = (
        "cd+++++++++ train_a/\n>f+++++++++ train_a/log.stdout\n>f.st...... train_b/meta/acc.json\n"
        "*deleting   old/x\n.d..t...... ./\n>f+++++++++ .pipelines/run/pipeline.log\n"
    )
    assert _rsync_changed(out) == {"train_a", "train_b"}


def test_submission_and_cached_writes_update_the_index(bujang, runner):
    result = bujang.submit_slurm({"cluster": "alpha", "script": "x"})
    row = bujang.state.job(result["jr_job_id"])
    assert row["slurm_id"] == "4242" and row["cluster"] == "alpha" and row["settled"] is False


#
# A tidier folder
#
def test_no_state_files_in_the_folders(bujang, runner):
    result = bujang.submit_slurm({"cluster": "alpha", "script": "x"})
    bujang.persisted()
    bujang.book_keeping()
    bujang.rsync_jobrunner_job(result["jr_job_id"])
    bujang.organize_jobs()
    cache = Path(bujang.local_cache)
    leftovers = [
        str(p.relative_to(cache)) for p in cache.rglob("*") if p.name in (".sys", ".agent") or p.suffix == ".lock"
    ]
    assert leftovers == []
    assert sorted(p.name for p in cache.iterdir() if p.name.startswith(".")) == []


def test_the_old_state_files_go(tmp_path):
    cache = tmp_path / "cache"
    (cache / ".sys").mkdir(parents=True)
    (cache / ".sys" / "limiter_alpha.json").write_text("{}")
    (cache / ".sys" / "organize.lock").write_text("")
    (cache / ".agent").mkdir()
    events = [
        {"id": "e1", "ts": 1.0, "kind": "call", "session": "s1", "write": True},
        {"id": "e2", "ts": 2.0, "kind": "note", "session": "s1", "message": "hi"},
    ]
    (cache / ".agent" / "activity.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events) + "garbage\n")
    job = cache / "jobs" / "train_a"
    (job / ".sys").mkdir(parents=True)
    (job / "meta").mkdir()

    bujang = make_bujang(tmp_path)
    bujang.persisted()
    assert not (cache / ".sys").exists() and not (cache / ".agent").exists() and not (job / ".sys").exists()
    assert [e["id"] for e in bujang.agent.read_events()] == ["e1", "e2"]
    assert bujang.agent.sessions()[0]["notes"] == 1


#
# The sync routes
#
def test_sync_routes(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bujang.fastapi import create_router

    bujang = make_bujang(tmp_path)
    _job(bujang, "run_b", slurm_id="8", state="RUNNING")
    app = FastAPI()
    app.include_router(create_router(bujang))
    http = TestClient(app)

    assert http.get("/api/slurm/sync").json()["last"] is None
    reply = http.post("/api/slurm/sync", json={}).json()
    assert reply["synced"] == {"alpha": True} and reply["jobs"] == 1 and reply["last"] > 0
    assert http.get("/api/slurm/sync").json()["clusters"]["alpha"] > 0
    rsyncs = [c for c in bujang.runner.calls if c[0] == "local" and c[1] == "rsync"]
    assert any("--itemize-changes" in c for c in rsyncs)


def test_organizer_groups_come_from_the_index(bujang, runner):
    a = bujang.submit_slurm({"cluster": "alpha", "script": "x", "experiment": "e1"})["jr_job_id"]
    groups = {o["name"]: o["groups"] for o in bujang.organize.groups()}
    assert groups["clusters"] == [{"value": "alpha", "jobs": [a]}]
    assert groups["experiments"] == [{"value": "e1", "jobs": [a]}]
    # a full sync keeps the same
    bujang.organize_jobs()
    assert {o["name"]: o["groups"] for o in bujang.organize.groups()} == groups
    assert os.path.islink(Path(bujang.local_cache) / "experiments" / "e1" / a)


def test_writes_nest_on_a_thread(tmp_path):
    from bujang.server.state import StateDB

    db = StateDB(str(tmp_path / "s.db"))
    start = time.time()
    with db.write():
        db.set("a", 1)  # joins the transaction instead of waiting 30 s for it
    assert db.get("a") == 1 and time.time() - start < 5
