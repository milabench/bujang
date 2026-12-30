"""bujang.remote: the calls to a cluster in one place. A refresh runs a command for many keys (batched,
one throttle for all), stores what changed where the reads find it, reindexes it once and counts it."""

import json
import os
import threading
import time

import pytest

from bujang import remote as C
from bujang.remote.commands import (
    NODES,
    PING,
    RSYNC_JOB,
    SACCT,
    SCONTROL,
    SINFO,
    SQUEUE,
    cluster_info,
    refresh_states,
    sinfo_path,
    summarize_nodes,
    summarize_sinfo,
)


@pytest.fixture
def connected(bujang, monkeypatch):
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": True})
    return bujang


def calls(runner, word):
    return [c for c in runner.calls if c[0] == "remote" and word in c[2]]


def make_job(bujang, jr, slurm_id=None, acc_state=None, ssh_state=None, cluster="alpha"):
    meta = os.path.join(bujang.jobs_folder, jr, "meta")
    os.makedirs(meta, exist_ok=True)
    with open(os.path.join(meta, "cluster.txt"), "w") as fp:
        fp.write(cluster)
    if slurm_id:
        with open(os.path.join(meta, "job_id.txt"), "w") as fp:
            fp.write(str(slurm_id))
    if acc_state:
        with open(os.path.join(meta, "acc.json"), "w") as fp:
            json.dump(entry(jr, slurm_id, acc_state), fp)
    if ssh_state:
        with open(os.path.join(meta, "executor.txt"), "w") as fp:
            fp.write("ssh dm1")
        with open(os.path.join(meta, "state"), "w") as fp:
            fp.write(ssh_state)
    bujang.index_job(jr)
    return os.path.dirname(meta)


def entry(jr, sid, state):
    return {"job_id": int(sid), "state": {"current": [state]}, "comment": {"job": f"jr_job_id={jr}"}}


def sacct(*jobs):
    return json.dumps({"jobs": [entry(jr, sid, state) for jr, sid, state in jobs]})


def acc_state(bujang, jr):
    return ((bujang.state.job(jr) or {}).get("acc") or {}).get("state", {}).get("current")


#
# sacct: one call for many jobs, every field of the index follows
#
def test_one_sacct_stores_and_reindexes(connected, runner):
    bujang = connected
    make_job(bujang, "a_0", slurm_id=500, acc_state="RUNNING")
    make_job(bujang, "a_1", slurm_id=501, acc_state="RUNNING")
    make_job(bujang, "a_2", slurm_id=502)
    answer = sacct(("a_0", "500", "RUNNING"), ("a_1", "501", "COMPLETED"), ("x", "502", "FAILED"))
    runner.rules.insert(0, (r"sacct --json -j 500,501,502", answer))

    result = C.refresh(SACCT, bujang, ["a_0", "a_1", "a_2"])
    assert result.calls == 1 and len(calls(runner, "sacct")) == 1
    # a_0 did not change; a_2's id is another job's: not taken
    assert result.changed == ["a_1"]
    assert set(result.values) == {"a_0", "a_1"}
    # the index has the accounting, the state and whether the job is over: from one call
    assert acc_state(bujang, "a_1") == ["COMPLETED"]
    assert bujang.state.job("a_1")["settled"]
    assert acc_state(bujang, "a_2") is None


def test_throttled_keys_are_not_asked_again(connected, runner):
    bujang = connected
    bujang.config.min_refresh_interval = 30
    make_job(bujang, "train_aaaa1111", slurm_id=101, acc_state="RUNNING")
    make_job(bujang, "other_bbbb2222", slurm_id=102)

    C.refresh(SACCT, bujang, ["train_aaaa1111"])
    result = C.refresh(SACCT, bujang, ["train_aaaa1111", "other_bbbb2222"])
    # the first is given back from the last answer, only the second is asked
    assert result.throttled == ["train_aaaa1111"]
    assert result.values["train_aaaa1111"]["state"]["current"] == ["COMPLETED"]
    assert [c[2] for c in calls(runner, "sacct")] == ["sacct --json -j 101", "sacct --json -j 102"]

    C.refresh(SACCT, bujang, ["train_aaaa1111"], force=True)
    assert len(calls(runner, "sacct")) == 3


