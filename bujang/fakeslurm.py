"""A fake Slurm that runs jobs on this machine: sbatch, squeue, sacct, scontrol, scancel, sinfo.

For tests, and for a `local` cluster (``ssh: local`` in the cluster config): bujang drives it like a
real cluster, the jobs run here. No daemon: each ``sbatch`` starts a detached waiter process that
holds the job until its dependencies and hold allow it, runs the script with ``bash`` and records how
it ended. The jobs are records of the SQLite table ``slurm_jobs`` (``$BUJANG_FAKE_SLURM_DB``,
default ``~/.local/share/bujang/fakeslurm.db``; a local cluster of bujang uses its state.db).

Supported: the options bujang and most scripts use (#SBATCH lines too), ``--dependency`` (afterok,
afterany, afternotok, after; ``,`` = and), ``--hold`` / ``scontrol release``, ``--time`` (TIMEOUT),
``--wrap``, ``--parsable``, ``--wait``, output patterns (%j %x %u %N %%), the ``--json`` output of
squeue / sacct / scontrol and their ``-o`` / ``-P`` / ``-h`` forms. Resources are recorded, not
enforced: every job starts as soon as it may. Not supported: job arrays, srun / salloc.

Standard library only, run as a file (``python -I fakeslurm.py sbatch ...``) so a call costs a
python start, not an import of bujang; ``bujang slurm <command>`` runs the same code.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import shlex
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

COMMANDS = ("sbatch", "squeue", "sacct", "scontrol", "scancel", "sinfo")
PARTITION = "local"
CLUSTER = "local"

PENDING, RUNNING = "PENDING", "RUNNING"
FINAL = {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "NODE_FAIL", "OUT_OF_MEMORY"}
POLL = float(os.environ.get("BUJANG_FAKE_SLURM_POLL", "0.5"))


class SlurmError(Exception):
    """An error a slurm command reports on stderr (exit code 1)"""


#
# State: the table slurm_jobs (job_id, the JSON of the job) of $BUJANG_FAKE_SLURM_DB
#
def db_path() -> str:
    path = os.environ.get("BUJANG_FAKE_SLURM_DB")
    if not path:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        path = os.path.join(base, "bujang", "fakeslurm.db")
    path = os.path.abspath(os.path.expanduser(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


_connections: dict[str, sqlite3.Connection] = {}


def _db() -> sqlite3.Connection:
    path = db_path()
    db = _connections.get(path)
    if db is None:
        db = sqlite3.connect(path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        db.execute(
            "CREATE TABLE IF NOT EXISTS slurm_jobs (job_id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL)"
        )
        _connections[path] = db
    return db


@contextmanager
def _locked():
    """A write transaction: one writer at a time across the processes (sbatch, the waiters, scancel)"""
    db = _db()
    if db.in_transaction:
        yield db
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def load(job_id) -> dict | None:
    try:
        row = _db().execute("SELECT data FROM slurm_jobs WHERE job_id = ?", (int(job_id),)).fetchone()
    except (ValueError, TypeError):
        return None
    return json.loads(row[0]) if row else None


def save(job: dict):
    with _locked() as db:
        db.execute(
            "INSERT OR REPLACE INTO slurm_jobs (job_id, data) VALUES (?, ?)", (int(job["job_id"]), json.dumps(job))
        )


def _new_id() -> int:
    with _locked() as db:
        return db.execute("INSERT INTO slurm_jobs (data) VALUES ('{}')").lastrowid


def update(job_id, **changes) -> dict | None:
    with _locked():
        job = load(job_id)
        if job is None:
            return None
        job.update(changes)
        save(job)
        return job


def _alive(pid) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie (exited, not reaped yet) is not running
    try:
        with open(f"/proc/{int(pid)}/stat") as fp:
            return fp.read().rpartition(")")[2].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def all_jobs() -> list[dict]:
    """Every job, oldest first; a job whose waiter died (reboot, kill -9) ends as NODE_FAIL"""
    rows = _db().execute("SELECT data FROM slurm_jobs ORDER BY job_id").fetchall()
    jobs = [job for job in (json.loads(r[0]) for r in rows) if job.get("state")]
    for job in jobs:
        if job["state"] in (PENDING, RUNNING) and job.get("waiter_pid") and not _alive(job["waiter_pid"]):
            # gone without recording the end
            fresh = update(
                job["job_id"], state="NODE_FAIL", reason="NodeDown", end_time=job.get("end_time") or time.time()
            )
            if fresh:
                job.update(fresh)
    return sorted(jobs, key=lambda j: j["job_id"])


def find(ids) -> list[dict]:
    wanted = {str(i) for i in ids}
    return [j for j in all_jobs() if str(j["job_id"]) in wanted]


#
# Argument parsing
#
_SBATCH_VALUES = {
    "J": "job-name",
    "o": "output",
    "e": "error",
    "d": "dependency",
    "t": "time",
    "p": "partition",
    "N": "nodes",
    "n": "ntasks",
    "c": "cpus-per-task",
    "A": "account",
    "D": "chdir",
    "a": "array",
    "q": "qos",
    "C": "constraint",
    "w": "nodelist",
    "x": "exclude",
    "G": "gpus",
}
_SBATCH_LONG_VALUES = {
    "job-name",
    "output",
    "error",
    "dependency",
    "time",
    "partition",
    "nodes",
    "ntasks",
    "cpus-per-task",
    "mem",
    "mem-per-cpu",
    "mem-per-gpu",
    "gres",
    "gpus",
    "gpus-per-task",
    "gpus-per-node",
    "account",
    "chdir",
    "array",
    "export",
    "mail-type",
    "mail-user",
    "qos",
    "constraint",
    "nodelist",
    "exclude",
    "signal",
    "open-mode",
    "tmp",
    "ntasks-per-node",
    "reservation",
    "begin",
    "deadline",
    "wckey",
    "comment",
    "wrap",
    "time-min",
    "cpus-per-gpu",
    "licenses",
    "distribution",
    "input",
}
_SBATCH_FLAGS = {"H": "hold", "W": "wait"}


def parse_sbatch(argv: list[str]) -> tuple[dict, list[str]]:
    """({option: value or True}, [script, args...]) of an sbatch command line"""
    opts: dict = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            return opts, argv[i + 1 :]
        if arg.startswith("--"):
            name, eq, value = arg[2:].partition("=")
            if eq:
                opts[name] = value
            elif name in _SBATCH_LONG_VALUES and i + 1 < len(argv):
                i += 1
                opts[name] = argv[i]
            else:
                opts[name] = True
        elif arg.startswith("-") and len(arg) > 1:
            letter, rest = arg[1], arg[2:]
            if letter in _SBATCH_VALUES:
                if rest:
                    opts[_SBATCH_VALUES[letter]] = rest.lstrip("=")
                elif i + 1 < len(argv):
                    i += 1
                    opts[_SBATCH_VALUES[letter]] = argv[i]
            elif letter in _SBATCH_FLAGS:
                opts[_SBATCH_FLAGS[letter]] = True
            else:
                opts[letter] = rest or True
        else:
            return opts, argv[i:]
        i += 1
    return opts, []


def script_directives(text: str) -> list[str]:
    """The #SBATCH options of a script (before its first command)"""
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#!"):
            continue
        if stripped.startswith("#SBATCH"):
            out.extend(shlex.split(stripped[len("#SBATCH") :], comments=False))
        elif stripped.startswith("#"):
            continue
        else:
            break
    return out


