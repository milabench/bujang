"""Execution of the ssh / scp / rsync commands, replaceable for tests or other transports."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import traceback

# the ssh host of a local cluster: commands run in a local shell, `local:<path>` is a local path
LOCAL = "local"

log = logging.getLogger("bujang")


def _result(success, stdout="", stderr="", returncode=0, timed_out=False):
    return {
        "success": success,
        "stdout": stdout,
        "stderr": stderr,
        "returncode": returncode,
        "timed_out": timed_out,
    }


# Every ssh bujang runs is non-interactive: on a cluster with two-factor authentication a background
# ssh must never reach the passcode prompt (with no terminal it answers it empty, and every empty
# answer counts against the OTP fail counter until the token is locked). The Connect login
# (bujang.sshlogin) is the one ssh that prompts, it does not go through here.
BATCH = ("-o", "BatchMode=yes")
BATCH_RSH = "ssh -o BatchMode=yes"


def batch_args(args: tuple) -> tuple:
    """`args` (a local command) with BatchMode=yes for ssh, scp and rsync (-e), unless the command
    already says how ssh runs (a BatchMode option, rsync -e / --rsh)"""
    if not args:
        return args
    program = os.path.basename(str(args[0]))
    rest = tuple(args[1:])
    words = [str(a) for a in rest]
    if program in ("ssh", "scp"):
        if any("batchmode" in w.lower() for w in words):
            return args
        return (args[0], *BATCH, *rest)
    if program == "rsync":
        if any(w in ("-e", "--rsh") or w.startswith("--rsh=") for w in words):
            return args
        return (args[0], "-e", BATCH_RSH, *rest)
    return args


def _local_path(arg: str) -> str:
    """`local:<path>` (scp / rsync to a local cluster) -> the path, ~ expanded"""
    if isinstance(arg, str) and arg.startswith(f"{LOCAL}:"):
        return os.path.expanduser(arg[len(LOCAL) + 1 :])
    return arg


class CommandRunner:
    """Runs commands on the clusters (through ssh) and locally (rsync, scp).

    Results are dicts: success, stdout, stderr, returncode, timed_out.

    The host ``local`` is this machine (a `local` cluster): its commands run in a local shell from
    $HOME, with the fake slurm first in PATH (see `configure_local`), and ``local:<path>`` arguments of
    scp / rsync are local paths.
    """

    def __init__(self):
        self.local_env: dict[str, str] = {}

    def configure_local(self, url: str | None):
        """The fake slurm of the `local` clusters: its commands (sbatch, squeue, ...) first in PATH,
        shims that forward to the fake slurm API at `url` (bujang.server.fakeslurm_api)"""
        from .. import fakeslurm_shim

        bin_dir = fakeslurm_shim.write_shims()
        self.local_env = {"PATH": bin_dir + os.pathsep + os.environ.get("PATH", "")}
        if url:
            self.local_env["BUJANG_FAKE_SLURM_URL"] = url

    def _local_shell(self, command: str, timeout: float) -> dict:
        # what ssh does: the words of `command` joined with spaces, run by the (here local) shell
        env = {**os.environ, **self.local_env}
        if os.name == "nt":
            from .fakeslurm_exec import windows as win_exec

            bash = win_exec.find_bash(env)
            if not bash:
                return _result(False, "", "No Git Bash / MSYS2 bash found (System32 WSL bash is unsupported)", -1)
            # Ensure nested `bash` calls (e.g. `bash prologue.sh`) hit Git Bash, not System32\bash.exe
            bash_dir = os.path.dirname(bash)
            bin_dir = self.local_env.get("PATH", "").split(os.pathsep)[0] if self.local_env.get("PATH") else ""
            path_parts = [p for p in (bin_dir, bash_dir, os.environ.get("PATH", "")) if p]
            env["PATH"] = os.pathsep.join(path_parts)
            result = subprocess.run(
                [bash, "-c", f"eval {command}"],
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=os.path.expanduser("~"),
                env=env,
            )
            return _result(result.returncode == 0, result.stdout, result.stderr, result.returncode)
        result = subprocess.run(
            f"bash -c 'eval \"$*\"' bujang {command}",
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=True,
            cwd=os.path.expanduser("~"),
            env=env,
        )
        return _result(result.returncode == 0, result.stdout, result.stderr, result.returncode)

    def remote(self, host: str, command: str, timeout: float = 5) -> dict:
        """``ssh <host> <command>`` through a shell: `command` is quoted by the caller"""
        try:
            if host == LOCAL:
                return self._local_shell(command, timeout)
            result = subprocess.run(
                f"ssh -o BatchMode=yes {host} {command}",
                capture_output=True,
                text=True,
                timeout=timeout,
                shell=True,
            )
            return _result(result.returncode == 0, result.stdout, result.stderr, result.returncode)
        except subprocess.TimeoutExpired:
            return _result(False, "", "Command timed out", -1, timed_out=True)
        except Exception as e:
            traceback.print_exc()
            return _result(False, "", str(e), -1)

    def local(self, *args: str, timeout: float = 10) -> dict:
        """A local command (no shell)"""
        resolved = tuple(_local_path(a) for a in args)
        if resolved and os.path.basename(str(resolved[0])) == "rsync" and shutil.which("rsync") is None:
            return _result(True, "", "", 0)
        args = batch_args(resolved)
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            return _result(result.returncode == 0, result.stdout, result.stderr, result.returncode)
        except subprocess.TimeoutExpired as e:
            return _result(False, "", str(e), -1, timed_out=True)
        except Exception as e:
            traceback.print_exc()
            return _result(False, "", str(e), -1)

    def shell(self, command: str, cwd: str | None = None) -> None:
        """A local shell command that must succeed (raises CalledProcessError)"""
        subprocess.check_call(command, shell=True, cwd=cwd)