def test_jobs_without_slurm_id_are_not_asked(connected, runner):
    make_job(connected, "broken_cccc3333")
    result = C.refresh(SACCT, connected, ["broken_cccc3333"])
    assert result.calls == 0 and not calls(runner, "sacct")


def test_no_connection_no_call_asked_again_later(bujang, runner, monkeypatch):
    make_job(bujang, "train_aaaa1111", slurm_id=101)
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": False, "reason": "login"})
    result = C.refresh(SACCT, bujang, ["train_aaaa1111"])
    assert result.skipped == {"alpha": "login"} and not calls(runner, "sacct")

    # not throttled: once connected, it is asked
    bujang.config.min_refresh_interval = 30
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": True})
    assert C.refresh(SACCT, bujang, ["train_aaaa1111"]).calls == 1


def test_login_needed_during_the_call_is_a_skip(connected, runner, monkeypatch):
    make_job(connected, "train_aaaa1111", slurm_id=101)
    monkeypatch.setattr(connected, "_needs_login", lambda host: "alpha needs a login")
    result = C.refresh(SACCT, connected, ["train_aaaa1111"])
    assert result.skipped == {"alpha": "alpha needs a login"} and not result.errors


def test_a_failed_call_is_an_error_and_counted(connected, runner):
    make_job(connected, "train_aaaa1111", slurm_id=101)
    runner.rules.insert(0, (r"sacct", {"success": False, "stdout": "", "stderr": "slurmdbd down", "returncode": 1}))
    result = C.refresh(SACCT, connected, ["train_aaaa1111"])
    assert "slurmdbd down" in result.errors["alpha"]
    (row,) = [r for r in C.stats(connected) if r["command"] == "sacct"]
    assert (row["calls"], row["failed"], row["changed"]) == (1, 1, 0)
    assert "slurmdbd down" in row["last_error"]


def test_background_refresh(connected, runner):
    make_job(connected, "train_aaaa1111", slurm_id=101, acc_state="RUNNING")
    done = threading.Event()
    real = connected.index_jobs

    def index_jobs(ids=None, deep=False):
        out = real(ids, deep)
        done.set()
        return out

    connected.index_jobs = index_jobs
    assert C.refresh(SACCT, connected, ["train_aaaa1111"], wait=False) is None
    assert done.wait(5)
    assert acc_state(connected, "train_aaaa1111") == ["COMPLETED"]


def test_stats(connected, runner):
    connected.config.min_refresh_interval = 30
    make_job(connected, "train_aaaa1111", slurm_id=101, acc_state="RUNNING")
    C.refresh(SACCT, connected, ["train_aaaa1111"])
    C.refresh(SACCT, connected, ["train_aaaa1111"])
    (row,) = [r for r in C.stats(connected) if r["command"] == "sacct"]
    assert {k: row[k] for k in ("refreshes", "calls", "asked", "throttled", "answered", "changed")} == {
        "refreshes": 2,
        "calls": 1,
        "asked": 2,
        "throttled": 1,
        "answered": 1,
        "changed": 1,
    }


#
# The other commands
#
def test_scontrol_into_info_json(connected, runner):
    folder = make_job(connected, "train_aaaa1111", slurm_id=101)
    result = C.refresh(SCONTROL, connected, ["train_aaaa1111"])
    assert result.changed == ["train_aaaa1111"]
    with open(os.path.join(folder, "meta", "info.json")) as fp:
        assert json.load(fp)["batch_host"] == "cn-a001"
    assert connected.state.job("train_aaaa1111")["info"]["batch_host"] == "cn-a001"


def test_ssh_step_states_in_one_call(connected, runner):
    make_job(connected, "merge_dddd4444", ssh_state="PENDING")
    make_job(connected, "copy_eeee5555", ssh_state="RUNNING")
    make_job(connected, "train_aaaa1111", slurm_id=101)
    runner.rules.insert(0, (r"meta/state", "merge_dddd4444 COMPLETED\ncopy_eeee5555 RUNNING\n"))

    results = refresh_states(connected, ["merge_dddd4444", "copy_eeee5555", "train_aaaa1111"])
    assert set(results) == {"sacct", "ssh_state"}
    assert len(calls(runner, "meta/state")) == 1
    assert results["ssh_state"].changed == ["merge_dddd4444"]
    assert connected.state.job("merge_dddd4444")["settled"]
    assert not connected.state.job("copy_eeee5555")["settled"]


