"""The fake slurm jobs on Windows.

The interpreter of a job comes from the ``#!`` line of its script, else from its file extension:

    #!/bin/bash, #!/bin/sh, none   bash: Git for Windows (Git\\bin\\bash.exe), $BUJANG_FAKE_SLURM_BASH
    #!/usr/bin/env python3, .py    the python of the job's PATH, else the one of bujang
    #!pwsh, #!powershell, .ps1     PowerShell (-NoProfile -ExecutionPolicy Bypass -File)
    #!cmd, .bat, .cmd              cmd.exe; ``sbatch --wrap`` too when there is no bash
    #!<other program>              that program from the job's PATH

The WSL launcher (System32\\bash.exe) is never taken for bash: it runs in another file system.

Each job runs under windows_runner.py, in a hidden console of its own, out of the job object of the
server when Windows allows it (so the jobs outlive a restart of the service). The runner writes the
rc file, and sends the job a CTRL_BREAK_EVENT when the stop file appears: Windows has no SIGTERM, and
a console event only reaches processes on the console of the sender. After the grace period:
``taskkill /T /F`` on the runner and everything under it.

`plan` (which interpreter, which file, which command) is plain Python; the process calls are the
three methods ``_start``, ``alive`` and ``_force_kill`` of WindowsExecutor.
"""

from __future__ import annotations

import logging
import ntpath
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field

from . import Executor, LaunchError

log = logging.getLogger("bujang")

RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "windows_runner.py")

BASH_NAMES = ("bash", "sh", "dash")
PYTHON_NAMES = ("python", "python3", "py")
POWERSHELL_NAMES = ("pwsh", "powershell")
EXTENSIONS = {".sh": "bash", ".bash": "bash", ".py": "python", ".ps1": "pwsh", ".bat": "cmd", ".cmd": "cmd"}


#
# The plan: which interpreter runs the script, from which file, with which command
#
@dataclass
class Plan:
    suffix: str  # of the spool script (cmd and PowerShell want theirs)
    text: str  # what to write there
    newline: str  # line endings of the file: "\r\n" for cmd, else the text as it is
    mode: str  # for the runner: "argv" (a program and its arguments) or "cmdline" (one line, cmd.exe)
    command: list[str] = field(default_factory=list)  # "{script}" (or "{script/}": forward slashes) = the file


def shebang(text: str) -> tuple[str, list[str]] | None:
    """(program, its arguments) of a ``#!`` first line: ``#!/usr/bin/env python3 -u`` ->
    ("python3", ["-u"]); None without one"""
    first = text.split("\n", 1)[0].rstrip("\r")
    if not first.startswith("#!"):
        return None
    words = first[2:].split()
    if not words:
        return None
    program, extra = words[0], words[1:]
    if _name(program) == "env":
        extra = [w for w in extra if w != "-S"]
        if not extra:
            return None
        program, extra = extra[0], extra[1:]
    return program, extra


def _name(program: str) -> str:
    """bash of /bin/bash or C:\\Git\\bin\\bash.exe; python3 of python3.12"""
    name = ntpath.basename(program.replace("/", "\\")).lower()
    name = name[:-4] if name.endswith(".exe") else name
    if name.startswith("python"):
        return "python3" if name.startswith("python3") else "python"
    return name


def _env_get(env: dict, key: str) -> str | None:
    """A variable of a Windows environment: its names ignore case"""
    if key in env:
        return env[key]
    lowered = key.lower()
    return next((v for k, v in env.items() if k.lower() == lowered), None)


def _no_store_alias(path: str | None) -> str | None:
    """The python of the Microsoft Store aliases (WindowsApps) opens the Store: not a python"""
    if path and "\\windowsapps\\" in path.lower().replace("/", "\\"):
        return None
    return path


def _drop_first_line(text: str) -> str:
    return text.split("\n", 1)[1] if "\n" in text else ""


def console_python(executable: str | None = None) -> str:
    """python.exe next to pythonw.exe (a service runs pythonw): the jobs and the runner want a console"""
    executable = executable or sys.executable
    folder, base = os.path.split(executable)
    if base.lower() == "pythonw.exe":
        candidate = os.path.join(folder, "python.exe")
        if os.path.exists(candidate):
            return candidate
    return executable


