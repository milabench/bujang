"""The janitor: background tasks and their history, the per-cluster sync queue, the cleanups
(archive into an organizer folder, removal of the job folders that never ran) and the attachments."""

from __future__ import annotations

import base64
import json
import os
import threading
import time

import pytest

from bujang.server import janitor as J


def _job(bujang, jr, *, cluster="alpha", experiment=None, logs=False, settled=True, age=0.0, groups=None):
    folder = os.path.join(bujang.jobs_folder, jr)
    meta = os.path.join(folder, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write(cluster)
    with open(os.path.join(meta, "job_id.txt"), "w") as fp:
        fp.write("7")
    if settled:
        acc = {"job_id": 7, "state": {"current": ["FAILED"]}, "comment": {"job": f"jr_job_id={jr}"}}
        with open(os.path.join(meta, "acc.json"), "w") as fp:
            json.dump(acc, fp)
    if experiment:
        with open(os.path.join(meta, "experiment.txt"), "w") as fp:
            fp.write(experiment)
    if groups:
        with open(os.path.join(meta, "groups.txt"), "w") as fp:
            fp.write("\n".join(groups))
    if logs:
        with open(os.path.join(folder, "log.stdout"), "w") as fp:
            fp.write("hello\n")
    if age:
        old = time.time() - age
        os.utime(folder, (old, old))
    return folder


#
# Tasks and history
#
def test_track_records_the_run(bujang):
    with bujang.janitor.track("demo", kind="task", cluster="alpha", what=1) as task:
        active = bujang.state.active_tasks()
        assert [t["name"] for t in active] == ["demo"]
        task.detail["more"] = 2
    assert bujang.state.active_tasks() == []
    (run,) = bujang.state.task_runs(name="demo")
    assert run["status"] == "ok" and run["cluster"] == "alpha"
    assert run["detail"] == {"what": 1, "more": 2}
    assert run["duration"] >= 0


def test_track_marks_a_failure(bujang):
    with pytest.raises(RuntimeError):
        with bujang.janitor.track("boom"):
            raise RuntimeError("nope")
    (run,) = bujang.state.task_runs(name="boom")
    assert run["status"] == "failed" and "nope" in run["error"]


def test_commands_are_tracked_with_their_direction(bujang):
    with bujang.use_cluster("alpha"):
        bujang.remote_command(bujang.ssh_host(), "'squeue --json -u $USER'")
        bujang.local_command("rsync", "-az", "alpha-login:~/scratch/bujang/x", "/tmp/x", name="rsync job")
        bujang.local_command("rsync", "-az", "/tmp/x/", "alpha-login:~/scratch/bujang/x")
    runs = {r["name"]: r for r in bujang.state.task_runs()}
    assert runs["ssh squeue"]["kind"] == "ssh" and runs["ssh squeue"]["cluster"] == "alpha"
    assert runs["rsync job"]["direction"] == "pull"
    assert runs["rsync push"]["direction"] == "push"
    assert runs["rsync job"]["waited"] is not None


def test_history_is_pruned(bujang):
    bujang.janitor.record("old", "task", time.time() - 40 * 86400)
    bujang.janitor.record("new", "task", time.time())
    assert bujang.janitor.prune() == 1
    names = {r["name"] for r in bujang.state.task_runs()}
    assert "old" not in names and "new" in names


def test_stats_and_overview(bujang):
    for _ in range(3):
        bujang.janitor.record("rsync full", "rsync", time.time() - 5, cluster="alpha")
    bujang.janitor.record("rsync full", "rsync", time.time() - 5, status=J.FAILED, cluster="alpha")
    out = bujang.janitor.overview()
    (row,) = [r for r in out["stats"]["day"] if r["name"] == "rsync full"]
    assert row["runs"] == 4 and row["failures"] == 1 and row["p95"] is not None
    assert out["clusters"]["alpha"]["calls"] == 4


#
# Sync queue
#
def test_rsyncs_of_a_cluster_run_one_at_a_time(bujang):
    order, inside = [], []

    def worker(i):
        with bujang.janitor.cluster_slot("alpha", f"w{i}", wait=10) as (got, _):
            assert got
            inside.append(i)
            assert len(inside) == 1
            time.sleep(0.05)
            order.append(i)
            inside.remove(i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(order) == [0, 1, 2, 3]
    assert bujang.state.queue() == []


def test_a_busy_cluster_turns_away_the_impatient(bujang):
    with bujang.janitor.cluster_slot("alpha", "long", wait=1):
        with bujang.janitor.cluster_slot("alpha", "short", wait=0.2) as (got, waited):
            assert not got and waited >= 0.2
        # another cluster is not held up
        with bujang.janitor.cluster_slot("beta", "other", wait=0.2) as (got, _):
            assert got


def test_a_dead_holder_frees_the_slot(bujang):
    bujang.state.queue_join({"id": "dead", "cluster": "alpha", "queued": 0, "expires": time.time() + 999})
    with bujang.state.write() as conn:
        conn.exec_driver_sql("UPDATE sync_queue SET pid = 999999999 WHERE id = 'dead'")
    with bujang.janitor.cluster_slot("alpha", "next", wait=1) as (got, _):
        assert got


def test_one_full_rsync_per_cluster_per_interval(bujang, runner):
    _job(bujang, "run_a", settled=False)
    bujang.index_jobs(deep=True)
    full = lambda: [c for c in runner.calls if c[0] == "local" and c[1] == "rsync" and "--itemize-changes" in c]  # noqa: E731
    assert bujang.sync_jobs(force=True)["synced"] == {"alpha": True}
    # back to back, forced or not: the cluster is not asked again
    assert bujang.sync_jobs(force=True)["synced"] == {"alpha": "recent"}
    assert bujang.sync_jobs(force=False)["synced"] == {"alpha": "recent"}
    with bujang.use_cluster("alpha"):
        assert bujang._book_keeping() is not None
    assert len(full()) == 1
    # the rsync of a job right after: the full one copied it
    calls = len(runner.calls)
    with bujang.use_cluster("alpha"):
        assert bujang.rsync_jobrunner_job("run_a") == 0
    assert not [c for c in runner.calls[calls:] if c[0] == "local" and c[1] == "rsync"]


def test_squeue_and_sinfo_once_per_interval(bujang, runner):
    _job(bujang, "run_a", settled=False)
    bujang.index_jobs(deep=True)
    for _ in range(3):
        bujang.jobs()
        with bujang.use_cluster("alpha"):
            bujang.status()
    remote = [c[2] for c in runner.calls if c[0] == "remote"]
    assert sum("squeue" in c for c in remote) == 1
    assert sum("sinfo" in c for c in remote) == 1


def test_no_limit_when_turned_off(tmp_path):
    from conftest import make_bujang

    bujang = make_bujang(tmp_path, min_refresh_interval=0)
    _job(bujang, "run_a", settled=False)
    bujang.index_jobs(deep=True)
    assert bujang.sync_jobs()["synced"] == {"alpha": True}
    assert bujang.sync_jobs()["synced"] == {"alpha": True}


def test_a_failed_full_rsync_is_not_a_sync(bujang, runner):
    _job(bujang, "run_a", settled=False)
    bujang.index_jobs(deep=True)
    local = runner.local

    def failing(*args, timeout=10):
        if args[0] == "rsync":
            runner.calls.append(("local",) + args)
            return {"success": False, "stdout": "", "stderr": "Permission denied (publickey)", "returncode": 255,
                    "timed_out": False}  # fmt: skip
        return local(*args, timeout=timeout)

    runner.local = failing
    assert bujang.sync_jobs()["synced"] == {"alpha": False}
    (run,) = bujang.state.task_runs(name="full sync")
    assert run["status"] == "failed"


#
# Archive
#
def test_archive_moves_the_job_into_the_experiment(bujang):
    folder = _job(bujang, "job_x", experiment="exp1", logs=True)
    _job(bujang, "job_running", experiment="exp1", settled=False)
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    link = os.path.join(bujang.local_cache, "experiments", "exp1", "job_x")
    assert os.path.islink(link)

    preview = bujang.janitor.archive("experiments", "exp1", dry_run=True)
    assert [p["jr_job_id"] for p in preview["would_move"]] == ["job_x"]
    assert {s["jr_job_id"]: s["reason"] for s in preview["skipped"]} == {"job_running": "not over"}
    assert os.path.isdir(folder)

    out = bujang.janitor.archive("experiments", "exp1", dry_run=False)
    assert [m["jr_job_id"] for m in out["moved"]] == ["job_x"]
    assert not os.path.exists(folder)
    assert os.path.isdir(link) and not os.path.islink(link)
    assert J.has_archived(link)

    # still found everywhere
    assert bujang.job_dir("job_x") == link
    assert bujang.state.job("job_x")["folder"] == link
    assert bujang.job_cluster("job_x").name == "alpha"
    cluster_link = os.path.join(bujang.local_cache, "clusters", "alpha", "job_x")
    assert os.path.realpath(cluster_link) == os.path.realpath(link)
    assert {"value": "exp1", "jobs": ["job_running", "job_x"]} in bujang.state.groups("experiments")

    # a full scan (state.db deleted) finds it again, and the organizers leave it alone
    bujang.state.delete(J.ARCHIVE_ROOTS_KEY)
    assert "job_x" in bujang._job_folders()
    report = bujang.organize_jobs()
    assert os.path.isdir(link) and not os.path.islink(link)
    assert not any("job_x" in p for r in report.values() for p in r["removed"])
    assert bujang.index_jobs(deep=True) == set()


def test_archive_keeps_what_is_still_on_the_cluster(bujang):
    # the fake `ls` of the remote folder lists job_a and job_b
    _job(bujang, "job_a", experiment="exp1")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    out = bujang.janitor.archive("experiments", "exp1", dry_run=False)
    assert out["moved"] == []
    assert out["skipped"] == [{"jr_job_id": "job_a", "value": "exp1", "reason": "still on the cluster"}]


def _run(bujang, run_id, steps, experiment):
    run = os.path.join(bujang.jobs_folder, run_id)
    os.makedirs(os.path.join(run, "meta"))
    with open(os.path.join(run, "meta", "kind.txt"), "w") as fp:
        fp.write("pipeline")
    with open(os.path.join(run, "meta", "experiment.txt"), "w") as fp:
        fp.write(experiment)
    with open(os.path.join(run, "pipeline.json"), "w") as fp:
        json.dump({"definition": {"type": "sequential", "jobs": [{"type": "job", "job_id": s} for s in steps]}}, fp)
    for i, step in enumerate(steps):
        os.symlink(f"../{step}", os.path.join(run, f"{i}-step"))
    return run


def test_steps_show_inside_their_run_only(bujang):
    for step in ("step_1", "step_2"):
        _job(bujang, step, experiment="exp1", logs=True)
    _job(bujang, "alone", experiment="exp1", logs=True)
    _run(bujang, "run_1", ["step_1", "step_2"], "exp1")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    exp = os.path.join(bujang.local_cache, "experiments", "exp1")
    assert sorted(os.listdir(exp)) == ["alone", "run_1"]
    assert os.path.exists(os.path.join(exp, "run_1", "0-step", "log.stdout"))
    # the filters still list the steps under the experiment
    (group,) = bujang.state.groups("experiments")
    assert group["jobs"] == ["alone", "run_1", "step_1", "step_2"]

    # a group: the run in it brings its steps, a step grouped alone shows on its own
    bujang.job_set_marks("run_1", {"groups": ["g"]})
    bujang.job_set_marks("step_2", {"groups": ["g", "solo"]})
    bujang.organize_jobs()
    assert sorted(os.listdir(os.path.join(bujang.local_cache, "groups", "g"))) == ["run_1"]
    assert sorted(os.listdir(os.path.join(bujang.local_cache, "groups", "solo"))) == ["step_2"]


def test_archive_moves_a_run_with_its_steps(bujang):
    for step in ("step_1", "step_2"):
        _job(bujang, step, experiment="exp1", logs=True)
    _run(bujang, "run_1", ["step_1", "step_2"], "exp1")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()

    preview = bujang.janitor.archive("experiments", "exp1", dry_run=True)
    assert [p["jr_job_id"] for p in preview["would_move"]] == ["run_1", "step_1", "step_2"]
    out = bujang.janitor.archive("experiments", "exp1", dry_run=False)
    assert [m["to"] for m in out["moved"]] == [
        "experiments/exp1/run_1", "experiments/exp1/run_1/step_1", "experiments/exp1/run_1/step_2",
    ]  # fmt: skip

    run = os.path.join(bujang.local_cache, "experiments", "exp1", "run_1")
    exp = os.path.dirname(run)
    assert os.listdir(exp) == ["run_1"] and not os.path.islink(run)
    # the step links of the run lead to the steps, now inside it
    assert os.path.exists(os.path.join(run, "0-step", "log.stdout"))
    assert os.readlink(os.path.join(run, "0-step")) == "step_1"
    assert bujang.job_dir("step_1") == os.path.join(run, "step_1")
    assert os.path.realpath(os.path.join(bujang.local_cache, "clusters", "alpha", "step_1")) == os.path.join(
        run, "step_1"
    )
    # found again without state.db's list of archive folders
    bujang.state.delete(J.ARCHIVE_ROOTS_KEY)
    assert {"run_1", "step_1", "step_2"} <= set(bujang._job_folders())
    assert bujang.index_jobs(deep=True) == set()
    bujang.organize_jobs()
    assert os.listdir(exp) == ["run_1"]


def test_a_run_with_a_step_on_the_cluster_stays(bujang):
    _job(bujang, "step_1", experiment="exp1", logs=True)
    _job(bujang, "job_a", experiment="exp1", logs=True)  # the fake `ls` lists job_a on the cluster
    _run(bujang, "run_1", ["step_1", "job_a"], "exp1")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    out = bujang.janitor.archive("experiments", "exp1", dry_run=True)
    assert out["would_move"] == []
    assert out["skipped"] == [{"jr_job_id": "run_1", "value": "exp1", "reason": "step job_a: still on the cluster"}]


def test_archive_unknown_organizer(bujang):
    with pytest.raises(ValueError):
        bujang.janitor.archive("nope")


#
# Stale jobs
#
def test_remove_stale_jobs(bujang):
    empty = _job(bujang, "empty_old", age=10 * 86400)
    _job(bujang, "with_logs", logs=True, age=10 * 86400)
    _job(bujang, "empty_new")
    _job(bujang, "empty_grouped", groups=["keep"], age=10 * 86400)
    _job(bujang, "job_a", age=10 * 86400)  # still on the cluster
    bujang.index_jobs(deep=True)
    for jr in ("empty_old", "empty_grouped", "job_a"):
        old = time.time() - 10 * 86400
        os.utime(os.path.join(bujang.jobs_folder, jr), (old, old))
    bujang.index_jobs(deep=True)

    preview = bujang.janitor.remove_stale(7, dry_run=True)
    assert [r["jr_job_id"] for r in preview["would_remove"]] == ["empty_old"]
    reasons = {s["jr_job_id"]: s["reason"] for s in preview["skipped"]}
    assert reasons == {"empty_grouped": "in a group", "job_a": "still on the cluster"}

    out = bujang.janitor.remove_stale(7, dry_run=False)
    assert [r["jr_job_id"] for r in out["removed"]] == ["empty_old"]
    assert not os.path.exists(empty)
    assert bujang.state.job("empty_old") is None
    with pytest.raises(ValueError):
        bujang.janitor.remove_stale(0)


def _failed(bujang, jr, *, logs=False, meta_files=(), executor=False, acc_of=None):
    """A job folder whose submission failed: no Slurm id"""
    folder = os.path.join(bujang.jobs_folder, jr)
    meta = os.path.join(folder, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write("alpha")
    for name in meta_files:
        with open(os.path.join(meta, name), "w") as fp:
            fp.write("x")
    if executor:
        with open(os.path.join(meta, "executor.txt"), "w") as fp:
            fp.write("ssh dm1")
        with open(os.path.join(meta, "state"), "w") as fp:
            fp.write("FAILED")
    if acc_of:
        # the accounting a rerun copied from the job it reruns, or the job's own
        acc = {"job_id": 812, "state": {"current": ["COMPLETED"]}, "comment": {"job": f"jr_job_id={acc_of}"}}
        with open(os.path.join(meta, "acc.json"), "w") as fp:
            json.dump(acc, fp)
    if logs:
        with open(os.path.join(folder, "log.stdout"), "w") as fp:
            fp.write("hello\n")
    # untouched for two days: settled (no Slurm id after SUBMISSION_GRACE)
    old = time.time() - 2 * 86400
    os.utime(folder, (old, old))
    return folder


def test_remove_failed_submissions(bujang):
    failed = _failed(bujang, "failed_1", meta_files=("control", "dm.status"))
    rerun = _failed(bujang, "rerun_2", acc_of="original_0")
    _failed(bujang, "ran_3", logs=True)
    _failed(bujang, "own_acc_4", acc_of="own_acc_4", logs=True)
    _failed(bujang, "step_5", executor=True)
    _failed(bujang, "grouped_6", meta_files=("groups.txt",))
    with open(os.path.join(bujang.jobs_folder, "grouped_6", "meta", "groups.txt"), "w") as fp:
        fp.write("keep")
    _job(bujang, "with_id_7", age=2 * 86400)
    _failed(bujang, "job_a")  # the fake `ls` lists job_a on the cluster
    bujang.index_jobs(deep=True)
    # the Slurm id of a job is in its own accounting too
    assert bujang.state.job("own_acc_4")["slurm_id"] == "812"
    assert bujang.state.job("rerun_2")["slurm_id"] is None

    # created less than a day ago: nothing yet
    assert bujang.janitor.remove_failed_submissions(dry_run=True)["would_remove"] == []

    later = time.time() + 2 * 86400
    preview = bujang.janitor.remove_failed_submissions(dry_run=True, now=later)
    assert sorted(r["jr_job_id"] for r in preview["would_remove"]) == ["failed_1", "rerun_2"]
    reasons = {s["jr_job_id"]: s["reason"] for s in preview["skipped"]}
    assert reasons == {"grouped_6": "in a group", "job_a": "still on the cluster"}

    out = bujang.janitor.remove_failed_submissions(now=later)
    assert sorted(r["jr_job_id"] for r in out["removed"]) == ["failed_1", "rerun_2"]
    assert not os.path.exists(failed) and not os.path.exists(rerun)
    assert bujang.state.job("failed_1") is None
    for jr in ("ran_3", "own_acc_4", "step_5", "grouped_6", "with_id_7", "job_a"):
        assert os.path.isdir(bujang.job_dir(jr)), jr


def test_remove_failed_submissions_is_periodic(bujang, monkeypatch):
    bujang.start()
    try:
        task = bujang.periodic.tasks[J.FAILED_JOB_ID]
        assert task.interval == J.FAILED_INTERVAL
    finally:
        bujang.stop()

    class Run:
        def __init__(self):
            self.detail, self.discard = {}, False

    run = Run()
    assert bujang._periodic_remove_failed(run, False) == {"removed": 0, "skipped": 0}
    assert run.discard


#
# Attachments
#
def test_submit_with_files(bujang, runner):
    files = [
        {"name": "data/train.csv", "content": base64.b64encode(b"a,b\n1,2\n").decode()},
        {"name": "config.yaml", "content": base64.b64encode(b"lr: 1\n").decode()},
    ]
    out = bujang.submit_slurm({"cluster": "alpha", "script": "#!/bin/bash\necho hi\n", "files": files})
    assert out["success"], out
    folder = bujang.job_dir(out["jr_job_id"])
    with open(os.path.join(folder, "input", "data", "train.csv"), "rb") as fp:
        assert fp.read() == b"a,b\n1,2\n"
    # one rsync sends the whole job folder (scripts and input/), timed as "rsync submit"
    jr = out["jr_job_id"]
    pushes = [c for c in runner.calls if c[0] == "local" and c[1] == "rsync" and str(c[-1]).endswith(f"/{jr}/")]
    assert len(pushes) == 1 and pushes[0][-1].startswith("alpha-login:")
    sent = {p.rsplit(jr + "/", 1)[1] for p, _ in runner.uploads}
    assert {
        "script.sbatch",
        "arguments.json",
        "cmd.sh",
        "prologue.sh",
        "input/data/train.csv",
        "input/config.yaml",
    } <= sent
    assert not [c for c in runner.calls if c[0] == "local" and c[1] == "scp"]
    (run,) = bujang.janitor.history(name="rsync submit")
    assert run["status"] == "ok" and run["cluster"] == "alpha"
    # pushed before the job is submitted (the prologue submits it)
    order = [i for i, c in enumerate(runner.calls) if c in pushes or (c[0] == "remote" and "prologue.sh" in c[2])]
    assert runner.calls[order[0]] in pushes
    # the job's script knows where they are
    (script,) = [text for path, text in runner.uploads if path.endswith("script.sbatch")]
    assert 'BUJANG_INPUT_DIR="$BUJANG_JOB_DIR/input"' in script


@pytest.mark.parametrize(
    "files",
    [
        [{"name": "../x", "content": ""}],
        [{"name": "/etc/passwd", "content": ""}],
        [{"name": "a", "content": "not base64!"}],
        [{"name": "a", "content": ""}, {"name": "a", "content": ""}],
        "nope",
    ],
)
def test_submit_with_bad_files(bujang, files):
    out = bujang.submit_slurm({"cluster": "alpha", "script": "#!/bin/bash\n", "files": files})
    assert "error" in out


def test_submit_files_too_big(tmp_path):
    from conftest import make_bujang

    bujang = make_bujang(tmp_path, attachment_max_mb=0.000001)
    files = [{"name": "a", "content": base64.b64encode(b"x" * 100).decode()}]
    out = bujang.submit_slurm({"cluster": "alpha", "script": "#!/bin/bash\n", "files": files})
    assert "attachment_max_mb" in out["error"]


#
# Routes
#
def test_routes(bujang):
    from bujang.server.routes import ROUTES, RequestInfo

    def call(method, path, body=None, **query):
        route = next(r for r in ROUTES if r.method == method and r.path == path)
        request = RequestInfo(method=method, path=path, route_path=path, body=body)
        return bujang.handle(route, request, {}, query)

    assert call("GET", "/janitor").status == 200
    assert call("GET", "/janitor/history", limit="5").status == 200
    assert call("GET", "/janitor/cleanup").status == 200
    assert call("POST", "/janitor/archive", body={"organizer": "nope"}).status == 400
    assert call("POST", "/janitor/remove-stale", body={"older_than_days": 30}).json()["would_remove"] == []
    assert call("POST", "/janitor/prune").status == 200


#
# Bytes moved
#
RSYNC_STATS = """>f+++++++++ job_x/log.stdout

Number of files: 2 (reg: 1, dir: 1)
Number of regular files transferred: 1
Total file size: 300,000 bytes
Total transferred file size: 300,000 bytes
Total bytes sent: 62
Total bytes received: 300,193
"""


def test_rsync_stats_are_parsed():
    from bujang.server.service import _rsync_changed, _rsync_stats

    stats = _rsync_stats(RSYNC_STATS)
    assert stats == {"files": 1, "total_size": 300000, "transferred_size": 300000, "bytes_sent": 62,
                     "bytes_received": 300193}  # fmt: skip
    # the stats lines are not taken for changed job folders
    assert _rsync_changed(RSYNC_STATS) == {"job_x"}


def test_bytes_of_an_rsync_roll_up_into_its_sync(bujang, runner):
    def local(*args, timeout=10):
        runner.calls.append(("local",) + args)
        return {"success": True, "stdout": RSYNC_STATS, "stderr": "", "returncode": 0, "timed_out": False}

    runner.local = local
    with bujang.janitor.track("full sync", kind="periodic"):
        with bujang.use_cluster("alpha"):
            bujang.local_command("rsync", "-az", "alpha-login:~/scratch/bujang/", "/tmp/x", name="rsync full")
    assert "--stats" in runner.calls[-1]
    runs = {r["name"]: r for r in bujang.state.task_runs()}
    assert runs["rsync full"]["bytes_in"] == 300193 and runs["rsync full"]["bytes_out"] == 62
    assert runs["full sync"]["bytes_in"] == 300193
    assert bujang.janitor.overview()["clusters"]["alpha"]["bytes_in"] == 300193


def test_a_step_records_the_task_it_ran_in(bujang):
    """The rsync of a sync is a step of that sync, not a task of its own (the Janitor page nests it)"""
    with bujang.janitor.track("full sync", kind="periodic") as sync:
        with bujang.janitor.track("rsync full", kind="rsync") as rsync:
            (active,) = [t for t in bujang.state.active_tasks() if t["id"] == rsync.id]
            assert active["parent"] == sync.id and active["parent_name"] == "full sync"
        # over before its sync: the parent is found among the running tasks
        (run,) = bujang.state.task_runs(name="rsync full")
        assert run["parent"] == sync.id and run["parent_name"] == "full sync"
    with bujang.janitor.track("rsync full", kind="rsync"):
        pass
    runs = bujang.state.task_runs()
    nested, alone = [r for r in runs if r["name"] == "rsync full"][::-1]
    assert nested["parent_name"] == "full sync"
    assert alone["parent"] is None and alone["parent_name"] is None
    (top,) = [r for r in runs if r["name"] == "full sync"]
    assert top["parent"] is None
    stats = {r["name"]: r for r in bujang.state.task_stats(0)}
    assert sorted(stats["rsync full"]["parents"], key=str) == sorted(
        [{"name": "full sync", "runs": 1}, {"name": None, "runs": 1}], key=str
    )
    assert stats["full sync"]["parents"] == [{"name": None, "runs": 1}]


def test_old_task_runs_table_gets_the_byte_columns(tmp_path):
    import sqlite3

    from bujang.server.state import StateDB

    path = tmp_path / "state.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE task_runs (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, cluster TEXT, "
        "direction TEXT, started REAL NOT NULL, ended REAL NOT NULL, duration REAL NOT NULL, waited REAL, "
        "status TEXT NOT NULL, error TEXT, detail TEXT)"
    )
    db.commit()
    db.close()
    state = StateDB(str(path))
    with state.read() as conn:
        columns = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(task_runs)")}
    assert {"bytes_in", "bytes_out"} <= columns


def test_renamed_tasks_follow_in_the_history(tmp_path):
    from bujang.server.state import StateDB

    state = StateDB(str(tmp_path / "state.db"))
    now = time.time()
    for i, name in enumerate(("sync", "job sync")):
        state.task_end({"id": f"p{i}", "name": name, "kind": "periodic", "started": now - i, "ended": now - i,
                        "duration": 0, "status": "ok"})  # fmt: skip
    # the rsync of one job is not the periodic full sync
    state.task_end({"id": "r", "name": "rsync job", "kind": "rsync", "started": now - 5, "ended": now - 5,
                    "duration": 0, "status": "ok"})  # fmt: skip
    state.close_all()
    state = StateDB(str(tmp_path / "state.db"))
    assert sorted(r["name"] for r in state.task_runs()) == ["full sync", "full sync", "rsync job"]


def test_early_sync_is_recorded_with_its_compute_node(tmp_path):
    from conftest import make_bujang

    bujang = make_bujang(tmp_path, early_sync_host="{batch_host}.example.org", early_sync_source="/tmp/{job_id}/out/")
    folder = _job(bujang, "run_e", settled=False)
    with open(os.path.join(folder, "meta", "info.json"), "w") as fp:
        json.dump({"batch_host": "cn-a001"}, fp)
    with bujang.use_cluster("alpha"):
        assert bujang.early_sync("run_e", "7") == {"status": "ok"}
    (run,) = bujang.state.task_runs(name="rsync early sync")
    assert run["cluster"] == "alpha" and run["direction"] == "pull"
    assert run["detail"]["node"] == "cn-a001.example.org"
    assert "cn-a001.example.org:/tmp/7/out/" in bujang.runner.calls[-1]


def test_early_sync_explains_its_failures(tmp_path):
    from conftest import make_bujang

    bujang = make_bujang(tmp_path, early_sync_host="{batch_host}.example.org", early_sync_source="/tmp/{job_id}/out/")
    folder = _job(bujang, "run_e", settled=False)
    with open(os.path.join(folder, "meta", "info.json"), "w") as fp:
        json.dump({"batch_host": "cn-a001"}, fp)

    missing = 'rsync: [sender] change_dir "/tmp/7/out" failed: No such file or directory (2)'
    denied = "Access denied by pam_slurm_adopt: you have no active jobs on this node"
    fake = bujang.runner.local

    def local_with(stderrs):
        answers = iter(stderrs)

        def local(*args, timeout=10):
            result = fake(*args, timeout=timeout)
            if args[0] == "rsync":
                stderr = next(answers)
                if stderr:
                    result = {**result, "success": False, "stderr": stderr, "returncode": 23}
            return result

        return local

    def rsync_sources():
        return [c[-2] for c in bujang.runner.calls if c[:2] == ("local", "rsync")]

    with bujang.use_cluster("alpha"):
        # the job does not write its results where the early sync looks
        bujang.runner.local = local_with([missing])
        assert "/tmp/7/out/ does not exist on cn-a001.example.org" in bujang.early_sync("run_e", "7")["error"]

        # the job is over (the node refuses the login)
        bujang.runner.local = local_with([denied])
        assert "no longer running on cn-a001.example.org" in bujang.early_sync("run_e", "7")["error"]
        assert rsync_sources() == ["cn-a001.example.org:/tmp/7/out/"] * 2


def test_early_sync_without_host_runs_rsync_in_the_job(tmp_path):
    from conftest import make_bujang

    bujang = make_bujang(tmp_path, early_sync_source="/tmp/{job_id}/out/")
    folder = _job(bujang, "run_e", settled=False)
    with bujang.use_cluster("alpha"):
        # no compute node yet, then not a job id (it would go in a shell command)
        assert "not known yet" in bujang.early_sync("run_e", "7")["error"]
        with open(os.path.join(folder, "meta", "info.json"), "w") as fp:
            json.dump({"batch_host": ""}, fp)
        assert "not known yet" in bujang.early_sync("run_e", "7")["error"]
        with open(os.path.join(folder, "meta", "info.json"), "w") as fp:
            json.dump({"batch_host": "cn-a001"}, fp)
        assert "Not a slurm job id" in bujang.early_sync("run_e", "7; id")["error"]

        assert bujang.early_sync("run_e", "7") == {"status": "ok"}
        call = bujang.runner.calls[-1]
        assert (
            "--rsync-path=srun --jobid=7 --overlap --unbuffered --nodes=1 --ntasks=1 --nodelist=cn-a001 rsync" in call
        )
        assert f"{bujang.clusters['alpha'].ssh}:/tmp/7/out/" in call

        # the settings of the cluster win
        bujang.clusters["alpha"].early_sync_host = "{batch_host}.alpha"
        bujang.clusters["alpha"].early_sync_source = "/local/{job_id}/"
        assert bujang.early_sync("run_e", "7") == {"status": "ok"}
        assert "cn-a001.alpha:/local/7/" in bujang.runner.calls[-1]


def test_a_submission_is_one_task_with_its_calls_in_it(bujang):
    files = [{"name": "a.txt", "content": base64.b64encode(b"x" * 1000).decode()}]
    out = bujang.submit_slurm({"cluster": "alpha", "script": "#!/bin/bash\necho hi\n", "files": files})
    (run,) = bujang.state.task_runs(name="submit")
    assert run["kind"] == "submit" and run["cluster"] == "alpha" and run["status"] == "ok"
    assert run["detail"]["jr_job_id"] == out["jr_job_id"]
    # the scp uploads of the script and hooks are counted in it
    assert run["bytes_out"] and run["bytes_out"] > 0

    out = bujang.submit_slurm({"cluster": "nope", "script": "#!/bin/bash\n"})
    assert bujang.state.task_runs(name="submit", status="failed")


def test_submit_writes_the_arguments(bujang, runner):
    script = (
        "#!/bin/bash\n"
        "export LR=0.001\n"
        'export SETTINGS="a b"\n'
        'export TOKEN="{{ secrets.TOKEN }}"\n'
        "export DERIVED=$SCRATCH/x\n"
        "# {START}\n"
        "echo hi\n"
    )
    bujang.secret_store.resolve = lambda name: "s3cr3t"  # never written to arguments.json
    out = bujang.submit_slurm({"cluster": "alpha", "script": script})
    assert out["success"], out
    with open(os.path.join(bujang.job_dir(out["jr_job_id"]), "arguments.json")) as fp:
        args = json.load(fp)
    assert args == {"LR": "0.001", "SETTINGS": "a b", "TOKEN": "{{ secrets.TOKEN }}"}


#
# Archive a project: the job folders go into its repository, where their links were
#
def _tag(folder, project):
    with open(os.path.join(folder, "meta", "project.txt"), "w") as fp:
        fp.write(project)


def test_archive_a_project_moves_the_jobs_into_the_repository(bujang, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    bujang.projects.register("myrepo", str(repo))
    folder = _job(bujang, "job_x", experiment="exp1", logs=True)
    _tag(folder, "myrepo")
    for step in ("step_1", "step_2"):
        _tag(_job(bujang, step, logs=True), "myrepo")
    run = _run(bujang, "run_1", ["step_1", "step_2"], "exp2")
    _tag(run, "myrepo")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    jobs_dir = repo / "bujang" / "jobs"
    assert (jobs_dir / "job_x").is_symlink()
    # the project comes first: its experiments are in the project folder, relative to its jobs/
    exp_link = repo / "bujang" / "experiments" / "exp1" / "job_x"
    assert os.readlink(exp_link) == "../../jobs/job_x"
    assert os.readlink(repo / "bujang" / "experiments" / "exp2" / "run_1") == "../../jobs/run_1"
    assert not os.path.lexists(os.path.join(bujang.local_cache, "experiments", "exp1", "job_x"))
    assert {"value": "exp1", "jobs": ["job_x"]} in bujang.state.groups("experiments"), "the filters still know"

    preview = bujang.janitor.archive("projects", "myrepo", dry_run=True)
    assert {p["jr_job_id"]: p["to"] for p in preview["would_move"]} == {
        "job_x": str(jobs_dir / "job_x"),
        "run_1": str(jobs_dir / "run_1"),
        "step_1": str(jobs_dir / "run_1" / "step_1"),
        "step_2": str(jobs_dir / "run_1" / "step_2"),
    }
    out = bujang.janitor.archive("projects", "myrepo", dry_run=False)
    assert len(out["moved"]) == 4, out

    # the link replaced by the job folder itself
    archived = jobs_dir / "job_x"
    assert archived.is_dir() and not archived.is_symlink() and J.has_archived(str(archived))
    assert (archived / "log.stdout").read_text() == "hello\n"
    assert not os.path.exists(folder), "out of jobs/"
    assert bujang.job_dir("job_x") == str(archived)
    assert bujang.job_dir("step_1") == str(jobs_dir / "run_1" / "step_1")
    assert (jobs_dir / "run_1" / "0-step" / "log.stdout").exists(), "the step links of the run follow"
    # the other organizers link to where it is now
    for org in ("clusters/alpha", "projects/myrepo"):
        assert os.path.realpath(os.path.join(bujang.local_cache, org, "job_x")) == str(archived)
    # the experiment link did not have to change to follow the job
    assert os.readlink(exp_link) == "../../jobs/job_x" and (exp_link / "log.stdout").exists()
    assert (repo / "bujang" / "experiments" / "exp2" / "run_1" / "0-step" / "log.stdout").exists()
    # nothing for the mirror to do: no link over the folder
    assert bujang.projects.mirror() == {"myrepo": {"added": [], "removed": []}}
    assert sorted(os.listdir(jobs_dir)) == ["job_x", "run_1"]

    # found again without state.db's list of archive folders, the organizers leave it alone
    bujang.state.delete(J.ARCHIVE_ROOTS_KEY)
    assert {"job_x", "run_1", "step_1", "step_2"} <= set(bujang._job_folders())
    assert bujang.index_jobs(deep=True) == set()
    bujang.organize_jobs()
    assert archived.is_dir() and not archived.is_symlink()
    assert bujang.janitor.archive("projects", "myrepo", dry_run=True)["would_move"] == []

    # forgetting the project keeps the jobs
    bujang.projects.remove("myrepo")
    assert archived.is_dir() and (archived / "log.stdout").exists()


def test_archive_an_experiment_puts_a_project_job_in_its_project(bujang, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    bujang.projects.register("myrepo", str(repo))
    _tag(_job(bujang, "job_x", experiment="exp1", logs=True), "myrepo")
    _job(bujang, "job_y", experiment="exp1", logs=True)
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    out = bujang.janitor.archive("experiments", "exp1", dry_run=False)
    assert {m["jr_job_id"]: m["to"] for m in out["moved"]} == {
        "job_x": str(repo / "bujang" / "jobs" / "job_x"),
        "job_y": "experiments/exp1/job_y",
    }
    assert (repo / "bujang" / "experiments" / "exp1" / "job_x" / "log.stdout").exists()


def test_registering_a_project_moves_its_views_into_it(tmp_path):
    from conftest import make_bujang

    bujang = make_bujang(tmp_path, settings_writable=True)
    repo = tmp_path / "repo"
    repo.mkdir()
    _tag(_job(bujang, "job_x", experiment="exp1", groups=["g"], logs=True), "myrepo")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    cache_link = os.path.join(bujang.local_cache, "experiments", "exp1", "job_x")
    assert os.path.islink(cache_link), "no registered project: in the local cache"

    bujang.projects_register({"name": "myrepo", "path": str(repo)})
    assert not os.path.lexists(cache_link)
    assert os.readlink(repo / "bujang" / "experiments" / "exp1" / "job_x") == "../../jobs/job_x"
    assert os.readlink(repo / "bujang" / "groups" / "g" / "job_x") == "../../jobs/job_x"

    bujang.projects_remove("myrepo")
    assert os.path.islink(cache_link), "back into the local cache"
    assert not (repo / "bujang" / "experiments").exists() and not (repo / "bujang" / "groups").exists()


def test_archive_a_project_that_is_not_registered_stays_in_the_cache(bujang):
    _tag(_job(bujang, "job_x", logs=True), "loose")
    bujang.index_jobs(deep=True)
    bujang.organize_jobs()
    out = bujang.janitor.archive("projects", "loose", dry_run=False)
    assert [m["to"] for m in out["moved"]] == ["projects/loose/job_x"]


def test_timeline_of_the_periodic_tasks(bujang):
    """GET /janitor/timeline: the periodic runs of the window, with what their steps waited; the running ones"""
    with bujang.janitor.track("full sync", kind="periodic", cluster="alpha"):
        with bujang.janitor.track("rsync full", kind="rsync", cluster="alpha") as rsync:
            rsync.waited = 1.5
    with bujang.janitor.track("rsync job", kind="rsync", cluster="alpha"):
        pass
    # a periodic step of a periodic task (the index of the reindex): in its task's bar
    with bujang.janitor.track("reindex", kind="periodic"):
        with bujang.janitor.track("index", kind="periodic"):
            pass
    with bujang.janitor.track("book_keeping", kind="periodic", cluster="alpha") as running:
        out = bujang.janitor_timeline("2")
    assert out["hours"] == 2 and out["now"] - out["since"] == pytest.approx(7200, abs=1)
    by_name = {r["name"]: r for r in out["runs"]}
    # only the periodic tasks, not their steps nor the other tasks
    assert set(by_name) == {"full sync", "book_keeping", "reindex"}
    assert by_name["full sync"]["waited"] == 1.5 and by_name["full sync"]["cluster"] == "alpha"
    assert by_name["book_keeping"]["ended"] is None and by_name["book_keeping"]["id"] == running.id
    assert by_name["book_keeping"]["status"] == "running"
    # the window: nothing older
    bujang.state.task_end({"id": "old", "name": "full sync", "kind": "periodic", "started": 1, "ended": 2,
                           "duration": 1, "status": "ok"})  # fmt: skip
    assert "old" not in {r["id"] for r in bujang.janitor_timeline()["runs"]}
    assert bujang.janitor_timeline()["hours"] == 24
