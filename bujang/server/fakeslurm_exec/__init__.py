"""How the fake slurm (bujang.server.fakeslurm) starts, watches and stops a job on this machine.

``FakeSlurm`` keeps the jobs and decides when they start; an executor is the OS side of it:

* ``launch``: write the script in the spool folder, start the job, its output in the job's files and
  its exit code in the rc file (read by a server started later, when this one is gone);
* ``alive``: does the job of a pid still run (a job started by another server);
* ``kill``: stop it politely, then for good after a grace period (scancel, time limit).

One module per OS, nothing shared but this interface:

    posix.py            Linux, macOS: sh -c 'bash <script>; echo $? > <rc>', SIGTERM then SIGKILL
    windows.py          Windows: the interpreter of the script, Ctrl-Break then taskkill /T /F
    windows_runner.py   the process windows.py runs each job under (standard library only)

$BUJANG_FAKE_SLURM_EXECUTOR=posix|windows chooses one (the default follows the OS).
"""

from __future__ import annotations

import os
import threading


class LaunchError(Exception):
    """The job cannot start (no interpreter for its script): the message goes to its output file"""


class Executor:
    name = "?"

    def launch(self, job: dict, base: str, rc_file: str, stop_file: str, *, env: dict, stdout, stderr):
        """Start `job`: its script written at `base` + a suffix, its exit code to `rc_file`; `stop_file`
        is created to stop it. Returns the Popen"""
        raise NotImplementedError

    def alive(self, pid, since: float | None = None) -> bool:
        """`pid` still runs; `since`: when its job started (a pid reused later is not the job)"""
        raise NotImplementedError

    def kill(self, pid, stop_file: str, grace: float = 5.0):
        """Stop the job of `pid` and its children: politely, then for good after `grace` seconds"""
        raise NotImplementedError

    def kill_soon(self, pid, stop_file: str):
        """kill without waiting: the scheduler records the end"""
        threading.Thread(target=self.kill, args=(pid, stop_file), daemon=True, name=f"fakeslurm-kill-{pid}").start()


def default_executor() -> Executor:
    """$BUJANG_FAKE_SLURM_EXECUTOR (posix, windows), else the one of this OS"""
    name = os.environ.get("BUJANG_FAKE_SLURM_EXECUTOR") or ("windows" if os.name == "nt" else "posix")
    if name == "windows":
        if os.name != "nt":
            raise SystemExit("BUJANG_FAKE_SLURM_EXECUTOR=windows: not on Windows")
        from .windows import WindowsExecutor

        return WindowsExecutor()
    if name == "posix":
        if os.name == "nt":
            raise SystemExit("BUJANG_FAKE_SLURM_EXECUTOR=posix: not on Windows")
        from .posix import PosixExecutor

        return PosixExecutor()
    raise SystemExit(f"BUJANG_FAKE_SLURM_EXECUTOR={name!r}: posix or windows")
