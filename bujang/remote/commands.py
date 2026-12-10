"""The calls to a cluster, each with where its answer is kept.

=============  ==================  =====================================  ====================================
Command        Keys                On the cluster                         Kept in (then the index)
=============  ==================  =====================================  ====================================
``SACCT``      job ids             ``sacct --json -j <ids>`` (200/call)   ``meta/acc.json``
``SCONTROL``   job ids             ``scontrol show job --json <id>``      ``meta/info.json``
``SSH_STATE``  ssh step ids        ``cat <step>/meta/state`` (200/call)   ``meta/state``
``RSYNC_JOB``  job ids             rsync of the job folder                the job folder itself
``SQUEUE``     cluster names       ``squeue --json -u $USER``             not kept: ``Result.values``
``PING``       cluster names       ``sinfo -h``                           not kept: ``Result.values``
``SINFO``      cluster names       ``sinfo --json`` (once a day)          ``<local_cache>/clusters/<name>/sinfo.json``
``NODES``      cluster names       ``scontrol show nodes --json`` (5 min)  ``<local_cache>/clusters/<name>/nodes.json``
=============  ==================  =====================================  ====================================

One call answers for every field its output holds: a sacct refresh updates ``acc.json``, and the
index rebuilt from it gives the accounting, the state and whether the job is over, together.

:func:`refresh_states` picks the command for each job: sacct for a Slurm job, ``meta/state`` for an
ssh step. :func:`cluster_info` reads what ``SINFO`` kept: the partitions, nodes, CPUs and GPUs of a cluster.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter

from ..server.agent import read_tag
from . import Command, check_result, refresh

# a Slurm job id as job_id.txt has it (123, 123_4 for an array task)
_SLURM_ID = re.compile(r"\d+(_\d+)?")
# a job id that goes in a shell command
_SAFE_ID = re.compile(r"[A-Za-z0-9._-]+")


def _ssh(bujang, command, *, timeout=15, name=None) -> dict:
    """`command` on the current cluster (Bujang.remote_command: timed on the Janitor page)"""
    return check_result(bujang.remote_command(bujang.ssh_host(), command, timeout=timeout, name=name))


def _write_text(path, text) -> bool:
    """Write `text` unless the file has it already: True when it changed"""
    try:
        with open(path) as fp:
            if fp.read() == text:
                return False
    except OSError:
        pass
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fp:
        fp.write(text)
    return True


def _meta(bujang, jr_job_id, name) -> str:
    return os.path.join(bujang.job_dir(jr_job_id), "meta", name)


def is_ssh_step(bujang, jr_job_id) -> bool:
    """A pipeline step run over ssh on a data mover: no Slurm id, its state in meta/state"""
    return os.path.exists(_meta(bujang, jr_job_id, "executor.txt"))


class _JobCommand(Command):
    """Keys are job ids, asked on the cluster the job was submitted to"""

    def cluster_of(self, bujang, jr_job_id):
        return bujang.job_cluster(jr_job_id) or bujang.default_cluster

    def slurm_ids(self, bujang, keys) -> dict:
        """job id -> its Slurm id, for the jobs that have one (the index, else meta/)"""
        rows = {r["jr_job_id"]: r for r in bujang.state.jobs(kind=None, ids=keys)}
        out = {}
        for jr in keys:
            sid = (rows.get(jr) or {}).get("slurm_id") or bujang.job_slurm_id(jr)
            if sid and _SLURM_ID.fullmatch(str(sid)):
                out[jr] = str(sid)
        return out


class Sacct(_JobCommand):
    """The accounting of Slurm jobs, one call for up to `batch` of them"""

    name = "sacct"
    batch = 200

    def args(self, bujang, keys):
        return self.slurm_ids(bujang, keys)

    def run(self, bujang, cluster, args):
        ids = ",".join(sorted(set(args.values())))
        result = _ssh(bujang, f"sacct --json -j {ids}", timeout=60, name="sacct")
        entries = json.loads(result["stdout"]).get("jobs") or []
        # a requeued job has several entries: the last one is the current one
        by_id = {str(e.get("job_id")): e for e in entries if isinstance(e, dict)}
        # the same Slurm id on another cluster, or another user's: not this job's
        return {jr: by_id[sid] for jr, sid in args.items() if sid in by_id and bujang.belongs_to_job(jr, by_id[sid])}

    def store(self, bujang, jr_job_id, value):
        with bujang.use_cluster(jr_job_id=jr_job_id):
            return bujang._write_acc(jr_job_id, value)


class Scontrol(_JobCommand):
    """The Slurm record of a job (node, reason, times), one call per job"""

    name = "scontrol"

    def args(self, bujang, keys):
        return self.slurm_ids(bujang, keys)

    def run(self, bujang, cluster, args):
        (jr, sid), *_ = args.items()
        result = _ssh(bujang, f"scontrol show job --json {sid}", name="scontrol")
        jobs = json.loads(result["stdout"]).get("jobs") or []
        if jobs and bujang.belongs_to_job(jr, jobs[0]):
            return {jr: jobs[0]}
        return {}

    def store(self, bujang, jr_job_id, value):
        from ..server.jsonutil import dumps

        return _write_text(_meta(bujang, jr_job_id, "info.json"), dumps(value))


class SshState(_JobCommand):
    """The runner state of ssh steps (meta/state on the cluster), one call for up to `batch` of them.
    A step whose folder is gone (book keeping) says nothing: its synced copy stays."""

    name = "ssh_state"
    batch = 200

    def args(self, bujang, keys):
        return {jr: jr for jr in keys if _SAFE_ID.fullmatch(str(jr)) and is_ssh_step(bujang, jr)}

    def run(self, bujang, cluster, args):
        folder = bujang.remote_folder()
        script = (
            f"cd {folder} || exit 0; for d in {' '.join(args)}; do "
            '[ -f "$d/meta/state" ] && echo "$d $(cat "$d/meta/state")"; done; true'
        )
        result = _ssh(bujang, f"'{script}'", name="ssh step states")
        out = {}
        for line in result["stdout"].splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] in args:
                out[parts[0]] = parts[1]
        return out

    def store(self, bujang, jr_job_id, value):
        path = _meta(bujang, jr_job_id, "state")
        try:
            with open(path) as fp:
                if fp.read().strip() == value:
                    return False
        except OSError:
            pass
        return _write_text(path, f"{value}\n")


class RsyncJob(_JobCommand):
    """The job folder, copied back (only what changed comes over): its logs, outputs and meta files.
    The answer is whether the folder changed; the rsync indexes the job itself."""

    name = "rsync_job"
    reindex = False

    def run(self, bujang, cluster, args):
        (jr, _), *_ = args.items()
        before = (bujang.state.job(jr) or {}).get("signature")
        # Bujang.rsync_jobrunner_job: not again right after a full sync of the cluster, waits 10 s at
        # most for another rsync of the cluster
        if bujang.rsync_jobrunner_job(jr_job_id=jr) != 0:
            raise RuntimeError("rsync of the job failed")
        after = (bujang.state.job(jr) or {}).get("signature")
        return {jr: {"changed": after != before}}

    def store(self, bujang, jr_job_id, value):
        return bool(value.get("changed"))


class _ClusterCommand(Command):
    """Keys are cluster names; nothing is kept but the answer (`Result.values`)"""

    reindex = False

    def cluster_of(self, bujang, name):
        return bujang.clusters.get(name)


class Squeue(_ClusterCommand):
    """The user's pending and running Slurm jobs on a cluster, with the bujang id of each (Bujang.jobs)"""

    name = "squeue"

    def run(self, bujang, cluster, args):
        result = _ssh(bujang, "'squeue --json -u $USER'", timeout=5, name="ssh squeue")
        jobs = json.loads(result["stdout"]).get("jobs") or []
        for job in jobs:
            job["jr_job_id"] = None
            job["cluster"] = cluster.name
            comment = job.get("comment")
            if isinstance(comment, str):
                for kv in comment.split(";"):
                    k, sep, v = kv.partition("=")
                    if sep and "=" not in v:
                        job[k] = v
            job["agent"] = None
            if job["jr_job_id"] and _SAFE_ID.fullmatch(job["jr_job_id"]):
                try:
                    job["agent"] = read_tag(bujang.job_dir(job["jr_job_id"]))
                except Exception:
                    pass
        return {cluster.name: jobs}