def parse_time(value) -> int | None:
    """Slurm time -> seconds: M, M:S, H:M:S, D-H, D-H:M, D-H:M:S; None for unlimited / unset.

    Slurm rounds a limit up to the minute, the fake one keeps the seconds (short limits in tests); the
    outputs report minutes like slurm.
    """
    if value in (None, True, "", "UNLIMITED", "infinite", "INFINITE"):
        return None
    value = str(value)
    days = 0
    if "-" in value:
        d, value = value.split("-", 1)
        days = int(d)
        parts = [int(p) for p in value.split(":")]
        hours, minutes, seconds = (parts + [0, 0])[:3]
    else:
        parts = [int(p) for p in value.split(":")]
        if len(parts) == 1:
            hours, minutes, seconds = 0, parts[0], 0
        elif len(parts) == 2:
            hours, minutes, seconds = 0, parts[0], parts[1]
        else:
            hours, minutes, seconds = parts[:3]
    return max(((days * 24 + hours) * 60 + minutes) * 60 + seconds, 1)


def _minutes(seconds):
    return None if seconds is None else -(-int(seconds) // 60)


def parse_dependency(value) -> list[tuple[str, int]]:
    """ "afterok:1:2,afterany:3" -> [("afterok", 1), ("afterok", 2), ("afterany", 3)]"""
    deps = []
    if not value or value is True:
        return deps
    if "?" in value:
        raise SlurmError("Job dependency problem: '?' (any of) is not supported by the fake slurm")
    for part in str(value).split(","):
        kind, _, ids = part.partition(":")
        if kind == "singleton":
            continue
        if kind not in ("after", "afterok", "afterany", "afternotok") or not ids:
            raise SlurmError(f"Job dependency problem: {part}")
        for job_id in ids.split(":"):
            job_id = job_id.split("+")[0].split("_")[0]
            if not job_id.isdigit():
                raise SlurmError(f"Job dependency problem: {part}")
            deps.append((kind, int(job_id)))
    return deps


def _expand(pattern: str, job: dict) -> str:
    values = {
        "j": str(job["job_id"]),
        "x": job["name"],
        "u": job["user"],
        "N": job["batch_host"] or "localhost",
        "A": str(job["job_id"]),
        "a": "0",
        "%": "%",
    }
    return re.sub(r"%(?:\d*)([jxuNAa%])", lambda m: values[m.group(1)], pattern)


#
# sbatch
#
def sbatch(argv: list[str], stdin: str | None = None) -> str:
    opts, rest = parse_sbatch(argv)
    if "array" in opts:
        raise SlurmError("--array: job arrays are not supported by the fake slurm")

    cwd = os.path.abspath(os.path.expanduser(opts.get("chdir") or os.getcwd()))
    if opts.get("wrap") not in (None, True):
        text = f"#!/bin/bash\n{opts['wrap']}\n"
        script_path, script_args = None, []
    elif rest:
        script_path = os.path.abspath(rest[0])
        script_args = rest[1:]
        try:
            with open(script_path) as fp:
                text = fp.read()
        except OSError as exc:
            raise SlurmError(f"Unable to open file {rest[0]}: {exc.strerror}") from None
    elif stdin:
        text, script_path, script_args = stdin, None, []
    else:
        raise SlurmError("Batch job submission failed: no script")

    # #SBATCH lines, the command line wins
    from_script, _ = parse_sbatch(script_directives(text))
    opts = {**from_script, **opts}
    deps = parse_dependency(opts.get("dependency"))
    limit = parse_time(opts.get("time"))

    with _locked():
        for _, dep in deps:
            if load(dep) is None:
                raise SlurmError("Batch job submission failed: Job dependency problem")
        job_id = _new_id()
        name = (
            opts.get("job-name")
            if opts.get("job-name") not in (None, True)
            else os.path.basename(script_path or "wrap")
        )
        job = {
            "job_id": job_id,
            "name": name,
            "user": getpass.getuser(),
            "partition": opts.get("partition") if isinstance(opts.get("partition"), str) else PARTITION,
            "account": opts.get("account") if isinstance(opts.get("account"), str) else "local",
            "comment": str(opts.get("comment", "")).strip('"') if opts.get("comment") not in (None, True) else "",
            "cwd": cwd,
            # the script as it was submitted (slurm keeps a copy too: later edits do not change the job)
            "script_text": text,
            "script_path": script_path,
            "args": script_args,
            "output": opts.get("output") if isinstance(opts.get("output"), str) else "slurm-%j.out",
            "error": opts.get("error") if isinstance(opts.get("error"), str) else None,
            "open_mode": opts.get("open-mode") if isinstance(opts.get("open-mode"), str) else "truncate",
            "dependency": [list(d) for d in deps],
            "dependency_text": opts.get("dependency") if isinstance(opts.get("dependency"), str) else "",
            "held": bool(opts.get("hold")),
            "time_limit": limit,
            "options": {k: v for k, v in opts.items() if k not in ("wrap",)},
            "state": PENDING,
            "reason": "JobHeldUser" if opts.get("hold") else ("Dependency" if deps else "None"),
            "submit_time": time.time(),
            "start_time": None,
            "end_time": None,
            "exit_code": None,
            "signal": None,
            "batch_host": None,
            "waiter_pid": None,
            "pid": None,
            "submit_host": socket.gethostname(),
        }
        save(job)

    env = dict(os.environ)
    env["BUJANG_FAKE_SLURM_DB"] = db_path()
    waiter = subprocess.Popen(
        [sys.executable, "-I", os.path.abspath(__file__), "_run", str(job_id)],
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    update(job_id, waiter_pid=waiter.pid)

    if opts.get("wait"):
        while True:
            job = load(job_id)
            if job["state"] in FINAL:
                if job["state"] != "COMPLETED":
                    raise SlurmError(f"Job {job_id} ended with {job['state']}, exit code {job.get('exit_code')}")
                break
            time.sleep(POLL)
    return f"{job_id}\n" if opts.get("parsable") else f"Submitted batch job {job_id}\n"


def _dependencies_state(job) -> tuple[bool, bool]:
    """(ready, never): the dependencies allow the job to start / can no longer be satisfied"""
    for kind, dep_id in job.get("dependency") or []:
        dep = load(dep_id)
        state = dep["state"] if dep else "COMPLETED"
        if kind == "after":
            if state == PENDING:
                return False, False
        elif state not in FINAL:
            return False, False
        elif kind == "afterok" and state != "COMPLETED":
            return False, True
        elif kind == "afternotok" and state == "COMPLETED":
            return False, True
    return True, False


def run(job_id: int):
    """The waiter of a job (detached by sbatch): wait, run, record the end"""
    while True:
        job = load(job_id)
        if job is None or job["state"] in FINAL:
            return
        if job["held"]:
            time.sleep(POLL)
            continue
        ready, never = _dependencies_state(job)
        if never:
            update(job_id, state="CANCELLED", reason="DependencyNeverSatisfied", end_time=time.time())
            return
        if ready:
            break
        if job["reason"] != "Dependency":
            update(job_id, reason="Dependency")
        time.sleep(POLL)

    host = socket.gethostname()
    with _locked():
        job = load(job_id)
        go = job["state"] == PENDING and not job["held"]
        if go:
            job.update(state=RUNNING, reason="None", start_time=time.time(), batch_host=host)
            save(job)
    if not go:
        # cancelled, or held while we were looking: wait again
        return run(job_id) if job["state"] == PENDING else None

    out = os.path.join(job["cwd"], _expand(job["output"], job))
    err = os.path.join(job["cwd"], _expand(job["error"], job)) if job.get("error") else out
    mode = "a" if job.get("open_mode") == "append" else "w"
    env = dict(os.environ)
    env.update(
        SLURM_JOB_ID=str(job_id),
        SLURM_JOBID=str(job_id),
        SLURM_JOB_NAME=job["name"],
        SLURM_JOB_USER=job["user"],
        SLURM_JOB_PARTITION=job["partition"],
        SLURM_JOB_ACCOUNT=job["account"],
        SLURM_SUBMIT_DIR=job["cwd"],
        SLURM_SUBMIT_HOST=job["submit_host"],
        SLURM_CLUSTER_NAME=CLUSTER,
        SLURM_JOB_NODELIST=host,
        SLURM_NODELIST=host,
        SLURMD_NODENAME=host,
        SLURM_JOB_NUM_NODES="1",
        SLURM_NNODES="1",
        SLURM_NTASKS=str(job["options"].get("ntasks", 1)),
        SLURM_CPUS_ON_NODE=str(os.cpu_count() or 1),
    )
    if job["time_limit"] is not None:
        env["SLURM_JOB_END_TIME"] = str(int(time.time() + job["time_limit"]))

    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    os.makedirs(os.path.dirname(err) or ".", exist_ok=True)
    with tempfile.NamedTemporaryFile("w", prefix=f"fakeslurm-{job_id}-", suffix=".sh", delete=False) as fp:
        fp.write(job["script_text"])
        script = fp.name
    with open(out, mode) as fout:
        ferr = fout if err == out else open(err, mode)
        try:
            proc = subprocess.Popen(
                ["bash", script, *job["args"]],
                cwd=job["cwd"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=fout,
                stderr=ferr,
                start_new_session=True,
            )
            update(job_id, pid=proc.pid)
            deadline = None if job["time_limit"] is None else time.time() + job["time_limit"]
            timed_out = False
            while True:
                try:
                    rc = proc.wait(timeout=POLL)
                    break
                except subprocess.TimeoutExpired:
                    if deadline is not None and time.time() > deadline:
                        timed_out = True
                        _kill(proc.pid)
        finally:
            if ferr is not fout:
                ferr.close()
            os.unlink(script)

    with _locked():
        job = load(job_id)
        signum = -rc if rc < 0 else None
        if job["state"] == "CANCELLED":
            pass
        elif timed_out:
            job.update(state="TIMEOUT", reason="TimeLimit")
        else:
            job.update(state="COMPLETED" if rc == 0 else "FAILED", reason="None" if rc == 0 else "NonZeroExitCode")
        job.update(end_time=time.time(), exit_code=rc if rc >= 0 else 128 + (signum or 0), signal=signum)
        save(job)


def _kill(pid, grace=5.0):
    """SIGTERM the job's process group, SIGKILL after `grace` seconds"""
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    end = time.time() + grace
    while time.time() < end:
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


#
# scancel / scontrol
#
def _ids(values) -> list[str]:
    out = []
    for value in values:
        out.extend(v for v in re.split(r"[,\s]+", str(value)) if v)
    return out


def scancel(argv: list[str]) -> str:
    ids = [a for a in argv if not a.startswith("-")]
    if not ids:
        raise SlurmError("No job identification provided")
    for job_id in _ids(ids):
        if not job_id.isdigit():
            raise SlurmError(f"Invalid job id specified: {job_id}")
        with _locked():
            job = load(job_id)
            if job is None:
                raise SlurmError(f"Kill job error on job id {job_id}: Invalid job id specified")
            if job["state"] in FINAL:
                continue
            was_running = job["state"] == RUNNING
            job.update(state="CANCELLED", reason="None", end_time=time.time())
            save(job)
        if was_running and job.get("pid"):
            _kill(job["pid"])
    return ""


def scontrol(argv: list[str]) -> str:
    args = [a for a in argv if a not in ("--json", "-o", "--oneliner", "-d", "--details")]
    as_json = "--json" in argv
    if not args:
        raise SlurmError("scontrol: no command")
    command = args[0].lower()
    if command in ("release", "hold", "uhold"):
        ids = _ids(args[1:])
        if not ids:
            raise SlurmError(f"scontrol {command}: no job id")
        for job_id in ids:
            with _locked():
                job = load(job_id) if job_id.isdigit() else None
                if job is None:
                    raise SlurmError(f"Invalid job id specified for job {job_id}")
                if job["state"] != PENDING:
                    raise SlurmError(f"Job {job_id} is not pending: {job['state']}")
                held = command != "release"
                job.update(held=held, reason="JobHeldUser" if held else ("Dependency" if job["dependency"] else "None"))
                save(job)
        return ""
    if command == "show" and len(args) >= 2 and args[1].lower() in ("job", "jobs"):
        ids = _ids(args[2:])
        jobs = find(ids) if ids else [j for j in all_jobs() if j["state"] in (PENDING, RUNNING)]
        if ids and not jobs:
            raise SlurmError("slurm_load_jobs error: Invalid job id specified")
        if as_json:
            return json.dumps({"jobs": [job_json(j) for j in jobs], "meta": _meta()}, indent=1) + "\n"
        return "\n".join(_scontrol_text(j) for j in jobs) + "\n"
    if command == "ping":
        return f"Slurmctld(primary) at {socket.gethostname()} is UP\n"
    raise SlurmError(f"scontrol: {command} is not supported by the fake slurm")


#
# Output: JSON (squeue / scontrol job entries, sacct entries), text formats
#
def _number(value, infinite=False):
    if value is None:
        return {"set": False, "infinite": infinite, "number": 0}
    return {"set": True, "infinite": False, "number": int(value)}


def _meta():
    return {"plugin": {"type": "openapi/fakeslurm", "name": "bujang fake slurm"}, "Slurm": {"cluster": CLUSTER}}


def _elapsed(job) -> int:
    if not job.get("start_time"):
        return 0
    return int((job.get("end_time") or time.time()) - job["start_time"])


def _exit(job):
    rc = job.get("exit_code")
    status = ["PENDING"] if rc is None else (["SUCCESS"] if rc == 0 else ["ERROR"])
    if job.get("signal"):
        status = ["SIGNALED"]
    return {
        "status": status,
        "return_code": _number(rc),
        "signal": {
            "id": _number(job.get("signal")),
            "name": signal.Signals(job["signal"]).name if job.get("signal") else "",
        },
    }


def job_json(job) -> dict:
    """A job entry of `squeue --json` / `scontrol show job --json`"""
    return {
        "job_id": job["job_id"],
        "name": job["name"],
        "user_name": job["user"],
        "account": job["account"],
        "partition": job["partition"],
        "cluster": CLUSTER,
        "comment": job["comment"],
        "job_state": [job["state"]],
        "state_reason": job["reason"],
        "state_description": "",
        "batch_host": job.get("batch_host") or "",
        "nodes": job.get("batch_host") or "",
        "node_count": _number(1),
        "current_working_directory": job["cwd"],
        "standard_output": os.path.join(job["cwd"], _expand(job["output"], job)),
        "standard_error": os.path.join(job["cwd"], _expand(job.get("error") or job["output"], job)),
        "command": job.get("script_path") or "",
        "dependency": job.get("dependency_text") or "",
        "submit_time": _number(job["submit_time"]),
        "start_time": _number(job.get("start_time")),
        "end_time": _number(job.get("end_time")),
        "time_limit": _number(_minutes(job.get("time_limit")), infinite=job.get("time_limit") is None),
        "hold": job["held"],
        "exit_code": _exit(job),
        "tasks": _number(int(job["options"].get("ntasks", 1)) if str(job["options"].get("ntasks", 1)).isdigit() else 1),
        "cpus_per_task": _number(
            int(job["options"]["cpus-per-task"]) if str(job["options"].get("cpus-per-task", "")).isdigit() else None
        ),
        "memory_per_node": _number(None),
    }


def acc_json(job) -> dict:
    """A job entry of `sacct --json`"""
    return {
        "job_id": job["job_id"],
        "name": job["name"],
        "user": job["user"],
        "account": job["account"],
        "partition": job["partition"],
        "cluster": CLUSTER,
        "comment": {"job": job["comment"], "administrator": "", "system": ""},
        "state": {"current": [job["state"]], "reason": job["reason"]},
        "exit_code": _exit(job),
        "derived_exit_code": _exit(job),
        "nodes": job.get("batch_host") or "None assigned",
        "working_directory": job["cwd"],
        "time": {
            "elapsed": _elapsed(job),
            "submission": int(job["submit_time"]),
            "eligible": int(job["submit_time"]),
            "start": int(job["start_time"] or 0),
            "end": int(job["end_time"] or 0),
            "limit": _number(_minutes(job.get("time_limit")), infinite=job.get("time_limit") is None),
        },
        "steps": [],
    }


def _hms(seconds: int) -> str:
    days, rest = divmod(int(seconds), 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    return f"{days}-{h:02d}:{m:02d}:{s:02d}" if days else f"{h:02d}:{m:02d}:{s:02d}"


def _iso(ts) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)) if ts else "Unknown"


def _limit(job) -> str:
    return "UNLIMITED" if job.get("time_limit") is None else _hms(_minutes(job["time_limit"]) * 60)


_COMPACT = {
    "PENDING": "PD",
    "RUNNING": "R",
    "COMPLETED": "CD",
    "FAILED": "F",
    "CANCELLED": "CA",
    "TIMEOUT": "TO",
    "NODE_FAIL": "NF",
    "OUT_OF_MEMORY": "OOM",
}


def _squeue_field(job, code) -> str:
    reason = job["reason"] if job["state"] == PENDING else (job.get("batch_host") or "")
    return {
        "i": str(job["job_id"]),
        "A": str(job["job_id"]),
        "j": job["name"],
        "T": job["state"],
        "t": _COMPACT.get(job["state"], job["state"]),
        "r": job["reason"],
        "u": job["user"],
        "P": job["partition"],
        "a": job["account"],
        "M": _hms(_elapsed(job)),
        "l": _limit(job),
        "D": "1",
        "R": f"({reason})" if job["state"] == PENDING else reason,
        "N": job.get("batch_host") or "",
        "k": job["comment"],
        "Z": job["cwd"],
        "V": _iso(job["submit_time"]),
        "S": _iso(job.get("start_time")),
        "e": _iso(job.get("end_time")),
        "C": "1",
        "E": job.get("dependency_text") or "",
        "%": "%",
    }.get(code, "")


def _format(job, fmt: str, field) -> str:
    return re.sub(r"%[.\-]?\d*([A-Za-z%])", lambda m: field(job, m.group(1)), fmt)


def _option_values(argv, short, long_):
    """Values of -x V / -xV / --long=V / --long V"""
    out, i = [], 0
    while i < len(argv):
        arg = argv[i]
        if arg in (f"-{short}", f"--{long_}") and i + 1 < len(argv):
            out.append(argv[i + 1])
            i += 2
            continue
        if arg.startswith(f"--{long_}="):
            out.append(arg.split("=", 1)[1])
        elif short and arg.startswith(f"-{short}") and len(arg) > 2 and not arg.startswith("--"):
            out.append(arg[2:])
        i += 1
    return out


def squeue(argv: list[str]) -> str:
    ids = _ids(_option_values(argv, "j", "jobs"))
    states = {s.upper() for s in _ids(_option_values(argv, "t", "states"))}
    jobs = [j for j in all_jobs() if j["state"] in (PENDING, RUNNING)]
    if ids:
        jobs = [j for j in jobs if str(j["job_id"]) in ids]
    if states and "ALL" not in states:
        jobs = [j for j in jobs if j["state"] in states or _COMPACT.get(j["state"]) in states]
    if "--json" in argv:
        return json.dumps({"jobs": [job_json(j) for j in jobs], "meta": _meta()}, indent=1) + "\n"
    formats = _option_values(argv, "o", "format")
    fmt = formats[-1] if formats else "%.18i %.9P %.8j %.8u %.2t %.10M %.6D %R"
    no_header = "-h" in argv or "--noheader" in argv
    lines = []
    if not no_header:
        header = {
            "i": "JOBID",
            "P": "PARTITION",
            "j": "NAME",
            "u": "USER",
            "t": "ST",
            "T": "STATE",
            "M": "TIME",
            "D": "NODES",
            "R": "NODELIST(REASON)",
            "r": "REASON",
            "l": "TIME_LIMIT",
        }
        lines.append(_format({}, fmt, lambda _, c: header.get(c, c.upper())))
    lines.extend(_format(j, fmt, _squeue_field) for j in jobs)
    return "\n".join(lines) + ("\n" if lines else "")


_SACCT_DEFAULT = ["JobID", "JobName", "Partition", "Account", "AllocCPUS", "State", "ExitCode"]


def _sacct_field(job, name) -> str:
    rc = job.get("exit_code")
    return {
        "jobid": str(job["job_id"]),
        "jobidraw": str(job["job_id"]),
        "jobname": job["name"],
        "partition": job["partition"],
        "account": job["account"],
        "alloccpus": "1",
        "state": job["state"] + (" by 0" if job["state"] == "CANCELLED" else ""),
        "reason": job["reason"],
        "exitcode": f"{rc if rc is not None else 0}:{job.get('signal') or 0}",
        "elapsed": _hms(_elapsed(job)),
        "elapsedraw": str(_elapsed(job)),
        "start": _iso(job.get("start_time")),
        "end": _iso(job.get("end_time")),
        "submit": _iso(job["submit_time"]),
        "user": job["user"],
        "nodelist": job.get("batch_host") or "None assigned",
        "nnodes": "1",
        "comment": job["comment"],
        "workdir": job["cwd"],
        "timelimit": _limit(job),
        "cluster": CLUSTER,
    }.get(name.lower(), "")


def sacct(argv: list[str]) -> str:
    ids = _ids(_option_values(argv, "j", "jobs"))
    jobs = all_jobs()
    if ids:
        jobs = [j for j in jobs if str(j["job_id"]) in {i.split(".")[0].split("_")[0] for i in ids}]
    if "--json" in argv:
        return json.dumps({"jobs": [acc_json(j) for j in jobs], "meta": _meta()}, indent=1) + "\n"
    fields = []
    for value in _option_values(argv, "o", "format"):
        fields.extend(f.split("%")[0] for f in value.split(",") if f)
    fields = fields or _SACCT_DEFAULT
    parsable = any(a in argv for a in ("-P", "--parsable2", "-p", "--parsable"))
    no_header = any(a in argv for a in ("-n", "--noheader"))
    trailing = "|" if any(a in argv for a in ("-p", "--parsable")) else ""
    rows = [[_sacct_field(j, f) for f in fields] for j in jobs]
    lines = []
    if parsable:
        if not no_header:
            lines.append("|".join(fields) + trailing)
        lines.extend("|".join(r) + trailing for r in rows)
    else:
        widths = [max([len(f)] + [len(r[k]) for r in rows]) for k, f in enumerate(fields)]
        if not no_header:
            lines.append(" ".join(f.ljust(w) for f, w in zip(fields, widths)))
            lines.append(" ".join("-" * w for w in widths))
        lines.extend(" ".join(v.ljust(w) for v, w in zip(r, widths)) for r in rows)
    return "\n".join(lines) + ("\n" if lines else "")


def sinfo(argv: list[str]) -> str:
    busy = sum(1 for j in all_jobs() if j["state"] == RUNNING)
    line = f"{PARTITION}*    up   infinite      1   {'mix' if busy else 'idle'} {socket.gethostname()}"
    if "-h" in argv or "--noheader" in argv:
        return line + "\n"
    return "PARTITION AVAIL  TIMELIMIT  NODES  STATE NODELIST\n" + line + "\n"


def _scontrol_text(job) -> str:
    return " ".join(
        f"{k}={v}"
        for k, v in [
            ("JobId", job["job_id"]),
            ("JobName", job["name"]),
            ("UserId", job["user"]),
            ("JobState", job["state"]),
            ("Reason", job["reason"]),
            ("Dependency", job.get("dependency_text") or "(null)"),
            ("Comment", job["comment"] or "(null)"),
            ("Partition", job["partition"]),
            ("BatchHost", job.get("batch_host") or "(null)"),
            ("WorkDir", job["cwd"]),
            ("StdOut", os.path.join(job["cwd"], _expand(job["output"], job))),
            ("TimeLimit", _limit(job)),
            ("SubmitTime", _iso(job["submit_time"])),
            ("StartTime", _iso(job.get("start_time"))),
            ("EndTime", _iso(job.get("end_time"))),
            ("ExitCode", f"{job.get('exit_code') or 0}:{job.get('signal') or 0}"),
        ]
    )


#
# Entry point
#
HANDLERS = {"squeue": squeue, "sacct": sacct, "scontrol": scontrol, "scancel": scancel, "sinfo": sinfo}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(f"usage: fakeslurm {{{','.join(COMMANDS)}}} [args...]", file=sys.stderr)
        return 2
    command, args = argv[0], argv[1:]
    try:
        if command == "_run":
            run(int(args[0]))
            return 0
        if command == "sbatch":
            # `sbatch < script.sh`: the script on stdin when the command line has none
            opts, rest = parse_sbatch(args)
            piped = not rest and "wrap" not in opts and sys.stdin is not None and not sys.stdin.isatty()
            out = sbatch(args, sys.stdin.read() if piped else None)
        elif command in HANDLERS:
            out = HANDLERS[command](args)
        else:
            print(f"fakeslurm: unknown command {command}", file=sys.stderr)
            return 2
    except SlurmError as exc:
        print(f"{command}: error: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(out)
    return 0


SHIM = """#!/bin/sh
# bujang fake slurm ({command}): jobs run on this machine, recorded in $BUJANG_FAKE_SLURM_DB
export BUJANG_FAKE_SLURM_DB="${{BUJANG_FAKE_SLURM_DB:-{state}}}"
exec {python} -I {module} {command} "$@"
"""


def default_shims_folder() -> str:
    """Where bujang writes the shims of its local clusters: the user cache, out of the job folder"""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "bujang", "fakeslurm", "bin")


def write_shims(folder: str | None = None, state: str | None = None, python: str | None = None) -> str:
    """sbatch, squeue, ... scripts in `folder` that run the fake slurm: put `folder` first in PATH.

    `state`: the database they use when $BUJANG_FAKE_SLURM_DB is not set (default: db_path())
    """
    folder = os.path.abspath(os.path.expanduser(folder or default_shims_folder()))
    os.makedirs(folder, exist_ok=True)
    state = os.path.abspath(os.path.expanduser(state)) if state else db_path()
    for command in COMMANDS:
        path = os.path.join(folder, command)
        text = SHIM.format(
            command=command,
            state=state,
            python=shlex.quote(python or sys.executable),
            module=shlex.quote(os.path.abspath(__file__)),
        )
        try:
            with open(path) as fp:
                if fp.read() == text:
                    continue
        except OSError:
            pass
        with open(path, "w") as fp:
            fp.write(text)
        os.chmod(path, 0o755)
    return folder


if __name__ == "__main__":
    sys.exit(main())