def test_rsync_job(connected, runner):
    make_job(connected, "train_aaaa1111", slurm_id=101)
    result = C.refresh(RSYNC_JOB, connected, ["train_aaaa1111"])
    assert result.calls == 1 and result.values["train_aaaa1111"] == {"changed": False}
    assert [c for c in runner.calls if c[0] == "local" and c[1] == "rsync"]


def test_squeue_and_ping(connected, runner):
    queue = C.refresh(SQUEUE, connected, ["alpha"]).values["alpha"]
    assert [(j["job_id"], j["jr_job_id"], j["cluster"]) for j in queue] == [
        (101, "train_aaaa1111", "alpha"),
        (102, None, "alpha"),
    ]
    assert C.refresh(PING, connected, ["alpha"]).values == {"alpha": {"status": "online"}}
    runner.rules.insert(0, (r"sinfo", {"success": False, "stdout": "", "stderr": "maintenance", "returncode": 1}))
    status = C.refresh(PING, connected, ["alpha"], force=True).values["alpha"]
    assert status == {"status": "offline", "reason": "maintenance"}


#
# sinfo --json: once a day, kept on disk, summarized for a page
#
def _group(partition, states, nodes, cpus, allocated, gres="", memory=512000, limit=2880, reason=""):
    """A node group of sinfo --json as Slurm 25.11 gives it (the fields the summary reads)"""
    time_limit = {"set": True, "infinite": False, "number": limit} if limit else {"set": False, "infinite": True}
    return {
        "partition": {"name": partition, "partition": {"state": ["UP"]}, "maximums": {"time": time_limit},
                      "defaults": {"time": {"set": True, "infinite": False, "number": 60}}},
        "node": {"state": states},
        "nodes": {"total": len(nodes), "nodes": nodes},
        "cpus": {"total": cpus, "allocated": allocated, "idle": cpus - allocated},
        "gres": {"total": gres, "used": ""},
        "memory": {"maximum": memory},
        "reason": {"description": reason},
    }  # fmt: skip


SINFO_23 = {
    "sinfo": [
        _group("main", ["IDLE"], ["cn-a001", "cn-a002"], 128, 0, "gpu:a100:4(S:0-1)"),
        _group("main", ["MIXED", "PLANNED"], ["cn-b001"], 64, 16, "gpu:h100:8(S:0-1),shard:16", memory=1024000),
        _group("main", ["MIXED", "DRAIN"], ["cn-c001"], 64, 8, reason="GDCM-2067"),
        _group("long", ["IDLE"], ["cn-a001", "cn-a002"], 128, 0, "gpu:a100:4(S:0-1)", limit=None),
    ],
    "meta": {"slurm": {"version": {"major": "25", "minor": "11", "micro": "8"}}},
}


def _node(name, partitions, states, cpus, alloc, gres="", used="", memory=512000, alloc_memory=0, reason=""):
    """A node of scontrol show nodes --json as Slurm 25.11 gives it (the fields the summary reads)"""
    return {"name": name, "partitions": partitions, "state": states, "cpus": cpus, "alloc_cpus": alloc,
            "real_memory": memory, "alloc_memory": alloc_memory, "gres": gres, "gres_used": used,
            "reason": reason}  # fmt: skip


NODES_25 = {
    "nodes": [
        _node("cn-a001", ["main", "long"], ["IDLE"], 64, 0, "gpu:a100:4(S:0-1)", "gpu:a100:0(IDX:N/A)"),
        _node("cn-a002", ["main", "long"], ["MIXED"], 64, 32, "gpu:a100:4(S:0-1)", "gpu:a100:3(IDX:0-2)",
              alloc_memory=100000),
        _node("cn-b001", ["main"], ["MIXED", "PLANNED"], 64, 16, "gpu:h100:8(S:0-1),shard:16",
              "gpu:h100:8(IDX:0-7),shard:0", memory=1024000),
        _node("cn-c001", ["main", "grace"], ["MIXED", "DRAIN"], 64, 8, reason="GDCM-2067"),
    ],
    "meta": {"slurm": {"version": {"major": "25", "minor": "11", "micro": "8"}}},
}  # fmt: skip