class Ping(_ClusterCommand):
    """Whether Slurm answers on a cluster: {status: online}, or {status: offline, reason} (maintenance)"""

    name = "ping"

    def run(self, bujang, cluster, args):
        result = bujang.remote_command(bujang.ssh_host(), "sinfo -h", timeout=5, name="ssh sinfo")
        if result.get("not_connected"):
            check_result(result)
        if result.get("success"):
            return {cluster.name: {"status": "online"}}
        return {cluster.name: {"status": "offline", "reason": result.get("stderr")}}


def sinfo_path(bujang, name, filename="sinfo.json") -> str:
    """Where the last answer about cluster `name` is kept (sinfo.json, nodes.json)"""
    if not _SAFE_ID.fullmatch(str(name or "")):
        raise ValueError(f"invalid cluster name: {name!r}")
    return os.path.join(bujang.local_cache, "clusters", name, filename)


class _KeptJson(_ClusterCommand):
    """A JSON answer about a cluster, kept whole in <local_cache>/clusters/<name>/<filename>: its age says
    when to ask again, across restarts"""

    command = ""
    filename = ""

    def run(self, bujang, cluster, args):
        result = _ssh(bujang, self.command, timeout=60, name=f"ssh {self.command}")
        data = json.loads(result["stdout"])
        if not isinstance(data, dict):
            raise ValueError(f"{self.command}: not an object")
        return {cluster.name: data}

    def store(self, bujang, name, value):
        return _write_text(sinfo_path(bujang, name, self.filename), json.dumps(value))

    def stored(self, bujang, name):
        path = sinfo_path(bujang, name, self.filename)
        try:
            with open(path) as fp:
                return os.path.getmtime(path), json.load(fp)
        except (OSError, ValueError):
            return None


