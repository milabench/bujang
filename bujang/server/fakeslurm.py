"""The fake slurm server: a Slurm that runs the jobs on this machine.

For tests, and for the `local` clusters of bujang (``ssh: local`` in the cluster config): bujang
drives it like a real cluster, the jobs run here. ``FakeSlurm`` does all the work: it keeps the jobs
in a SQLite database of its own (``<local cache>/fakeslurm.db`` for bujang), runs the commands
(sbatch, squeue, sacct, scontrol, scancel, sinfo) and, in a scheduler thread, starts the jobs when
their dependencies and hold allow it, watches them, enforces their time limit and records how they
ended. The sbatch, squeue, ... of the local shell are shims (bujang.fakeslurm_shim) that send the
command line to the fake slurm API (bujang.server.fakeslurm_api), which calls ``FakeSlurm.execute``.

A job is ``sh -c 'bash <script> <args>; echo $? > <rc file>'`` in a session of its own (on Windows: the
interpreter of its ``#!`` line, see bujang.server.fakeslurm_exec.windows): when
the server restarts, the new one finds the running jobs by their pid and their exit code in the rc
file; the pending ones are in the database.

Supported: the options bujang and most scripts use (#SBATCH lines too), ``--dependency`` (afterok,
afterany, afternotok, after; ``,`` = and), ``--hold`` / ``scontrol release``, ``--time`` (TIMEOUT),
``--priority`` / ``--nice`` and ``scontrol update JobId=.. Priority=.. Nice=..`` / ``scontrol top``,
``--wrap``, ``--parsable``, ``--wait``, output patterns (%j %x %u %N %%), the ``--json`` output of
squeue / sacct / scontrol and their ``-o`` / ``-P`` / ``-h`` forms. The job gets the environment and
folder of the caller of sbatch (--export=ALL). Resources are recorded, not enforced: the machine
runs `max_running` jobs at a time (1 by default, $BUJANG_FAKE_SLURM_MAX_RUNNING, 0: no limit), the
others wait (reason Resources, Priority behind it) by priority (`priority` - `nice`, highest first), then
in the order of their ids. Not supported: job arrays, srun / salloc.

The idle command ($BUJANG_FAKE_SLURM_IDLE_COMMAND, e.g. a vLLM server) runs while the machine has no
job: started after `idle_delay` seconds without one, stopped (SIGTERM to its process group, SIGKILL
after `idle_grace` seconds) before the next job starts, which waits for it to be gone.
"""

from __future__ import annotations

import getpass
import glob
import json
import logging
import os
import re
import shlex
import signal
import socket
import subprocess
import threading
import time
from contextlib import contextmanager

from sqlalchemy import Column, Index, Integer, MetaData, Table, Text, select
from sqlalchemy.engine import Engine

from . import migration
from .fakeslurm_exec import Executor, LaunchError, default_executor, posix
from .state import read_options, sqlite_engine

log = logging.getLogger("bujang")

# fakeslurm.db: one row per job, the job itself as JSON (its own MetaData: never in a host's database)
FAKESLURM_METADATA = MetaData()
slurm_jobs_table = Table(
    "slurm_jobs",
    FAKESLURM_METADATA,
    Column("job_id", Integer, primary_key=True),
    Column("data", Text, nullable=False),
    Column("active", Integer, nullable=False, server_default="1"),
    Index("slurm_jobs_active", "active"),
    sqlite_autoincrement=True,
)

COMMANDS = ("sbatch", "squeue", "sacct", "scontrol", "scancel", "sinfo")
PARTITION = "local"
CLUSTER = "local"

PENDING, RUNNING = "PENDING", "RUNNING"
FINAL = {"COMPLETED", "FAILED", "CANCELLED", "TIMEOUT", "NODE_FAIL", "OUT_OF_MEMORY"}
POLL = float(os.environ.get("BUJANG_FAKE_SLURM_POLL", "0.5"))
# the priority of a job submitted without --priority (its nice is subtracted)
DEFAULT_PRIORITY = 1000
# a job RUNNING without a pid for longer (its server died while starting it) failed
_START_GRACE = 30.0


def _env_number(name: str, default, kind=float):
    value = os.environ.get(name, "").strip()
    try:
        return kind(value) if value else default
    except ValueError:
        log.warning("fakeslurm: $%s=%r is not a number, using %s", name, value, default)
        return default


class SlurmError(Exception):
    """An error a slurm command reports on stderr (exit code 1)"""


class NeedsStdin(SlurmError):
    """sbatch without a script on its command line, and no standard input given: the script is on
    the standard input of the caller (``sbatch < job.sh``), the shim sends it"""


