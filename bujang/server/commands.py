"""Execution of the ssh / scp / rsync commands, replaceable for tests or other transports."""

from __future__ import annotations

import logging
import subprocess
import traceback

log = logging.getLogger("bujang")


def _result(success, stdout="", stderr="", returncode=0, timed_out=False):
    return {
        "success": success,
        "stdout": stdout,
        "stderr": stderr,
        "returncode": returncode,
        "timed_out": timed_out,
    }


class CommandRunner:
    """Runs commands on the clusters (through ssh) and locally (rsync, scp).

    Results are dicts: success, stdout, stderr, returncode, timed_out.
    """

    def remote(self, host: str, command: str, timeout: float = 5) -> dict:
        """``ssh <host> <command>`` through a shell: `command` is quoted by the caller"""
        try:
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