class Sinfo(_KeptJson):
    """The partitions of a cluster and their limits (sinfo --json): they seldom change, asked once a day
    at most (force: the Refresh of a page). cluster_info summarizes it."""

    name = "sinfo"
    gap = 24 * 3600
    command = "sinfo --json"
    filename = "sinfo.json"


class Nodes(_KeptJson):
    """What each node of a cluster has and has allocated (scontrol show nodes --json: CPUs, memory, GPUs
    in use): it changes all the time, asked when a page shows it, every 5 minutes at most."""

    name = "nodes"
    gap = 300
    command = "scontrol show nodes --json"
    filename = "nodes.json"


PING = Ping()
SACCT = Sacct()
SCONTROL = Scontrol()
SSH_STATE = SshState()
RSYNC_JOB = RsyncJob()
SQUEUE = Squeue()
SINFO = Sinfo()
NODES = Nodes()

COMMANDS = {c.name: c for c in (PING, SACCT, SCONTROL, SSH_STATE, RSYNC_JOB, SQUEUE, SINFO, NODES)}


#
# What sinfo --json says, for a page
#
_GRES = re.compile(r"^(?P<name>[^:(]+)(?::(?P<type>[^:(]+))?:(?P<count>\d+)")


def _gres(text) -> list[tuple[str, int]]:
    """ "gpu:a100:4(S:0-1),gpu:v100:2" -> [("gpu:a100", 4), ("gpu:v100", 2)] (per node)"""
    out = []
    for part in re.split(r",(?![^(]*\))", str(text or "")):
        m = _GRES.match(part.strip())
        if m:
            kind = m["name"] + (f":{m['type']}" if m["type"] else "")
            out.append((kind, int(m["count"])))
    return out


