"""Execution of the ssh / scp / rsync commands, replaceable for tests or other transports."""

from __future__ import annotations

import logging
import os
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

    def configure_local(self, database: str):
        """The fake slurm of the `local` clusters: its jobs in the SQLite file `database` (the local
        cache's state.db), its commands (sbatch, squeue, ...) first in PATH"""
        from .. import fakeslurm

        database = os.path.abspath(os.path.expanduser(database))
        bin_dir = fakeslurm.write_shims(state=database)
        self.local_env = {
            "BUJANG_FAKE_SLURM_DB": database,
            "PATH": bin_dir + os.pathsep + os.environ.get("PATH", ""),
        }

    def _local_shell(self, command: str, timeout: float) -> dict:
        # what ssh does: the words of `command` joined with spaces, run by the (here local) shell
        env = {**os.environ, **self.local_env}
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
                f"ssh {host} {command}",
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
        args = tuple(_local_path(a) for a in args)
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
