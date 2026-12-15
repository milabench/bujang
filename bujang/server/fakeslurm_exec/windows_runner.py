"""The runner of a fake slurm job on Windows (fakeslurm_exec.windows.WindowsExecutor).

    python -I windows_runner.py RC_FILE STOP_FILE argv PROGRAM [ARGS...]
    python -I windows_runner.py RC_FILE STOP_FILE cmdline "COMMAND LINE"

It does what ``sh -c '...; echo $? > rc'`` does on POSIX, plus what Windows has no signal for:

* it runs the job (its standard handles are the runner's: the job's output files) and writes the
  exit code to RC_FILE, so a fake slurm server started later finds how the job ended;
* when STOP_FILE appears (scancel, time limit), it sends CTRL_BREAK_EVENT to the job's process group:
  the polite stop, like SIGTERM (Python raises KeyboardInterrupt, or calls a ``signal.SIGBREAK``
  handler). The server kills the whole tree after a grace period.

A Ctrl-Break event only reaches processes attached to the console of the sender: the runner shares
its (hidden) console with the job, the server does not. Standard library only, run as a file.

Off Windows it runs too, for the tests of the Windows executor on Linux: `_new_group` and `_stop` are
the only places that know.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys

POLL = 0.25


def write_rc(path: str, code: int):
    """The exit code, written whole (a reader never sees half a file)"""
    tmp = f"{path}.tmp"
    with open(tmp, "w") as fp:
        fp.write(f"{code}\n")
    os.replace(tmp, path)


def _new_group() -> dict:
    """The Popen options of a process group of its own, which _stop signals"""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}  # tests


def _stop(proc: subprocess.Popen):
    """The polite stop: Ctrl-Break to the job's process group"""
    try:
        if os.name == "nt":
            os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(proc.pid, signal.SIGTERM)  # tests
    except OSError:
        pass


def run(rc_file: str, stop_file: str, mode: str, command: list[str]) -> int:
    if mode == "cmdline":
        if len(command) != 1:
            raise SystemExit("fakeslurm_runner: cmdline takes one command line")
        command = command[0]
    elif mode != "argv" or not command:
        raise SystemExit(f"fakeslurm_runner: unknown mode {mode!r}")
    try:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=1, stderr=2, **_new_group())
    except OSError as exc:
        print(f"fakeslurm: cannot start the job: {exc}", file=sys.stderr, flush=True)
        write_rc(rc_file, 127)
        return 127
    stopped = False
    while True:
        try:
            code = proc.wait(timeout=POLL)
            break
        except subprocess.TimeoutExpired:
            pass
        if not stopped and os.path.exists(stop_file):
            stopped = True
            _stop(proc)
    # tests: the shell's $? for a job killed by a signal (on Windows a code is >= 0)
    if code < 0:
        code = 128 - code
    write_rc(rc_file, code)
    return code


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 4:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    code = run(argv[0], argv[1], argv[2], argv[3:])
    # an NTSTATUS (0xC000013A ...) does not fit the int of sys.exit: the same 32 bits, signed
    return code - 2**32 if code >= 2**31 else code


if __name__ == "__main__":
    sys.exit(main())