def _number(value):
    """A Slurm JSON number: 4, or {"set": true, "infinite": false, "number": 4}"""
    if isinstance(value, dict):
        if value.get("infinite"):
            return "infinite"
        return value.get("number") if value.get("set", True) else None
    return value


# node state flags that make a node unusable (sinfo: DOWN, DRAIN, ...)
UNAVAILABLE = frozenset(
    {"DOWN", "DRAIN", "DRAINED", "DRAINING", "FAIL", "FAILING", "NOT_RESPONDING", "MAINTENANCE", "INVALID", "UNKNOWN"}
)


def _states(value) -> list[str]:
    if isinstance(value, list):
        return [str(v).upper() for v in value if v] or ["UNKNOWN"]
    return [p for p in str(value or "UNKNOWN").upper().replace("+", " ").split() if p] or ["UNKNOWN"]


def _rows(data: dict) -> list[dict]:
    """sinfo --json as rows of nodes alike (partition, node names, states, CPUs, GRES, memory, time limit):
    Slurm 23.02 and later give a "sinfo" list of node groups, older ones a "nodes" list of nodes"""
    rows = []
    for g in data.get("sinfo") or []:
        nodes = g.get("nodes") or {}
        cpus = g.get("cpus") or {}
        partition = g.get("partition") or {}
        names = nodes.get("nodes") or []
        rows.append(
            {
                "partition": partition.get("name") or "",
                "partition_state": "+".join((partition.get("partition") or {}).get("state") or []) or None,
                "nodes": names,
                "count": int(nodes.get("total") or len(names) or 0),
                "states": _states((g.get("node") or {}).get("state")),
                "cpus": int(cpus.get("total") or 0),
                "cpus_allocated": int(cpus.get("allocated") or 0),
                "cpus_idle": int(cpus.get("idle") or 0),
                "gres": (g.get("gres") or {}).get("total") or "",
                "memory_mb": _number((g.get("memory") or {}).get("maximum")),
                "time_limit": _number((partition.get("maximums") or {}).get("time")),
                "default_time": _number((partition.get("defaults") or {}).get("time")),
                "features": (g.get("features") or {}).get("total") or "",
                "reason": (g.get("reason") or {}).get("description") or "",
            }
        )
    if rows:
        return rows
    for n in data.get("nodes") or []:
        cpus = int(n.get("cpus") or 0)
        allocated = int(n.get("alloc_cpus") or 0)
        for partition in n.get("partitions") or [""]:
            rows.append(
                {
                    "partition": partition,
                    "partition_state": None,
                    "nodes": [n.get("name")],
                    "count": 1,
                    "states": _states(n.get("state")),
                    "cpus": cpus,
                    "cpus_allocated": allocated,
                    "cpus_idle": max(0, cpus - allocated),
                    "gres": n.get("gres") or "",
                    "memory_mb": _number(n.get("real_memory")),
                    "time_limit": None,
                    "default_time": None,
                    "features": n.get("features") or "",
                    "reason": n.get("reason") or "",
                }
            )
    return rows


def _version(data: dict) -> str | None:
    v = ((data.get("meta") or {}).get("slurm") or {}).get("version") or {}
    parts = [str(v.get(k)) for k in ("major", "minor", "micro") if v.get(k) not in (None, "")]
    return ".".join(parts) or None