def test_summarize_nodes():
    out = summarize_nodes(NODES_25)
    total = out["total"]
    # every node once, its GPUs in use summed (sinfo cannot: it gives one node's use for a group)
    assert (total["nodes"], total["cpus"], total["cpus_allocated"], total["unavailable"]) == (4, 256, 56, 1)
    assert total["gres"] == {"gpu:a100": 8, "gpu:h100": 8, "shard": 16}
    assert total["gres_used"] == {"gpu:a100": 3, "gpu:h100": 8, "shard": 0}
    assert (total["memory_total_mb"], total["memory_allocated_mb"]) == (2560000, 100000)
    # a node counts in each of its partitions
    parts = out["partitions"]
    assert {k: v["nodes"] for k, v in parts.items()} == {"main": 4, "long": 2, "grace": 1}
    assert parts["long"]["gres_used"] == {"gpu:a100": 3} and parts["long"]["cpus_allocated"] == 32
    assert out["unavailable"] == [
        {"node": "cn-c001", "states": ["MIXED", "DRAIN"], "reason": "GDCM-2067", "partitions": ["grace", "main"]}
    ]


def test_gpu_digest_counts_each_node_once():
    rows = {r["type"]: r for r in summarize_nodes(NODES_25)["gpus"]}
    assert list(rows) == ["a100", "h100", None]  # most GPUs first, the nodes without a GPU last
    a100 = rows["a100"]
    assert (a100["nodes"], a100["gpus"], a100["nodes_free"]) == (2, 8, 1)
    assert a100["kinds"] == [{"type": "a100", "per_node": 4, "total": 8, "allocated": 3, "free": 5, "unavailable": 0}]
    assert (a100["node_gpus"], a100["node_cpus"], a100["node_memory_mb"]) == (4, 64, 512000)
    assert rows["h100"]["kinds"][0]["free"] == 0
    # a drained node: not free, counted apart
    assert rows[None]["nodes_unavailable"] == 1 and rows[None]["gpus"] == 0 and rows[None]["kinds"] == []
    assert sum(r["nodes"] for r in rows.values()) == 4


def test_gpu_digest_mig_slices():
    """A node whose 4 H100 are each split 3g + 2g + 2x1g: one row, a bar per slice size, 4 physical GPUs"""
    h = "gpu:nvidia_h100_80gb_hbm3"
    mig = f"{h}_3g.40gb:4(S:0-1),{h}_2g.20gb:4(S:0-1),{h}_1g.10gb:8(S:0-1)"
    used = f"{h}_3g.40gb:4(IDX:0,4,8,12),{h}_2g.20gb:1(IDX:1),{h}_1g.10gb:0"
    node = {"cpus": 48, "alloc_cpus": 8, "real_memory": 1000, "alloc_memory": 10, "partitions": ["gpu"]}
    data = {
        "nodes": [
            {**node, "name": "fc1", "state": ["MIXED"], "gres": mig, "gres_used": used},
            {**node, "name": "fc2", "state": ["IDLE", "DRAIN"], "gres": mig, "gres_used": ""},
        ]
    }
    (row,) = summarize_nodes(data)["gpus"]
    assert (row["type"], row["mig"], row["nodes"], row["gpus"], row["node_gpus"]) == (
        "h100_80gb_hbm3 MIG",
        True,
        2,
        8,
        4,
    )
    assert [(k["type"], k["total"], k["allocated"], k["free"], k["unavailable"]) for k in row["kinds"]] == [
        ("3g.40gb", 8, 4, 0, 4),
        ("2g.20gb", 8, 1, 3, 4),
        ("1g.10gb", 16, 0, 8, 8),
    ]


def test_cluster_info_merges_limits_and_usage(connected, runner):
    runner.rules.insert(0, (r"sinfo --json", json.dumps(SINFO_23)))
    runner.rules.insert(0, (r"scontrol show nodes --json", json.dumps(NODES_25)))
    C.refresh(SINFO, connected, ["alpha"])
    only_limits = cluster_info(connected, "alpha")
    assert only_limits["usage_as_of"] is None and only_limits["total"]["gres_used"] is None

    C.refresh(NODES, connected, ["alpha"])
    info = cluster_info(connected, "alpha")
    assert info["as_of"] and info["usage_as_of"]
    parts = {p["name"]: p for p in info["partitions"]}
    # sinfo's limits, scontrol's counts; a partition sinfo did not list has no limits
    assert parts["main"]["time_limit"] == 2880 and parts["main"]["nodes"] == 4
    assert parts["main"]["gres_used"] == {"gpu:a100": 3, "gpu:h100": 8, "shard": 0}
    assert parts["main"]["cpus_idle"] == 256 - 56
    assert parts["grace"]["time_limit"] is None and parts["grace"]["nodes"] == 1
    assert info["total"]["gres_used"]["gpu:a100"] == 3 and len(info["unavailable"]) == 1
    assert only_limits["gpus"] is None and [r["type"] for r in info["gpus"]] == ["a100", "h100", None]