def find_bash(env: dict | None = None) -> str | None:
    """The bash of Git for Windows (or MSYS2, Cygwin): $BUJANG_FAKE_SLURM_BASH, bash in PATH, next to
    git, then the usual Git folders. Not the WSL launcher of System32"""
    env = os.environ if env is None else env
    given = _env_get(env, "BUJANG_FAKE_SLURM_BASH")
    if given:
        return given
    path = _env_get(env, "PATH")
    candidates = []
    found = shutil.which("bash", path=path)
    if found:
        candidates.append(found)
    git = shutil.which("git", path=path)
    if git:
        # Git\cmd\git.exe, Git\bin\git.exe, Git\mingw64\bin\git.exe
        root = os.path.dirname(os.path.dirname(git))
        for up in (root, os.path.dirname(root)):
            candidates.append(os.path.join(up, "bin", "bash.exe"))
    for variable in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        folder = _env_get(env, variable)
        if folder:
            candidates.append(os.path.join(folder, "Git", "bin", "bash.exe"))
    local = _env_get(env, "LOCALAPPDATA")
    if local:
        candidates.append(os.path.join(local, "Programs", "Git", "bin", "bash.exe"))
    system = (_env_get(env, "SystemRoot") or "C:\\Windows").lower().replace("/", "\\")
    for candidate in candidates:
        lowered = candidate.lower().replace("/", "\\")
        if lowered.startswith(system + "\\") or "\\windowsapps\\" in lowered:
            continue
        # Git\usr\bin\bash.exe has no Git tools in PATH: Git\bin\bash.exe is the launcher that sets it
        if lowered.endswith("\\usr\\bin\\bash.exe"):
            launcher = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(candidate))), "bin", "bash.exe")
            if os.path.isfile(launcher):
                candidate = launcher
        if os.path.isfile(candidate):
            return candidate
    return None


def plan(job: dict, env: dict, *, bash=None, python=None, which=None, comspec=None) -> Plan:
    """How `job` runs. `bash`, `python`: the interpreters found (None: none); `which(name)`: a program
    of the job's PATH; `comspec`: cmd.exe. Raises LaunchError"""
    if which is None:
        path = _env_get(env, "PATH")

        def which(name):
            return shutil.which(name, path=path)

    text = job["script_text"]
    args = list(job.get("args") or [])
    found = shebang(text)
    if found:
        program, extra = found
        kind = _name(program)
    else:
        program, extra = None, []
        extension = os.path.splitext(job.get("script_path") or "")[1].lower()
        kind = EXTENSIONS.get(extension, "bash")
    if kind in BASH_NAMES:
        kind = "bash"
    elif kind in PYTHON_NAMES:
        kind = "python"

    # `sbatch --wrap` without bash: the command line of cmd.exe
    if kind == "bash" and not bash and job.get("wrapped"):
        kind, text = "cmd", _drop_first_line(text)

    if kind == "bash":
        if not bash:
            raise LaunchError(
                "this job is a shell script and there is no bash: install Git for Windows "
                "(https://gitforwindows.org), or set BUJANG_FAKE_SLURM_BASH to a bash.exe"
            )
        # bash wants LF; a script saved by a Windows editor has CRLF
        return Plan(".sh", text.replace("\r\n", "\n"), "", "argv", [bash, *extra, "{script/}", *args])
    if kind == "python":
        exe = _no_store_alias(which(_name(program) if program else "python")) or _no_store_alias(which("python"))
        return Plan(".py", text, "", "argv", [exe or python or console_python(), *extra, "{script}", *args])
    if kind in POWERSHELL_NAMES:
        exe = which(kind) or which("pwsh") or which("powershell")
        if not exe:
            raise LaunchError(f"this job is a PowerShell script ({kind}) and there is no PowerShell in PATH")
        options = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
        return Plan(".ps1", text, "", "argv", [exe, *options, "{script}", *args])
    if kind == "cmd":
        if text.startswith("#!"):
            text = _drop_first_line(text)
        comspec = comspec or os.environ.get("ComSpec") or "cmd.exe"
        # /s: cmd.exe drops the outer quotes and keeps the rest of the line as it is
        line = subprocess.list2cmdline(["{script}", *args])
        return Plan(".cmd", text, "\r\n", "cmdline", [f'"{comspec}" /d /s /c "{line}"'])

    # any other interpreter: as named when it exists here, else found by its name in PATH
    exe = program if program and os.path.isabs(program) and os.path.isfile(program) else which(kind)
    if not exe:
        raise LaunchError(f"the interpreter of this job ({program or kind}) is not in PATH")
    suffix = os.path.splitext(job.get("script_path") or "")[1]
    return Plan(suffix, text, "", "argv", [exe, *extra, "{script}", *args])