def summarize_sinfo(data: dict) -> dict:
    """What a cluster page shows of sinfo --json.

    partitions: per partition, its state (UP, DOWN), nodes, nodes per state (the first state Slurm gives:
    IDLE, MIXED, ALLOCATED, ...) and how many cannot run jobs (DOWN, DRAIN, ...), CPUs (total, allocated,
    idle), GRES by type (gpu:a100l: 32, counted per node), largest node memory (MB), default and maximum
    time limit (minutes, "infinite"). total: the same for the cluster, a node in two partitions counted
    once. unavailable: the nodes that cannot run jobs, with their states and the reason Slurm gives.

    The GRES in use are not summed: for a group of nodes sinfo gives the use of one of them.
    """
    partitions: dict[str, dict] = {}
    seen: dict[str, tuple[dict, list[str]]] = {}
    for row in _rows(data):
        down = bool(UNAVAILABLE & set(row["states"]))
        p = partitions.setdefault(
            row["partition"],
            {
                "name": row["partition"],
                "state": row["partition_state"],
                "nodes": 0,
                "states": Counter(),
                "unavailable": 0,
                "cpus": 0,
                "cpus_allocated": 0,
                "cpus_idle": 0,
                "gres": Counter(),
                "memory_mb": None,
                "default_time": row["default_time"],
                "time_limit": row["time_limit"],
            },
        )
        p["nodes"] += row["count"]
        p["states"][row["states"][0]] += row["count"]
        p["unavailable"] += row["count"] if down else 0
        for key in ("cpus", "cpus_allocated", "cpus_idle"):
            p[key] += row[key]
        for kind, per_node in _gres(row["gres"]):
            p["gres"][kind] += per_node * row["count"]
        if isinstance(row["memory_mb"], int):
            p["memory_mb"] = max(p["memory_mb"] or 0, row["memory_mb"])
        for name in row["nodes"]:
            entry = seen.setdefault(name, (row, []))
            entry[1].append(row["partition"])

    total = {"nodes": 0, "states": Counter(), "unavailable": 0, "cpus": 0.0, "cpus_allocated": 0.0, "gres": Counter()}
    unavailable = []
    for name, (row, in_partitions) in sorted(seen.items()):
        share = 1 / max(1, len(row["nodes"]))
        total["nodes"] += 1
        total["states"][row["states"][0]] += 1
        total["cpus"] += row["cpus"] * share
        total["cpus_allocated"] += row["cpus_allocated"] * share
        for kind, per_node in _gres(row["gres"]):
            total["gres"][kind] += per_node
        if UNAVAILABLE & set(row["states"]):
            total["unavailable"] += 1
            unavailable.append(
                {
                    "node": name,
                    "states": row["states"],
                    "reason": row["reason"],
                    "partitions": sorted(set(in_partitions)),
                }
            )
    total["cpus"] = round(total["cpus"])
    total["cpus_allocated"] = round(total["cpus_allocated"])

    def plain(d):
        return {**d, "states": dict(d["states"]), "gres": dict(d["gres"])}

    return {
        "version": _version(data),
        "partitions": [plain(p) for p in sorted(partitions.values(), key=lambda p: p["name"])],
        "total": plain(total),
        "unavailable": unavailable,
    }


def _usage() -> dict:
    return {
        "nodes": 0,
        "states": Counter(),
        "unavailable": 0,
        "cpus": 0,
        "cpus_allocated": 0,
        "memory_total_mb": 0,
        "memory_allocated_mb": 0,
        "gres": Counter(),
        "gres_used": Counter(),
    }


def summarize_nodes(data: dict) -> dict:
    """What is allocated, from scontrol show nodes --json (one entry per node): per partition and for the
    cluster (a node counted once), nodes per state, CPUs, memory (MB) and GRES by type, total and in use;
    the nodes that cannot run jobs and why"""
    partitions: dict[str, dict] = {}
    total = _usage()
    unavailable = []
    for n in sorted(data.get("nodes") or [], key=lambda n: str(n.get("name"))):
        states = _states(n.get("state"))
        down = bool(UNAVAILABLE & set(states))
        node_parts = n.get("partitions") or []
        for target in [total, *(partitions.setdefault(p, _usage()) for p in node_parts)]:
            target["nodes"] += 1
            target["states"][states[0]] += 1
            target["unavailable"] += int(down)
            target["cpus"] += int(n.get("cpus") or 0)
            target["cpus_allocated"] += int(n.get("alloc_cpus") or 0)
            target["memory_total_mb"] += int(_number(n.get("real_memory")) or 0)
            target["memory_allocated_mb"] += int(_number(n.get("alloc_memory")) or 0)
            for kind, count in _gres(n.get("gres")):
                target["gres"][kind] += count
            for kind, count in _gres(n.get("gres_used")):
                target["gres_used"][kind] += count
        if down:
            reason = n.get("reason")
            reason = reason.get("description", "") if isinstance(reason, dict) else str(reason or "")
            unavailable.append(
                {"node": n.get("name"), "states": states, "reason": reason, "partitions": sorted(node_parts)}
            )

    def plain(d):
        return {**d, "states": dict(d["states"]), "gres": dict(d["gres"]), "gres_used": dict(d["gres_used"])}

    return {
        "version": _version(data),
        "partitions": {name: plain(p) for name, p in partitions.items()},
        "total": plain(total),
        "gpus": gpu_digest(data),
        "unavailable": unavailable,
    }