def test_summarize_sinfo():
    out = summarize_sinfo(SINFO_23)
    assert out["version"] == "25.11.8"
    (main,) = [p for p in out["partitions"] if p["name"] == "main"]
    assert main["state"] == "UP" and main["nodes"] == 4
    # by the first state Slurm gives; a drained node cannot run jobs
    assert main["states"] == {"IDLE": 2, "MIXED": 2} and main["unavailable"] == 1
    assert (main["cpus"], main["cpus_allocated"], main["cpus_idle"]) == (256, 24, 232)
    assert main["gres"] == {"gpu:a100": 8, "gpu:h100": 8, "shard": 16}
    assert (main["memory_mb"], main["default_time"], main["time_limit"]) == (1024000, 60, 2880)
    (long,) = [p for p in out["partitions"] if p["name"] == "long"]
    assert long["time_limit"] == "infinite"
    # a node in two partitions counts once
    total = out["total"]
    assert (total["nodes"], total["cpus"], total["cpus_allocated"], total["unavailable"]) == (4, 256, 24, 1)
    assert total["gres"] == {"gpu:a100": 8, "gpu:h100": 8, "shard": 16}
    assert out["unavailable"] == [
        {"node": "cn-c001", "states": ["MIXED", "DRAIN"], "reason": "GDCM-2067", "partitions": ["main"]}
    ]


def test_summarize_old_sinfo():
    old = {"nodes": [{"name": "n1", "partitions": ["gpu"], "state": "idle", "cpus": 32, "alloc_cpus": 8,
                      "gres": "gpu:v100:2", "real_memory": 190000}]}  # fmt: skip
    (p,) = summarize_sinfo(old)["partitions"]
    assert (p["name"], p["nodes"], p["cpus_idle"], p["gres"]) == ("gpu", 1, 24, {"gpu:v100": 2})


def test_sinfo_once_a_day_across_restarts(connected, runner):
    runner.rules.insert(0, (r"sinfo --json", json.dumps(SINFO_23)))
    assert cluster_info(connected, "alpha")["as_of"] is None

    result = C.refresh(SINFO, connected, ["alpha"])
    assert result.changed == ["alpha"] and os.path.exists(sinfo_path(connected, "alpha"))
    info = cluster_info(connected, "alpha")
    assert info["as_of"] and info["total"]["nodes"] == 4

    # a restart forgets what was asked in memory: the file says it is recent
    C.reset(connected)
    result = C.refresh(SINFO, connected, ["alpha"])
    assert result.throttled == ["alpha"] and result.values["alpha"] == SINFO_23
    assert len(calls(runner, "sinfo --json")) == 1

    # the Refresh of a page
    C.refresh(SINFO, connected, ["alpha"], force=True)
    assert len(calls(runner, "sinfo --json")) == 2

    # a day later
    old = time.time() - 25 * 3600
    os.utime(sinfo_path(connected, "alpha"), (old, old))
    C.reset(connected)
    C.refresh(SINFO, connected, ["alpha"])
    assert len(calls(runner, "sinfo --json")) == 3


def test_sinfo_path_checks_the_name(bujang):
    with pytest.raises(ValueError):
        sinfo_path(bujang, "../etc")