def fill(words: list[str], script: str) -> list[str]:
    """{script} -> the spool script; {script/} -> the same with forward slashes (for bash)"""
    posix = script.replace("\\", "/")
    return [w.replace("{script/}", posix).replace("{script}", script) for w in words]


def write_script(p: Plan, base: str) -> str:
    script = base + p.suffix
    text = p.text.replace("\r\n", "\n").replace("\n", "\r\n") if p.newline == "\r\n" else p.text
    # newline="": no \n -> \r\n of Windows text files (bash would see the \r)
    with open(script, "w", newline="") as fp:
        fp.write(text)
    return script


#
# The Windows API (ctypes, loaded on first use)
#
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_ERROR_ACCESS_DENIED = 5
_WAIT_TIMEOUT = 0x102
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_CREATE_NO_WINDOW = 0x08000000
_EPOCH_AS_FILETIME = 116444736000000000
# a pid seen this long after the start of its job is another process: Windows reuses pids quickly
PID_REUSE_SLACK = 120.0


def process_info(pid) -> tuple[bool, float | None]:
    """(it runs, its creation time as a unix time) of `pid`"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE, False, int(pid))
    if not handle:
        # access denied: it exists (another user's); anything else: no such process
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED, None
    try:
        running = kernel32.WaitForSingleObject(handle, 0) == _WAIT_TIMEOUT
        times = [wintypes.FILETIME() for _ in range(4)]
        created = None
        if kernel32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            created = (ticks - _EPOCH_AS_FILETIME) / 1e7
        return running, created
    finally:
        kernel32.CloseHandle(handle)


def process_running(pid) -> bool:
    return bool(pid) and process_info(pid)[0]


class WindowsExecutor(Executor):
    name = "windows"

    def __init__(self):
        # out of the job object of the server, until Windows refuses it once
        self._breakaway = True

    def launch(self, job, base, rc_file, stop_file, *, env, stdout, stderr):
        env = dict(env)
        p = plan(job, env, bash=find_bash(env), python=console_python())
        script = write_script(p, base)
        if p.command and p.command[0].lower().endswith("bash.exe"):
            # Git Bash: stay in the job's folder (its /etc/profile goes to $HOME otherwise)
            env.setdefault("CHERE_INVOKING", "1")
        command = [console_python(), "-I", RUNNER, rc_file, stop_file, p.mode, *fill(p.command, script)]
        return self._start(command, cwd=job["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)

    def _start(self, command, **options) -> subprocess.Popen:
        """The runner: no window, out of the job object of the service when allowed"""
        if self._breakaway:
            try:
                return subprocess.Popen(
                    command, creationflags=_CREATE_NO_WINDOW | _CREATE_BREAKAWAY_FROM_JOB, **options
                )
            except PermissionError:
                self._breakaway = False
                log.warning("fakeslurm: the jobs cannot leave the job object of this server: they stop when it stops")
        return subprocess.Popen(command, creationflags=_CREATE_NO_WINDOW, **options)

    def alive(self, pid, since=None):
        if not pid:
            return False
        running, created = process_info(pid)
        if running and since is not None and created is not None and created > since + PID_REUSE_SLACK:
            return False
        return running

    def kill(self, pid, stop_file, grace=5.0):
        try:
            with open(stop_file, "w"):
                pass
        except OSError:
            pass
        # the runner looks for the stop file four times a second
        end = time.time() + grace + 0.5
        while time.time() < end:
            if not self.alive(pid):
                return
            time.sleep(0.1)
        self._force_kill(pid)

    def _force_kill(self, pid):
        """The runner and every process under it"""
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True)