# a MIG slice: nvidia_h100_80gb_hbm3_3g.40gb is 3 of the 7 compute slices of an H100 (A100 alike)
_MIG = re.compile(r"^(?P<model>.+?)_(?P<g>\d+)g\.(?P<mem>\d+)gb$")
MIG_SLICES = 7


def _gpu_kinds(gres) -> dict[str, int]:
    """the GPUs of a GRES string by type: {"h100": 4}, or a MIG node's slices {"nvidia_h100_..._3g.40gb": 4, ...}"""
    out: Counter = Counter()
    for kind, count in _gres(gres):
        name, _, sub = kind.partition(":")
        if name == "gpu":
            out[sub or "gpu"] += count
    return dict(out)


def gpu_digest(data: dict) -> list[dict]:
    """scontrol show nodes --json by kind of node (the GPUs it has), each node counted once (a node's
    partitions overlap). A row: its type ("h100", "h100_80gb_hbm3 MIG", None: no GPU), whether its
    GPUs are split with MIG, its nodes (those that cannot run jobs, those with nothing allocated), physical
    GPUs (for MIG, from the compute slices: 7 per GPU), CPUs and memory (MB) total and allocated, what one
    node has, and `kinds`: per GRES type (a MIG slice size: "3g.40gb"), total, allocated, free on the nodes
    that can run jobs and unallocated on those that cannot. Sorted by GPUs, most first."""
    rows: dict[tuple, dict] = {}
    for n in data.get("nodes") or []:
        down = bool(UNAVAILABLE & set(_states(n.get("state"))))
        have = _gpu_kinds(n.get("gres"))
        used = _gpu_kinds(n.get("gres_used"))
        mig = {k: _MIG.match(k) for k in have}
        is_mig = bool(have) and all(mig.values())
        if is_mig:
            models = sorted({m["model"] for m in mig.values()})
            label = "+".join(m.removeprefix("nvidia_") for m in models) + " MIG"
            gpus = -(-sum(int(m["g"]) * have[k] for k, m in mig.items()) // MIG_SLICES)
        else:
            label = "+".join(sorted(have)) or None
            gpus = sum(have.values())
        cpus = int(n.get("cpus") or 0)
        memory = int(_number(n.get("real_memory")) or 0)
        allocated_cpus = int(n.get("alloc_cpus") or 0)
        r = rows.setdefault(
            (label, tuple(sorted(have.items()))),
            {
                "type": label,
                "mig": is_mig,
                "nodes": 0,
                "nodes_unavailable": 0,
                "nodes_free": 0,
                "gpus": 0,
                "cpus": 0,
                "cpus_allocated": 0,
                "memory_total_mb": 0,
                "memory_allocated_mb": 0,
                "node_gpus": gpus,
                "node_cpus": cpus,
                "node_memory_mb": memory,
                "kinds": {},
            },
        )
        r["nodes"] += 1
        r["gpus"] += gpus
        r["cpus"] += cpus
        r["cpus_allocated"] += allocated_cpus
        r["memory_total_mb"] += memory
        r["memory_allocated_mb"] += int(_number(n.get("alloc_memory")) or 0)
        r["nodes_unavailable"] += int(down)
        r["nodes_free"] += int(not down and not allocated_cpus and not any(used.values()))
        for kind, count in have.items():
            k = r["kinds"].setdefault(
                kind,
                {
                    "type": mig[kind]["g"] + "g." + mig[kind]["mem"] + "gb" if is_mig else kind,
                    "per_node": count,
                    "total": 0,
                    "allocated": 0,
                    "free": 0,
                    "unavailable": 0,
                },
            )
            busy = min(count, used.get(kind, 0))
            k["total"] += count
            k["allocated"] += busy
            k["unavailable" if down else "free"] += count - busy
    out = []
    for r in rows.values():
        # the biggest slices first
        r["kinds"] = sorted(
            r["kinds"].values(), key=lambda k: (-int(k["type"].split("g.")[0]) if r["mig"] else 0, k["type"])
        )
        out.append(r)
    return sorted(out, key=lambda r: (r["type"] is None, -r["gpus"], r["type"] or ""))


# what scontrol show nodes says of a partition, over what sinfo says (sinfo gives its limits)
_USAGE_KEYS = ("nodes", "states", "unavailable", "cpus", "cpus_allocated", "memory_total_mb",
               "memory_allocated_mb", "gres", "gres_used")  # fmt: skip


def cluster_info(bujang, name, *, refresh_if_old: bool = False) -> dict:
    """A cluster for a page: its partitions and their limits from the last sinfo --json (as_of), what is
    allocated from the last scontrol show nodes --json (usage_as_of), merged; never asked: None.

    refresh_if_old: ask the cluster in a thread for what is older than its command's gap (sinfo a day,
    the nodes 5 minutes) or was never asked; `refreshing` then true, the next read has it."""
    found = {c: c.stored(bujang, name) for c in (SINFO, NODES)}
    refreshing = False
    if refresh_if_old:
        now = time.time()
        for command, kept in found.items():
            if kept is None or now - kept[0] >= command.gap:
                refresh(command, bujang, [name], wait=False)
                refreshing = True

    out = {
        "cluster": name,
        "as_of": None,
        "usage_as_of": None,
        "refreshing": refreshing,
        "version": None,
        "partitions": [],
        "total": None,
        "gpus": None,
        "unavailable": [],
    }
    if found[SINFO] is not None:
        out.update(summarize_sinfo(found[SINFO][1]), as_of=found[SINFO][0])
        for p in out["partitions"]:
            p["gres_used"] = None
            p["memory_total_mb"] = p["memory_allocated_mb"] = None
        out["total"].update(gres_used=None, memory_total_mb=None, memory_allocated_mb=None)
    if found[NODES] is not None:
        usage = summarize_nodes(found[NODES][1])
        known = {p["name"]: p for p in out["partitions"]}
        for pname, u in sorted(usage["partitions"].items()):
            p = known.get(pname)
            if p is None:
                # not in the last sinfo (or no sinfo yet): no limits
                p = {"name": pname, "state": None, "memory_mb": None, "default_time": None, "time_limit": None}
                out["partitions"].append(p)
            p.update({k: u[k] for k in _USAGE_KEYS})
            p["cpus_idle"] = max(0, p["cpus"] - p["cpus_allocated"])
        out["partitions"].sort(key=lambda p: p["name"])
        out.update(
            total=usage["total"], gpus=usage["gpus"], unavailable=usage["unavailable"], usage_as_of=found[NODES][0]
        )
        out["version"] = out["version"] or usage["version"]
    return out


def refresh_states(bujang, ids, *, force=False, wait=True):
    """The state of jobs from their cluster: sacct for the Slurm jobs, meta/state for the ssh steps.
    {command name: Result}, or None with wait=False."""
    ids = list(ids)
    steps = [jr for jr in ids if is_ssh_step(bujang, jr)]
    slurm = [jr for jr in ids if jr not in set(steps)]
    results = {}
    for command, keys in ((SACCT, slurm), (SSH_STATE, steps)):
        if keys:
            results[command.name] = refresh(command, bujang, keys, force=force, wait=wait)
    return results if wait else None