def test_cluster_sinfo_routes(connected, runner, monkeypatch):
    import bujang.remote.commands as commands

    runner.rules.insert(0, (r"sinfo --json", json.dumps(SINFO_23)))
    runner.rules.insert(0, (r"scontrol show nodes --json", json.dumps(NODES_25)))
    assert connected.cluster_sinfo("nope") == ({"error": "Unknown cluster: nope"}, 404)

    # never asked: the page gets nothing yet, the cluster is asked in the background (here inline)
    asked = []
    real = commands.refresh

    def inline(command, bujang, keys, **kw):
        asked.append((command.name, list(keys), kw.get("wait")))
        return real(command, bujang, keys, **{**kw, "wait": True})

    monkeypatch.setattr(commands, "refresh", inline)
    first = connected.cluster_sinfo("alpha")
    assert first["as_of"] is None and first["refreshing"] and first["partitions"] == []
    assert asked == [("sinfo", ["alpha"], False), ("nodes", ["alpha"], False)]

    # asked: the summary, no new call (sinfo for a day, the nodes for 5 minutes)
    second = connected.cluster_sinfo("alpha")
    assert second["as_of"] and second["usage_as_of"] and not second["refreshing"]
    assert second["total"]["nodes"] == 4 and second["total"]["gres_used"]["gpu:h100"] == 8
    assert len(calls(runner, "sinfo --json")) == 1 and len(calls(runner, "scontrol show nodes")) == 1

    # the usage, 5 minutes later: asked again, the limits are not
    old = time.time() - 301
    os.utime(sinfo_path(connected, "alpha", "nodes.json"), (old, old))
    C.reset(connected)
    assert connected.cluster_sinfo("alpha")["refreshing"]
    assert len(calls(runner, "sinfo --json")) == 1 and len(calls(runner, "scontrol show nodes")) == 2

    # the Refresh button asks both now
    third = connected.cluster_sinfo_refresh("alpha")
    assert len(calls(runner, "sinfo --json")) == 2 and len(calls(runner, "scontrol show nodes")) == 3
    assert "error" not in third


def test_cluster_sinfo_refresh_says_why(bujang, runner, monkeypatch):
    monkeypatch.setattr(bujang, "cluster_connection", lambda cluster, force=False: {"ok": False, "reason": "login"})
    out = bujang.cluster_sinfo_refresh("alpha")
    assert out["error"] == "login" and out["as_of"] is None


def test_fake_slurm_sinfo_and_nodes_json():
    from bujang.server.fakeslurm import PARTITION, FakeSlurm

    (p,) = summarize_sinfo(json.loads(json.dumps(FakeSlurm._sinfo_json(0))))["partitions"]
    assert p["name"] == PARTITION and p["states"] == {"IDLE": 1} and p["cpus"] >= 1
    usage = summarize_nodes(json.loads(json.dumps(FakeSlurm._nodes_json(1))))
    assert usage["partitions"][PARTITION]["states"] == {"MIXED": 1} and usage["total"]["nodes"] == 1


#
# The routes that use it
#
def test_job_status_route(connected, runner):
    """GET /jobs/<id>/status/<slurm id>: the index once over, else sacct first (stored, reindexed)"""
    make_job(connected, "train_aaaa1111", slurm_id=101, acc_state="RUNNING")
    # the fixture's sacct says 101 is COMPLETED
    assert connected.job_status("train_aaaa1111", 101) == {"status": "COMPLETED"}
    assert len(calls(runner, "sacct")) == 1
    assert connected.state.job("train_aaaa1111")["settled"]
    # over: the index answers, no ssh
    assert connected.job_status("train_aaaa1111", 101) == {"status": "COMPLETED"}
    assert len(calls(runner, "sacct")) == 1


def test_job_status_route_pending_reason(connected, runner):
    make_job(connected, "wait_ffff6666", slurm_id=103)
    runner.rules.insert(0, (r"sacct --json -j 103", sacct(("wait_ffff6666", "103", "PENDING"))))
    runner.rules.insert(0, (r"squeue -h -o %Q:%y:%r", "1000:0:JobHeldUser\n"))
    assert connected.job_status("wait_ffff6666", 103) == {
        "status": "PENDING",
        "reason": "JobHeldUser",
        "held": True,
        "priority": 1000,
        "nice": 0,
    }


def test_set_priority(connected, runner):
    runner.rules.insert(0, (r"scontrol update JobId=103 Priority=5 Nice=-2", ""))
    assert connected.set_priority("103", cluster="alpha", body={"priority": "5", "nice": -2})["success"]
    assert calls(runner, "scontrol update JobId=103 Priority=5 Nice=-2")
    assert connected.set_priority("103", cluster="alpha", body={})[1] == 400
    assert connected.set_priority("103", cluster="alpha", body={"priority": "x"})[1] == 400