def default_database() -> str:
    """$BUJANG_FAKE_SLURM_DB, else ~/.local/share/bujang/fakeslurm.db"""
    path = os.environ.get("BUJANG_FAKE_SLURM_DB")
    if not path:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
        path = os.path.join(base, "bujang", "fakeslurm.db")
    return os.path.abspath(os.path.expanduser(path))


def _signal_name(signum) -> str:
    try:
        return signal.Signals(signum).name
    except ValueError:
        # a number this OS has no name for (Windows knows only a few)
        return f"SIG{signum}"


def _ids(values) -> list[str]:
    out = []
    for value in values:
        out.extend(v for v in re.split(r"[,\s]+", str(value)) if v)
    return out


def _active(job) -> bool:
    """The scheduler looks at the job: waiting, running, or its process not reaped yet"""
    return job["state"] in (PENDING, RUNNING) or (bool(job.get("pid")) and job.get("exit_code") is None)


def _occupies(job) -> bool:
    """The job holds the machine: running, or its process not gone yet (cancelled, timed out)"""
    return job["state"] == RUNNING or (job["state"] != PENDING and _active(job))


def _priority(job) -> int:
    """The priority the scheduler orders the pending jobs by"""
    return max(0, int(job["priority"]) - int(job["nice"]))


def _int_option(name: str, value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise SlurmError(f"Invalid {name} value: {value}") from None


class IdleTask:
    """POSIX only (bujang.server.fakeslurm_exec.posix).

    A command the machine runs while it has no job (a vLLM server, ...): ``update(busy)`` each round
    of the scheduler starts it after `delay` seconds without a job, and stops it when a job wants the
    machine (SIGTERM to its process group, SIGKILL after `grace` seconds). Its pid is in
    <spool>/idle.pid (a next server finds it), its output in <spool>/idle.log."""

    def __init__(self, command: str, spool: str, delay: float = 60.0, grace: float = 60.0):
        self.command = command
        self.spool = spool
        self.delay = delay
        self.grace = grace
        self.pid_file = os.path.join(spool, "idle.pid")
        self.log_file = os.path.join(spool, "idle.log")
        self._proc: subprocess.Popen | None = None
        self._idle_since: float | None = None
        self._term_at: float | None = None

    def pid(self) -> int | None:
        try:
            with open(self.pid_file) as fp:
                return int(fp.read().strip())
        except (OSError, ValueError):
            return None

    def alive(self) -> bool:
        """Its process group is still there (the server that started it reaps the leader)"""
        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None
        pid = self.pid()
        return bool(pid) and posix.group_alive(pid)

    def update(self, busy: bool, now: float | None = None) -> bool:
        """`busy`: a job runs or wants to start. True while the idle command is still there (the
        jobs wait for it to be gone)"""
        now = time.time() if now is None else now
        alive = self.alive()
        if busy:
            self._idle_since = None
            if alive:
                self._terminate(now)
            return alive
        if alive:
            if self._term_at is not None:
                # stopped for a job that went away: let it end, start it again later
                self._terminate(now)
            return True
        self._forget()
        if self._idle_since is None:
            self._idle_since = now
        elif now - self._idle_since >= self.delay:
            self._start()
        return False

    def stop(self):
        """Stop it now (the scheduler stops)"""
        pid = self.pid() if self.alive() else None
        if pid:
            log.info("fakeslurm: stopping the idle command (pid %s)", pid)
            posix.kill(pid, self.grace)
        if self._proc is not None:
            try:
                self._proc.wait(1)
            except subprocess.TimeoutExpired:
                pass
        self._proc = None
        self._forget()
        self._idle_since = None

    def _terminate(self, now: float):
        pid = self.pid()
        try:
            if self._term_at is None:
                log.info("fakeslurm: a job wants the machine, stopping the idle command (pid %s)", pid)
                self._term_at = now
                os.killpg(pid, signal.SIGTERM)
            elif now - self._term_at > self.grace:
                os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, TypeError):
            pass

    def _forget(self):
        self._term_at = None
        try:
            os.unlink(self.pid_file)
        except OSError:
            pass

    def _start(self):
        os.makedirs(self.spool, exist_ok=True)
        try:
            with open(self.log_file, "a") as out:
                out.write(f"\n# {time.strftime('%Y-%m-%d %H:%M:%S')} fakeslurm: idle command: {self.command}\n")
                out.flush()
                self._proc = subprocess.Popen(
                    ["bash", "-c", self.command],
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            log.warning("fakeslurm: could not start the idle command: %s", exc)
            self._idle_since = time.time()
            return
        with open(self.pid_file, "w") as fp:
            fp.write(f"{self._proc.pid}\n")
        self._term_at = None
        log.info("fakeslurm: the machine is idle, started the idle command (pid %s)", self._proc.pid)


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
    "priority",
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
            "name": _signal_name(job["signal"]) if job.get("signal") else "",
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
        "priority": _number(_priority(job)),
        "nice": int(job["nice"]),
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
        "Q": str(_priority(job)),
        "p": f"{_priority(job) / 4294967295:.8f}",
        "y": str(job["nice"]),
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
        "priority": str(_priority(job)),
        "cluster": CLUSTER,
    }.get(name.lower(), "")


