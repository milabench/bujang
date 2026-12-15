"""The fake slurm shims: sbatch, squeue, sacct, scontrol, scancel, sinfo that send their command line to
the fake slurm server (bujang.server.fakeslurm_api) and print its answer. No slurm logic here.

    POST $BUJANG_FAKE_SLURM_URL/<command>  {"args", "cwd", "env", "stdin"?}
      -> {"returncode", "stdout", "stderr"}, or {"needs_stdin": true}: sbatch without a script on its
         command line, sent again with the standard input

Standard library only, run as a file (``python -I fakeslurm_shim.py sbatch ...``): a call costs a
python start, not an import of bujang. ``write_shims`` writes the scripts to put first in PATH.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import urllib.error
import urllib.request

COMMANDS = ("sbatch", "squeue", "sacct", "scontrol", "scancel", "sinfo")
# `bujang serve` on its default port
DEFAULT_URL = "http://127.0.0.1:8765/api/fakeslurm"


def request(url: str, command: str, body: dict) -> dict:
    """POST <url>/<command>: the answer of the server, or an error in the same form"""
    req = urllib.request.Request(
        f"{url.rstrip('/')}/{command}",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        # no timeout: sbatch --wait holds the call until the job ends
        with urllib.request.urlopen(req) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("error")
        except (ValueError, AttributeError):
            detail = None
        return {"returncode": 1, "stdout": "", "stderr": f"{command}: error: {detail or exc}\n"}
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": f"{command}: error: the fake slurm server {url} is not reachable ({reason}): is it running?\n",
        }


def call(command: str, args: list[str], url: str | None = None) -> int:
    """Run `command` on the fake slurm server: print its output, return its exit code"""
    url = url or os.environ.get("BUJANG_FAKE_SLURM_URL") or DEFAULT_URL
    body = {"args": list(args), "cwd": os.getcwd(), "env": dict(os.environ)}
    reply = request(url, command, body)
    if reply.get("needs_stdin"):
        piped = sys.stdin is not None and not sys.stdin.isatty()
        reply = request(url, command, {**body, "stdin": sys.stdin.read() if piped else ""})
    sys.stdout.write(reply.get("stdout") or "")
    sys.stderr.write(reply.get("stderr") or "")
    sys.stdout.flush()
    return int(reply.get("returncode", 1))


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(f"usage: fakeslurm_shim.py {{{','.join(COMMANDS)}}} [args...]", file=sys.stderr)
        return 2
    return call(argv[0], argv[1:])


SHIM = """#!/bin/sh
# bujang fake slurm ({command}): sent to the fake slurm server ($BUJANG_FAKE_SLURM_URL)
export BUJANG_FAKE_SLURM_URL="${{BUJANG_FAKE_SLURM_URL:-{url}}}"
exec {python} -I {module} {command} "$@"
"""


# Windows (cmd.exe, PowerShell): sbatch.cmd, ... next to the sh shims (Git Bash runs those)
CMD_SHIM = """@echo off
rem bujang fake slurm ({command}): sent to the fake slurm server (%BUJANG_FAKE_SLURM_URL%)
setlocal
if not defined BUJANG_FAKE_SLURM_URL set "BUJANG_FAKE_SLURM_URL={url}"
"{python}" -I "{module}" {command} %*
exit /b %ERRORLEVEL%
"""


def _console_python(executable: str) -> str:
    """python.exe next to pythonw.exe (a service runs pythonw): the shims print to a console"""
    folder, base = os.path.split(executable)
    if base.lower() == "pythonw.exe" and os.path.exists(os.path.join(folder, "python.exe")):
        return os.path.join(folder, "python.exe")
    return executable


def default_shims_folder() -> str:
    """Where bujang writes the shims of its local clusters: the user cache, out of the job folder"""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "bujang", "fakeslurm", "bin")


def write_shims(folder: str | None = None, url: str | None = None, python: str | None = None) -> str:
    """sbatch, squeue, ... scripts in `folder` that call a fake slurm server: put `folder` first in PATH.

    `url`: the fake slurm API they call when $BUJANG_FAKE_SLURM_URL is not set (default: DEFAULT_URL)
    """
    folder = os.path.abspath(os.path.expanduser(folder or default_shims_folder()))
    os.makedirs(folder, exist_ok=True)
    python = _console_python(python or sys.executable)
    module = os.path.abspath(__file__)
    for command in COMMANDS:
        text = SHIM.format(
            command=command,
            url=url or DEFAULT_URL,
            python=shlex.quote(python),
            module=shlex.quote(module),
        )
        _write(os.path.join(folder, command), text, "\n")
        if os.name == "nt":
            text = CMD_SHIM.format(command=command, url=url or DEFAULT_URL, python=python, module=module)
            _write(os.path.join(folder, f"{command}.cmd"), text, "\r\n")
    return folder


def _write(path: str, text: str, newline: str):
    """`text` with these line endings, unless the file has it already"""
    try:
        with open(path, newline="") as fp:
            if fp.read() == text.replace("\n", newline):
                return
    except OSError:
        pass
    with open(path, "w", newline=newline) as fp:
        fp.write(text)
    os.chmod(path, 0o755)


if __name__ == "__main__":
    sys.exit(main())
