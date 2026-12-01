"""The periodic tasks (bujang.server.periodic): rows of state.db, claimed by one runner at a time"""

import os
import time

from conftest import make_bujang

from bujang.server import periodic as P
from bujang.server.periodic import Periodic, PeriodicTask


def _task(calls, id="t", interval=60.0, result="done"):
    def fn(task, forced):
        calls.append(forced)
        task.detail["n"] = len(calls)
        return result

    return PeriodicTask(id, "test task", fn, interval)


def test_runs_when_due_then_after_its_interval(bujang):
    calls = []
    bujang.periodic.register(_task(calls), first=time.time())
    assert bujang.periodic._tick() == 1
    # not due again before its interval
    assert bujang.periodic._tick() == 0
    (row,) = bujang.state.periodic_rows(["t"])
    assert calls == [False] and row["last_status"] == "ok" and row["result"] == "done"
    assert 55 < row["next_run"] - time.time() <= 60
    assert row["running"] is None
    (run,) = bujang.janitor.history(name="test task")
    assert run["kind"] == "periodic" and run["detail"]["n"] == 1


def test_request_runs_now_forced(bujang):
    calls = []
    bujang.periodic.register(_task(calls))
    assert bujang.periodic._tick() == 0
    assert bujang.periodic.request(["t"], force=True) == ["t"]
    assert bujang.periodic._tick() == 1 and calls == [True]
    (row,) = bujang.state.periodic_rows(["t"])
    assert row["requested"] is None and not row["forced"]
    # min_gap: not asked again so soon
    assert bujang.periodic.request(["t"], min_gap=60) == []


def test_one_runner_at_a_time(bujang):
    """Two processes sharing state.db: a running task is not claimed by the other"""
    calls = []
    other = Periodic(bujang)
    bujang.periodic.register(_task(calls), first=time.time())
    other.register(_task(calls), first=time.time())
    now = time.time()
    first = bujang.state.periodic_claim(["t"], now, {"t": 600}, 1)
    assert len(first) == 1
    assert bujang.state.periodic_claim(["t"], now, {"t": 600}, 2) == []
    # a holder that died: claimed again once its ttl is over
    assert len(bujang.state.periodic_claim(["t"], now + 601, {"t": 600}, 2)) == 1


def test_a_failure_is_recorded(bujang):
    def boom(task, forced):
        raise RuntimeError("no")

    bujang.periodic.register(PeriodicTask("b", "boom", boom, 60), first=time.time())
    bujang.periodic._tick()
    (row,) = bujang.state.periodic_rows(["b"])
    assert row["last_status"] == "failed" and "no" in row["last_error"] and row["next_run"] > time.time()


def test_discarded_runs_are_not_in_the_history(bujang):
    def idle(task, forced):
        task.discard = True

    bujang.periodic.register(PeriodicTask("i", "idle", idle, 60), first=time.time())
    bujang.periodic._tick()
    assert bujang.janitor.history(name="idle") == []
    assert bujang.state.active_tasks() == []


def test_without_interval_runs_when_set(bujang):
    calls = []
    bujang.periodic.register(_task(calls, id="c", interval=None))
    assert bujang.periodic._tick() == 0
    bujang.periodic.set_next("c", time.time() - 1)
    assert bujang.periodic._tick() == 1
    (row,) = bujang.state.periodic_rows(["c"])
    assert row["next_run"] is None


def test_retain_drops_the_rows_of_removed_tasks(bujang):
    calls = []
    bujang.periodic.register(_task(calls, id="sync:alpha"))
    bujang.periodic.register(_task(calls, id="sync:gone"))
    bujang.periodic.retain("sync:", ["sync:alpha"])
    assert [r["id"] for r in bujang.state.periodic_rows()] == ["sync:alpha"]


def test_run_now_without_the_loop(bujang):
    calls = []
    bujang.periodic.register(_task(calls))
    rows = bujang.periodic.run_now(["t"], wait=5)
    assert calls == [True] and rows["t"]["result"] == "done"


def test_start_registers_and_runs_in_the_background(tmp_path):
    b = make_bujang(tmp_path, sync_interval=30, book_keeping_interval=3600, book_keeping_on_start=False)
    b.start()
    try:
        ids = {r["id"] for r in b.state.periodic_rows()}
        assert {"sync:alpha", "book_keeping:alpha", "reindex", "janitor_prune"} <= ids
        end = time.time() + 10
        while time.time() < end:
            (prune,) = b.state.periodic_rows(["janitor_prune"])
            if prune["last_ended"]:
                break
            time.sleep(0.05)
        assert prune["last_status"] == "ok"
    finally:
        b.stop()


def test_slow_rsync_asks_for_a_book_keeping(tmp_path):
    b = make_bujang(tmp_path, book_keeping_interval=3600, book_keeping_slow_rsync=2.5, book_keeping_min_interval=300)
    b._register_cluster_tasks()
    row = lambda: b.state.periodic_rows(["book_keeping:alpha"])[0]  # noqa: E731
    with b.use_cluster(b.clusters["alpha"]):
        b._book_keeping_after(1.0)
        assert row()["requested"] is None
        # not from the book keeping itself
        token = P.current.set("book_keeping:alpha")
        b._book_keeping_after(10.0)
        P.current.reset(token)
        assert row()["requested"] is None
        b._book_keeping_after(10.0)
        assert row()["requested"] is not None


def test_job_environment(bujang):
    env = bujang.job_environment("alpha", "train")
    values = {v["name"]: v["value"] for v in env["variables"]}
    assert env["job_id"] == "train_xxxxxxxx"
    assert values["BUJANG_JOB_DIR"].endswith("/train_xxxxxxxx")
    assert bujang.job_environment("alpha")["job_id"] == "xxxxxxxx"
    assert values["BUJANG_OUTPUT_DIR"] == values["BUJANG_JOB_DIR"] + "/output"
    assert values["BUJANG_TMP_DIR"] == "/tmp/$SLURM_JOB_ID"
    remote_folder = os.path.dirname(values["BUJANG_JOB_DIR"])
    assert values["BUJANG_WORKSPACE_DIR"] == os.path.dirname(remote_folder) + "/workspace/train_xxxxxxxx"
    assert bujang.job_environment("nope")[1] == 404