def _scontrol_text(job) -> str:
    return " ".join(
        f"{k}={v}"
        for k, v in [
            ("JobId", job["job_id"]),
            ("JobName", job["name"]),
            ("UserId", job["user"]),
            ("JobState", job["state"]),
            ("Reason", job["reason"]),
            ("Priority", _priority(job)),
            ("Nice", job["nice"]),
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
# The fake slurm: the jobs of one database
#
class FakeSlurm:
    """The jobs of the SQLite file `database`: the commands (``execute``) and the scheduler
    (``start`` / ``stop``, or ``tick`` by hand). Several processes may share a database: the state
    changes are transactions, a job started by another process is watched by its pid and rc file."""

    def __init__(
        self,
        database: str | None = None,
        poll: float | None = None,
        *,
        max_running: int | None = None,
        idle_command: str | None = None,
        idle_delay: float | None = None,
        idle_grace: float | None = None,
        executor: Executor | None = None,
    ):
        """`max_running`: jobs running at a time (0: no limit), $BUJANG_FAKE_SLURM_MAX_RUNNING or 1.
        `idle_command`: run while there is no job ($BUJANG_FAKE_SLURM_IDLE_COMMAND), started after
        `idle_delay` seconds without a job ($BUJANG_FAKE_SLURM_IDLE_DELAY, 60), killed `idle_grace`
        seconds after its SIGTERM ($BUJANG_FAKE_SLURM_IDLE_GRACE, 60); POSIX only.
        `executor`: how the jobs start and stop on this OS (bujang.server.fakeslurm_exec)."""
        self.executor = executor or default_executor()
        self.database = os.path.abspath(os.path.expanduser(database or default_database()))
        self.spool = os.path.splitext(self.database)[0] + ".spool"
        self.poll = POLL if poll is None else poll
        if max_running is None:
            max_running = _env_number("BUJANG_FAKE_SLURM_MAX_RUNNING", 1, int)
        self.max_running = max(0, int(max_running))
        if idle_command is None:
            idle_command = os.environ.get("BUJANG_FAKE_SLURM_IDLE_COMMAND", "")
        self.idle: IdleTask | None = None
        if idle_command.strip():
            if self.executor.name != "posix":
                # process groups, bash -c, SIGTERM: no Windows version yet
                raise SystemExit("fakeslurm: the idle command ($BUJANG_FAKE_SLURM_IDLE_COMMAND) is POSIX only")
            self.idle = IdleTask(
                idle_command,
                self.spool,
                delay=_env_number("BUJANG_FAKE_SLURM_IDLE_DELAY", 60.0) if idle_delay is None else idle_delay,
                grace=_env_number("BUJANG_FAKE_SLURM_IDLE_GRACE", 60.0) if idle_grace is None else idle_grace,
            )
        os.makedirs(os.path.dirname(self.database), exist_ok=True)
        # the write transaction the thread is in (load / save inside `_locked` join it)
        self._tx = threading.local()
        self._engine: Engine | None = None
        self._procs: dict[int, subprocess.Popen] = {}
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    #
    # State: the table slurm_jobs (job_id, active, the JSON of the job)
    #
    @property
    def engine(self) -> Engine:
        """The engine of the database, its schema set up on first use"""
        if self._engine is None:
            with self._lock:
                if self._engine is None:
                    engine = sqlite_engine(self.database)
                    self._setup(engine)
                    self._engine = engine
        return self._engine

    def _setup(self, engine: Engine):
        """The schema, once per process (the threads would race on a fresh file)"""
        with engine.begin() as conn:
            if os.path.getsize(self.database) == 0:
                # the jobs keep the environment of their caller
                os.chmod(self.database, 0o600)
            FAKESLURM_METADATA.create_all(conn)
            # an older format brought to the current one: bujang.server.migration
            migration.migrate(conn, "fakeslurm")

    def close(self):
        """The idle connections (the scheduler thread stops)"""
        if self._engine is not None:
            self._engine.dispose()

    @contextmanager
    def _locked(self):
        """A write transaction: one writer at a time, across threads and processes. Re-entrant: a
        `_locked` (or a load / save) inside one joins it"""
        conn = getattr(self._tx, "conn", None)
        if conn is not None:
            yield conn
            return
        with self.engine.begin() as conn:
            self._tx.conn = conn
            try:
                yield conn
            finally:
                self._tx.conn = None

    @contextmanager
    def _reading(self):
        """The transaction of the thread when it is in one (it sees its own writes), else a read"""
        conn = getattr(self._tx, "conn", None)
        if conn is not None:
            yield conn
            return
        with self.engine.connect().execution_options(**read_options) as conn:
            yield conn

    def _datas(self, statement) -> list[str]:
        with self._reading() as conn:
            return [r[0] for r in conn.execute(statement)]

    def load(self, job_id) -> dict | None:
        try:
            job_id = int(job_id)
        except (ValueError, TypeError):
            return None
        rows = self._datas(select(slurm_jobs_table.c.data).where(slurm_jobs_table.c.job_id == job_id))
        job = json.loads(rows[0]) if rows else None
        return job if job and job.get("state") else None

    def save(self, job: dict):
        with self._locked() as conn:
            conn.execute(
                slurm_jobs_table.insert().prefix_with("OR REPLACE"),
                {"job_id": int(job["job_id"]), "active": int(_active(job)), "data": json.dumps(job)},
            )

    def update(self, job_id, **changes) -> dict | None:
        with self._locked():
            job = self.load(job_id)
            if job is None:
                return None
            job.update(changes)
            self.save(job)
            return job

    def all_jobs(self) -> list[dict]:
        """Every job, oldest first"""
        rows = self._datas(select(slurm_jobs_table.c.data).order_by(slurm_jobs_table.c.job_id))
        return [job for job in (json.loads(r) for r in rows) if job.get("state")]

    def find(self, ids) -> list[dict]:
        wanted = {str(i) for i in ids}
        return [j for j in self.all_jobs() if str(j["job_id"]) in wanted]

    def _active_jobs(self) -> list[dict]:
        c = slurm_jobs_table.c
        rows = self._datas(select(c.data).where(c.active == 1).order_by(c.job_id))
        return [job for job in (json.loads(r) for r in rows) if job.get("state")]

    #
    # Commands
    #
    def execute(
        self,
        command: str,
        args: list[str],
        *,
        stdin: str | None = None,
        cwd: str | None = None,
        env: dict | None = None,
        ask_stdin: bool = False,
    ) -> tuple[int, str, str]:
        """Run one slurm command: (exit code, stdout, stderr).

        `stdin`: the standard input of the caller (the script of ``sbatch`` without one on its command
        line), None when not sent: with `ask_stdin`, NeedsStdin is raised when sbatch needs it.
        `cwd` / `env`: the directory and environment of the caller (the job's, for sbatch).
        """
        try:
            if command == "sbatch":
                out = self.sbatch(list(args), stdin, cwd=cwd, env=env)
            elif command in ("squeue", "sacct", "scontrol", "scancel", "sinfo"):
                out = getattr(self, command)(list(args))
            else:
                return 2, "", f"fakeslurm: unknown command {command}\n"
        except NeedsStdin:
            if ask_stdin:
                raise
            return 1, "", f"{command}: error: Batch job submission failed: no script\n"
        except SlurmError as exc:
            return 1, "", f"{command}: error: {exc}\n"
        return 0, out, ""

    def sbatch(self, argv: list[str], stdin: str | None = None, cwd: str | None = None, env: dict | None = None) -> str:
        """`cwd`: the directory sbatch is called from; `env`: the environment of the caller, the job's
        (slurm's default --export=ALL). Both default to the server's."""
        opts, rest = parse_sbatch(argv)
        if "array" in opts:
            raise SlurmError("--array: job arrays are not supported by the fake slurm")

        caller_cwd = os.path.abspath(os.path.expanduser(cwd or os.getcwd()))
        chdir = opts.get("chdir")
        cwd = os.path.join(caller_cwd, os.path.expanduser(chdir)) if isinstance(chdir, str) else caller_cwd
        cwd = os.path.abspath(cwd)
        if opts.get("wrap") not in (None, True):
            text = f"#!/bin/bash\n{opts['wrap']}\n"
            wrapped = True
            script_path, script_args = None, []
        elif rest:
            wrapped = False
            script_path = os.path.abspath(os.path.join(caller_cwd, os.path.expanduser(rest[0])))
            script_args = rest[1:]
            try:
                with open(script_path) as fp:
                    text = fp.read()
            except OSError as exc:
                raise SlurmError(f"Unable to open file {rest[0]}: {exc.strerror}") from None
        elif stdin is None:
            raise NeedsStdin("Batch job submission failed: no script")
        elif stdin:
            text, script_path, script_args, wrapped = stdin, None, [], False
        else:
            raise SlurmError("Batch job submission failed: no script")

        # #SBATCH lines, the command line wins
        from_script, _ = parse_sbatch(script_directives(text))
        opts = {**from_script, **opts}
        deps = parse_dependency(opts.get("dependency"))
        limit = parse_time(opts.get("time"))
        priority = _int_option("priority", opts.get("priority", DEFAULT_PRIORITY))
        # --nice alone: 100, as slurm
        nice = 100 if opts.get("nice") is True else _int_option("nice", opts.get("nice", 0))

        def text_option(name, default=None):
            value = opts.get(name)
            return value if isinstance(value, str) else default

        with self._locked() as db:
            for _, dep in deps:
                if self.load(dep) is None:
                    raise SlurmError("Batch job submission failed: Job dependency problem")
            job_id = db.execute(slurm_jobs_table.insert().values(active=1, data="{}")).inserted_primary_key[0]
            job = {
                "job_id": job_id,
                "name": text_option("job-name") or os.path.basename(script_path or "wrap"),
                "user": getpass.getuser(),
                "partition": text_option("partition", PARTITION),
                "account": text_option("account", "local"),
                "comment": text_option("comment", "").strip('"'),
                "cwd": cwd,
                # the script as it was submitted (slurm keeps a copy too: later edits do not change the job)
                "script_text": text,
                "script_path": script_path,
                "args": script_args,
                # a --wrap command: on Windows without bash, cmd.exe runs it
                "wrapped": wrapped,
                "environment": dict(os.environ if env is None else env),
                "output": text_option("output", "slurm-%j.out"),
                "error": text_option("error"),
                "open_mode": text_option("open-mode", "truncate"),
                "dependency": [list(d) for d in deps],
                "dependency_text": text_option("dependency", ""),
                "held": bool(opts.get("hold")),
                "time_limit": limit,
                "priority": priority,
                "nice": nice,
                "options": {k: v for k, v in opts.items() if k not in ("wrap",)},
                "state": PENDING,
                "reason": "JobHeldUser" if opts.get("hold") else ("Dependency" if deps else "None"),
                "submit_time": time.time(),
                "start_time": None,
                "end_time": None,
                "exit_code": None,
                "signal": None,
                "batch_host": None,
                "pid": None,
                "submit_host": socket.gethostname(),
            }
            self.save(job)
        self._wake.set()

        if opts.get("wait"):
            while True:
                job = self.load(job_id)
                if job["state"] in FINAL and (job.get("exit_code") is not None or not job.get("pid")):
                    if job["state"] != "COMPLETED":
                        raise SlurmError(f"Job {job_id} ended with {job['state']}, exit code {job.get('exit_code')}")
                    break
                if self._thread is None:
                    self.tick()
                time.sleep(self.poll)
        return f"{job_id}\n" if opts.get("parsable") else f"Submitted batch job {job_id}\n"

    def scancel(self, argv: list[str]) -> str:
        ids = [a for a in argv if not a.startswith("-")]
        if not ids:
            raise SlurmError("No job identification provided")
        for job_id in _ids(ids):
            if not job_id.isdigit():
                raise SlurmError(f"Invalid job id specified: {job_id}")
            with self._locked():
                job = self.load(job_id)
                if job is None:
                    raise SlurmError(f"Kill job error on job id {job_id}: Invalid job id specified")
                if job["state"] in FINAL:
                    continue
                was_running = job["state"] == RUNNING
                job.update(state="CANCELLED", reason="None", end_time=time.time())
                self.save(job)
            if was_running and job.get("pid"):
                self._kill_soon(job)
        return ""

    def scontrol(self, argv: list[str]) -> str:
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
                with self._locked():
                    job = self.load(job_id) if job_id.isdigit() else None
                    if job is None:
                        raise SlurmError(f"Invalid job id specified for job {job_id}")
                    if job["state"] != PENDING:
                        raise SlurmError(f"Job {job_id} is not pending: {job['state']}")
                    held = command != "release"
                    reason = "JobHeldUser" if held else ("Dependency" if job["dependency"] else "None")
                    job.update(held=held, reason=reason)
                    self.save(job)
            return ""
        if command == "update":
            return self._scontrol_update(args[1:])
        if command == "top":
            return self._scontrol_top(_ids(args[1:]))
        if command == "show" and len(args) >= 2 and args[1].lower() in ("node", "nodes") and as_json:
            busy = sum(1 for j in self.all_jobs() if j["state"] == RUNNING)
            return json.dumps(self._nodes_json(busy)) + "\n"
        if command == "show" and len(args) >= 2 and args[1].lower() in ("job", "jobs"):
            ids = _ids(args[2:])
            jobs = self.find(ids) if ids else [j for j in self.all_jobs() if j["state"] in (PENDING, RUNNING)]
            if ids and not jobs:
                raise SlurmError("slurm_load_jobs error: Invalid job id specified")
            if as_json:
                return json.dumps({"jobs": [job_json(j) for j in jobs], "meta": _meta()}, indent=1) + "\n"
            return "\n".join(_scontrol_text(j) for j in jobs) + "\n"
        if command == "ping":
            return f"Slurmctld(primary) at {socket.gethostname()} is UP\n"
        raise SlurmError(f"scontrol: {command} is not supported by the fake slurm")

    def _scontrol_update(self, args: list[str]) -> str:
        """scontrol update JobId=<ids> [Priority=N] [Nice=N]: the pending jobs only"""
        fields: dict[str, str] = {}
        for arg in args:
            key, eq, value = arg.partition("=")
            if not eq:
                raise SlurmError(f"scontrol update: invalid argument {arg}")
            fields[key.lower()] = value
        ids = _ids([fields.pop("jobid", None) or fields.pop("job", "")])
        if not ids:
            raise SlurmError("scontrol update: no JobId")
        changes = {}
        for key, value in fields.items():
            if key not in ("priority", "nice"):
                raise SlurmError(f"scontrol update: {key} is not supported by the fake slurm")
            changes[key] = _int_option(key, value)
        if changes.get("priority", 1) < 0:
            raise SlurmError("Invalid priority value")
        for job_id in ids:
            with self._locked():
                job = self.load(job_id) if job_id.isdigit() else None
                if job is None:
                    raise SlurmError(f"Invalid job id specified for job {job_id}")
                if job["state"] != PENDING:
                    raise SlurmError(f"Job {job_id} is not pending: {job['state']}")
                job.update(changes)
                self.save(job)
        self._wake.set()
        return ""

    def _scontrol_top(self, ids: list[str]) -> str:
        """scontrol top <ids>: the jobs go before every other pending job, in the order given"""
        if not ids:
            raise SlurmError("scontrol top: no job id")
        with self._locked():
            jobs = []
            for job_id in ids:
                job = self.load(job_id) if job_id.isdigit() else None
                if job is None or job["state"] != PENDING:
                    raise SlurmError(f"Job {job_id} is not pending")
                jobs.append(job)
            wanted = {j["job_id"] for j in jobs}
            others = [_priority(j) for j in self._active_jobs() if j["state"] == PENDING and j["job_id"] not in wanted]
            top = max(others, default=0) + len(jobs)
            for k, job in enumerate(jobs):
                job.update(priority=top - k + int(job["nice"]))
                self.save(job)
        self._wake.set()
        return ""

    def squeue(self, argv: list[str]) -> str:
        ids = _ids(_option_values(argv, "j", "jobs"))
        states = {s.upper() for s in _ids(_option_values(argv, "t", "states"))}
        jobs = [j for j in self.all_jobs() if j["state"] in (PENDING, RUNNING)]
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
                "Q": "PRIORITY",
                "p": "PRIORITY",
                "y": "NICE",
            }
            lines.append(_format({}, fmt, lambda _, c: header.get(c, c.upper())))
        lines.extend(_format(j, fmt, _squeue_field) for j in jobs)
        return "\n".join(lines) + ("\n" if lines else "")

    def sacct(self, argv: list[str]) -> str:
        ids = _ids(_option_values(argv, "j", "jobs"))
        jobs = self.all_jobs()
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

    def sinfo(self, argv: list[str]) -> str:
        busy = sum(1 for j in self.all_jobs() if j["state"] == RUNNING)
        if "--json" in argv:
            return json.dumps(self._sinfo_json(busy)) + "\n"
        line = f"{PARTITION}*    up   infinite      1   {'mix' if busy else 'idle'} {socket.gethostname()}"
        if "-h" in argv or "--noheader" in argv:
            return line + "\n"
        return "PARTITION AVAIL  TIMELIMIT  NODES  STATE NODELIST\n" + line + "\n"

    @staticmethod
    def _nodes_json(busy: int) -> dict:
        """scontrol show nodes --json: this machine, one node of the one partition"""
        group = FakeSlurm._sinfo_json(busy)["sinfo"][0]
        return {
            "nodes": [
                {
                    "name": group["nodes"]["nodes"][0],
                    "state": group["node"]["state"],
                    "partitions": [PARTITION],
                    "cpus": group["cpus"]["total"],
                    "alloc_cpus": 0,
                    "real_memory": group["memory"]["maximum"],
                    "alloc_memory": 0,
                    "gres": "",
                    "gres_used": "",
                    "reason": "",
                }
            ],
            "meta": {"slurm": {"version": {"major": "fake", "minor": "", "micro": ""}}},
            "errors": [],
            "warnings": [],
        }

    @staticmethod
    def _sinfo_json(busy: int) -> dict:
        """sinfo --json as Slurm 23.02 and later give it: this machine, one node of the one partition"""
        cpus = os.cpu_count() or 1
        try:
            memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // (1024 * 1024)
        except (ValueError, OSError, AttributeError):
            memory = 0
        infinite = {"set": False, "infinite": True, "number": 0}
        return {
            "sinfo": [
                {
                    "node": {"state": ["MIXED" if busy else "IDLE"]},
                    "nodes": {"allocated": int(bool(busy)), "idle": int(not busy), "total": 1,
                              "nodes": [socket.gethostname()]},
                    "cpus": {"allocated": 0, "idle": cpus, "total": cpus},
                    "memory": {"minimum": memory, "maximum": memory},
                    "gres": {"total": "", "used": ""},
                    "features": {"total": "", "active": ""},
                    "reason": {"description": ""},
                    "partition": {"name": PARTITION, "partition": {"state": ["UP"]},
                                  "maximums": {"time": infinite}, "defaults": {"time": infinite}},
                }
            ],
            "meta": {"slurm": {"version": {"major": "fake", "minor": "", "micro": ""}}},
            "errors": [],
            "warnings": [],
        }  # fmt: skip

    #
    # The scheduler: start the jobs, watch them, record how they ended
    #
    def start(self):
        """Start the scheduler thread (once)"""
        with self._lock:
            if self._thread is not None:
                return
            self._stopping.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="fakeslurm-scheduler")
            self._thread.start()

    def stop(self, timeout: float = 5):
        """Stop the scheduler thread; the running jobs go on, a next server watches them"""
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None:
            self._stopping.set()
            self._wake.set()
            # the thread stops the idle command on its way out: give it its grace
            thread.join(timeout + (self.idle.grace if self.idle is not None and self.idle.alive() else 0))

    @property
    def running(self) -> bool:
        return self._thread is not None

    def _loop(self):
        try:
            while not self._stopping.is_set():
                try:
                    self.tick()
                except Exception:
                    log.exception("fakeslurm: the scheduler failed a round")
                self._wake.wait(self.poll)
                self._wake.clear()
        finally:
            if self.idle is not None:
                self.idle.stop()
            self.close()

    def tick(self):
        """One round of the scheduler: the started jobs, then the pending ones by priority (then in
        the order of their ids) while the machine has room (`max_running`), the idle command"""
        for job in self._active_jobs():
            if job["state"] != PENDING:
                self._watch(job)
        jobs = self._active_jobs()
        ready = [job for job in jobs if job["state"] == PENDING and self._consider(job)]
        ready.sort(key=lambda job: (-_priority(job), job["job_id"]))
        running = sum(1 for job in jobs if _occupies(job))
        idle_there = self.idle.update(busy=bool(running or ready)) if self.idle is not None else False
        # the first job left waiting waits for Resources, the ones behind it for Priority (as slurm)
        waiting = "Resources"
        for job in ready:
            if idle_there or not self._has_room(running) or not self._launch(job["job_id"]):
                if job["reason"] != waiting:
                    self.update(job["job_id"], reason=waiting)
                waiting = "Priority"
                continue
            running += 1

    def _has_room(self, running: int) -> bool:
        return not self.max_running or running < self.max_running

    def _dependencies_state(self, job) -> tuple[bool, bool]:
        """(ready, never): the dependencies allow the job to start / can no longer be satisfied"""
        for kind, dep_id in job.get("dependency") or []:
            dep = self.load(dep_id)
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

    def _consider(self, job) -> bool:
        """A pending job: True when its dependencies and hold allow it to start"""
        if job["held"]:
            return False
        ready, never = self._dependencies_state(job)
        if never:
            self.update(job["job_id"], state="CANCELLED", reason="DependencyNeverSatisfied", end_time=time.time())
        elif not ready:
            if job["reason"] != "Dependency":
                self.update(job["job_id"], reason="Dependency")
        return ready

    def _files(self, job_id) -> tuple[str, str]:
        """(script, rc file) of a job, in the spool folder (the script's suffix is the executor's: .sh, .ps1, ...)"""
        return os.path.join(self.spool, f"{job_id}.sh"), os.path.join(self.spool, f"{job_id}.rc")

    def _stop_file(self, job_id) -> str:
        """Created to stop a job politely (Windows: the runner sends it a Ctrl-Break)"""
        return os.path.join(self.spool, f"{job_id}.stop")

    def _kill_soon(self, job):
        self.executor.kill_soon(job["pid"], self._stop_file(job["job_id"]))

    def _launch(self, job_id: int) -> bool:
        """Start the job: False when it no longer may, or the machine has no room (counted in the
        transaction: another server on the database may have started one)"""
        host = socket.gethostname()
        with self._locked():
            job = self.load(job_id)
            if job is None or job["state"] != PENDING or job["held"]:
                return False
            if not self._has_room(sum(1 for j in self._active_jobs() if _occupies(j))):
                return False
            job.update(state=RUNNING, reason="None", start_time=time.time(), batch_host=host)
            self.save(job)

        out = os.path.join(job["cwd"], _expand(job["output"], job))
        err = os.path.join(job["cwd"], _expand(job["error"], job)) if job.get("error") else out
        mode = "a" if job.get("open_mode") == "append" else "w"
        env = dict(job.get("environment") or os.environ)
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
            env["SLURM_JOB_END_TIME"] = str(int(job["start_time"] + job["time_limit"]))

        _, rc_file = self._files(job_id)
        base = os.path.join(self.spool, str(job_id))
        try:
            os.makedirs(self.spool, exist_ok=True)
            for path in (rc_file, self._stop_file(job_id)):
                if os.path.exists(path):
                    os.unlink(path)
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            os.makedirs(os.path.dirname(err) or ".", exist_ok=True)
            with open(out, mode) as fout:
                ferr = fout if err == out else open(err, mode)
                try:
                    try:
                        proc = self.executor.launch(
                            job, base, rc_file, self._stop_file(job_id), env=env, stdout=fout, stderr=ferr
                        )
                    except LaunchError as exc:
                        # where the user looks: the job's error file
                        ferr.write(f"fakeslurm: job {job_id} cannot start: {exc}\n")
                        raise
                finally:
                    if ferr is not fout:
                        ferr.close()
        except (OSError, LaunchError) as exc:
            log.warning("fakeslurm: could not start job %s: %s", job_id, exc)
            self.update(job_id, state="FAILED", reason="LaunchFailed", end_time=time.time(), exit_code=1)
            self._cleanup(job_id)
            return True
        self._procs[job_id] = proc
        self.update(job_id, pid=proc.pid)
        return True

    def _watch(self, job):
        """A started job: its end, its time limit"""
        job_id = job["job_id"]
        proc = self._procs.get(job_id)
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                del self._procs[job_id]
                self._finish(job_id, rc)
                return
        elif not job.get("pid"):
            # started by a server that died before recording the pid
            if time.time() - (job.get("start_time") or 0) > _START_GRACE:
                self._finish(job_id, None)
            return
        elif not self.executor.alive(job["pid"], since=job.get("start_time")):
            # started by another server: its exit code is in the rc file
            self._finish(job_id, self._read_rc(job_id))
            return

        limit = job.get("time_limit")
        if job["state"] == RUNNING and limit is not None and time.time() > job["start_time"] + limit:
            if not job.get("timed_out"):
                self.update(job_id, timed_out=True)
                self._kill_soon(job)

    def _read_rc(self, job_id) -> int | None:
        try:
            with open(self._files(job_id)[1]) as fp:
                return int(fp.read().strip())
        except (OSError, ValueError):
            return None

    def _finish(self, job_id, rc: int | None):
        """Record the end of a job: `rc` the exit status (negative: killed by that signal), None unknown"""
        with self._locked():
            job = self.load(job_id)
            if job is None:
                return
            signum = None
            if rc is None:
                # killed before it wrote its exit code: at its time limit, or the node failed
                if job["state"] in FINAL:
                    pass
                elif job.get("timed_out"):
                    job.update(state="TIMEOUT", reason="TimeLimit")
                else:
                    job.update(state="NODE_FAIL", reason="NodeDown")
                exit_code = 1
            else:
                if rc < 0:
                    signum, exit_code = -rc, 128 - rc
                else:
                    exit_code = rc
                    # `$?` of the shell for a script killed by a signal (on Windows, a code is a code)
                    if self.executor.name == "posix" and rc > 128 and rc - 128 < signal.NSIG:
                        signum = rc - 128
                if job["state"] in FINAL:
                    pass
                elif job.get("timed_out"):
                    job.update(state="TIMEOUT", reason="TimeLimit")
                else:
                    job.update(
                        state="COMPLETED" if rc == 0 else "FAILED", reason="None" if rc == 0 else "NonZeroExitCode"
                    )
            if not job.get("end_time") or job["state"] != "CANCELLED":
                job["end_time"] = time.time()
            job.update(exit_code=exit_code, signal=signum)
            self.save(job)
        self._cleanup(job_id)

    def _cleanup(self, job_id):
        # <id>.sh / .ps1 / .cmd / ..., <id>.rc, <id>.stop (not <id>0.sh: the dot comes right after the id)
        for path in glob.glob(os.path.join(glob.escape(self.spool), f"{job_id}.*")):
            try:
                os.unlink(path)
            except OSError:
                pass
