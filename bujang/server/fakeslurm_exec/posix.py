"""The fake slurm jobs on Linux and macOS.

A job is ``sh -c 'bash <script> <args>; echo $? > <rc file>'`` in a session of its own: it outlives
a restart of the server, which finds it by its pid. scancel and the time limit SIGTERM the session,
then SIGKILL it after the grace period.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time

from . import Executor

# the job: its script and arguments, its exit code written to the rc file (kept when the server dies)
JOB_SHELL = 'rc=$1; shift; bash "$@"; code=$?; echo $code > "$rc"; exit $code'


def alive(pid) -> bool:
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
    except FileNotFoundError:
        if os.path.isdir("/proc"):
            return True
    except (OSError, IndexError):
        return True
    # no /proc (macOS): ask ps for the state
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5)
        return not out.stdout.strip().startswith("Z")
    except (OSError, subprocess.SubprocessError):
        return True


def kill(pgid, grace=5.0):
    """SIGTERM the job's process group, SIGKILL after `grace` seconds"""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    end = time.time() + grace
    while time.time() < end:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def group_alive(pgid) -> bool:
    """The process group `pgid` still has a process"""
    try:
        os.killpg(int(pgid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class PosixExecutor(Executor):
    name = "posix"

    def launch(self, job, base, rc_file, stop_file, *, env, stdout, stderr):
        script = f"{base}.sh"
        with open(script, "w") as fp:
            fp.write(job["script_text"])
        return subprocess.Popen(
            ["sh", "-c", JOB_SHELL, "fakeslurm-job", rc_file, script, *job["args"]],
            cwd=job["cwd"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        )

    def alive(self, pid, since=None):
        return alive(pid)

    def kill(self, pid, stop_file, grace=5.0):
        # no stop file here: SIGTERM is the polite stop
        kill(pid, grace)
