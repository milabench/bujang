"""bujang.server.fakeslurm_exec.windows: the Windows executor of the fake slurm.

The plan (which interpreter runs a script) and the runner run on every OS. The executor too, off
Windows, as OnPosix: the Windows executor with its three process calls (_start, alive, _force_kill)
done the POSIX way. The tests marked `windows` need Windows."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import time

import pytest

from bujang import fakeslurm_shim
from bujang.server import fakeslurm as F
from bujang.server.fakeslurm_exec import LaunchError, posix, windows_runner
from bujang.server.fakeslurm_exec import windows as X

windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")


def _job(text, script_path=None, args=(), wrapped=False):
    return {"script_text": text, "script_path": script_path, "args": list(args), "wrapped": wrapped}


def _which(found):
    return lambda name: found.get(name)


#
# the plan: which interpreter, which file, which command
#
@pytest.mark.parametrize(
    "line,expected",
    [
        ("#!/bin/bash", ("/bin/bash", [])),
        ("#!/bin/bash -l", ("/bin/bash", ["-l"])),
        ("#!/usr/bin/env python3", ("python3", [])),
        ("#!/usr/bin/env -S python3 -u", ("python3", ["-u"])),
        ("#!C:\\Python312\\python.exe", ("C:\\Python312\\python.exe", [])),
        ("echo hi", None),
        ("#!", None),
    ],
)
def test_shebang(line, expected):
    assert X.shebang(f"{line}\r\necho\n") == expected


def test_plan_bash():
    p = X.plan(_job("#!/bin/bash\r\necho hi\r\n", args=["a b"]), {}, bash="C:\\Git\\bin\\bash.exe")
    assert p.suffix == ".sh" and p.mode == "argv"
    # LF for bash, the script with forward slashes
    assert p.text == "#!/bin/bash\necho hi\n"
    assert p.command == ["C:\\Git\\bin\\bash.exe", "{script/}", "a b"]
    assert X.fill(p.command, "C:\\spool\\1.sh")[1] == "C:/spool/1.sh"


def test_plan_without_bash():
    with pytest.raises(LaunchError, match="Git for Windows"):
        X.plan(_job("#!/bin/bash\necho hi\n"), {}, bash=None)
    # --wrap: cmd.exe runs the command line
    p = X.plan(_job("#!/bin/bash\npython train.py\n", wrapped=True), {}, bash=None, comspec="C:\\cmd.exe")
    assert p.suffix == ".cmd" and p.mode == "cmdline" and p.newline == "\r\n"
    assert p.text == "python train.py\n"
    assert p.command == ['"C:\\cmd.exe" /d /s /c "{script}"']


def test_plan_python_powershell_cmd():
    found = {"python3": None, "python": "C:\\venv\\python.exe", "pwsh": "C:\\pwsh.exe"}
    p = X.plan(_job("#!/usr/bin/env python3\nprint(1)\n", args=["--x"]), {}, which=_which(found))
    assert (p.suffix, p.command) == (".py", ["C:\\venv\\python.exe", "{script}", "--x"])
    # the Store alias is no python: bujang's own then
    store = {"python": "C:\\Users\\u\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe"}
    p = X.plan(_job("print(1)\n", "C:\\w\\t.py"), {}, which=_which(store), python="C:\\bujang\\python.exe")
    assert p.command[0] == "C:\\bujang\\python.exe"

    p = X.plan(_job("Write-Output 1\n", "C:\\w\\job.ps1"), {}, which=_which(found))
    assert p.suffix == ".ps1" and p.command[0] == "C:\\pwsh.exe" and "-File" in p.command

    p = X.plan(_job("@echo off\necho %1\n", "C:\\w\\job.bat", args=["a b", "c"]), {}, comspec="cmd.exe")
    assert p.suffix == ".cmd" and p.command == ['"cmd.exe" /d /s /c "{script} "a b" c"']
    # a #!cmd first line is not for cmd.exe
    assert X.plan(_job("#!cmd\r\necho 1\r\n"), {}, comspec="cmd.exe").text == "echo 1\r\n"


def test_plan_other_interpreter():
    p = X.plan(_job("#!/usr/bin/env Rscript\ncat(1)\n", "job.R"), {}, which=_which({"rscript": "C:\\R\\Rscript.exe"}))
    assert p.command == ["C:\\R\\Rscript.exe", "{script}"] and p.suffix == ".R"
    with pytest.raises(LaunchError, match="not in PATH"):
        X.plan(_job("#!/usr/bin/env julia\n"), {}, which=_which({}))


def _executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_find_bash(tmp_path):
    system = tmp_path / "Windows"
    wsl = _executable(system / "System32" / "bash")
    env = {"PATH": os.path.dirname(wsl), "SystemRoot": str(system)}
    # the WSL launcher is no bash for a job
    assert X.find_bash(env) is None
    git_bash = _executable(tmp_path / "Programs" / "Git" / "bin" / "bash.exe")
    assert X.find_bash({**env, "ProgramFiles": str(tmp_path / "Programs")}) == git_bash
    assert X.find_bash({**env, "BUJANG_FAKE_SLURM_BASH": "D:\\msys64\\usr\\bin\\bash.exe"}).startswith("D:")


def test_console_python(tmp_path):
    pythonw = _executable(tmp_path / "pythonw.exe")
    assert X.console_python(pythonw) == pythonw
    python = _executable(tmp_path / "python.exe")
    assert X.console_python(pythonw) == python


#
# the runner
#
def test_runner_writes_the_exit_code(tmp_path):
    rc, stop = tmp_path / "1.rc", tmp_path / "1.stop"
    code = windows_runner.run(str(rc), str(stop), "argv", [sys.executable, "-c", "raise SystemExit(3)"])
    assert code == 3 and rc.read_text() == "3\n"


def test_runner_stops_the_job_politely(tmp_path):
    rc, stop = tmp_path / "1.rc", tmp_path / "1.stop"
    job = (
        "import signal, sys, time\n"
        "stop = signal.SIGBREAK if sys.platform == 'win32' else signal.SIGTERM\n"
        "signal.signal(stop, lambda *a: sys.exit(9))\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen([sys.executable, "-I", X.RUNNER, str(rc), str(stop), "argv", sys.executable, "-c", job])
    time.sleep(1.0)
    stop.write_text("")
    assert proc.wait(timeout=10) == 9
    # the job had its handler run: a checkpoint could have been saved
    assert rc.read_text() == "9\n"


#
# the executor, in a fake slurm
#
class OnPosix(X.WindowsExecutor):
    """Off Windows: the plan, the runner, the stop file; the processes the POSIX way"""

    def _start(self, command, **options):
        return subprocess.Popen(command, start_new_session=True, **options)

    def alive(self, pid, since=None):
        return posix.alive(pid)

    def _force_kill(self, pid):
        posix.kill(pid, grace=0)


def executor():
    return X.WindowsExecutor() if os.name == "nt" else OnPosix()


@pytest.fixture
def wfs(tmp_path, monkeypatch):
    monkeypatch.setenv("BUJANG_FAKE_SLURM_DB", str(tmp_path / "state" / "slurm.db"))
    monkeypatch.setattr(F, "POLL", 0.05)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    fake = F.FakeSlurm(executor=executor())
    fake.start()
    yield fake, work
    fake.stop()


def _submit(fs, *argv) -> int:
    return int(fs.sbatch(list(argv)).split()[-1])


def _wait(fs, job_id, states=F.FINAL, timeout=20.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        job = fs.load(job_id)
        if job and job["state"] in states and (states is not F.FINAL or job["exit_code"] is not None or not job["pid"]):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} still {fs.load(job_id)['state']}")


def test_python_job(wfs):
    fs, work = wfs
    (work / "train.py").write_text(
        "#!/usr/bin/env python3\nimport os, sys\nprint(os.environ['SLURM_JOB_ID'], sys.argv[1])\n"
    )
    job_id = _submit(fs, "train.py", "hello")
    job = _wait(fs, job_id)
    assert job["state"] == "COMPLETED" and job["exit_code"] == 0
    assert (work / f"slurm-{job_id}.out").read_text().split() == [str(job_id), "hello"]
    # the spool is clean: script, rc and stop files gone
    assert not [p for p in os.listdir(fs.spool) if p.startswith(f"{job_id}.")]


@pytest.mark.skipif(X.find_bash() is None, reason="needs bash")
def test_bash_job_and_exit_code(wfs):
    fs, work = wfs
    job_id = _submit(fs, "--wrap", "echo out; exit 4")
    job = _wait(fs, job_id)
    assert (job["state"], job["exit_code"], job["signal"]) == ("FAILED", 4, None)
    assert (work / f"slurm-{job_id}.out").read_text() == "out\n"


def test_launch_error_goes_to_the_output(wfs):
    fs, work = wfs
    (work / "job.jl").write_text("#!/usr/bin/env no-such-interpreter\n")
    job_id = _submit(fs, "job.jl")
    job = _wait(fs, job_id)
    assert job["state"] == "FAILED" and job["reason"] == "LaunchFailed"
    assert "no-such-interpreter" in (work / f"slurm-{job_id}.out").read_text()


def test_cancel_timeout_and_takeover(wfs):
    fs, work = wfs
    sleeper = "#!/usr/bin/env python3\nimport time\ntime.sleep(30)\n"
    (work / "sleep.py").write_text(sleeper)
    running = _submit(fs, "sleep.py")
    _wait(fs, running, {"RUNNING"})
    pid = fs.load(running)["pid"]
    fs.scancel([str(running)])
    assert _wait(fs, running)["state"] == "CANCELLED"
    end = time.time() + 10
    while fs.executor.alive(pid) and time.time() < end:
        time.sleep(0.1)
    assert not fs.executor.alive(pid)

    slow = _submit(fs, "--time=0:1", "sleep.py")
    assert _wait(fs, slow, timeout=15)["state"] == "TIMEOUT"

    # a new server finds the exit code of a job it did not start in the rc file of the runner
    (work / "short.py").write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(1)\nraise SystemExit(5)\n")
    short = _submit(fs, "short.py")
    _wait(fs, short, {"RUNNING"})
    fs.stop()
    fs._procs.clear()
    other = F.FakeSlurm(executor=executor())
    other.start()
    try:
        job = _wait(other, short, timeout=10)
        assert (job["state"], job["exit_code"]) == ("FAILED", 5)
    finally:
        other.stop()


#
# Windows only
#
@windows
def test_cmd_and_powershell_jobs(wfs):
    fs, work = wfs
    (work / "job.cmd").write_text("@echo off\necho cmd %1\nexit /b 2\n")
    cmd = _submit(fs, "job.cmd", "a b")
    job = _wait(fs, cmd)
    assert job["exit_code"] == 2 and (work / f"slurm-{cmd}.out").read_text().strip() == 'cmd "a b"'
    if shutil.which("pwsh") or shutil.which("powershell"):
        (work / "job.ps1").write_text('Write-Output "ps $($args[0])"\nexit 3\n')
        ps = _submit(fs, "job.ps1", "x")
        job = _wait(fs, ps)
        assert job["exit_code"] == 3 and (work / f"slurm-{ps}.out").read_text().strip() == "ps x"


@windows
def test_kill_takes_the_tree(wfs):
    fs, work = wfs
    # a job that ignores Ctrl-Break, with a child: taskkill /T /F after the grace period
    (work / "stubborn.py").write_text(
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGBREAK, signal.SIG_IGN)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(child.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    job_id = _submit(fs, "stubborn.py")
    _wait(fs, job_id, {"RUNNING"})
    out = work / f"slurm-{job_id}.out"
    end = time.time() + 10
    while not out.read_text().strip() and time.time() < end:
        time.sleep(0.1)
    child = int(out.read_text().split()[0])
    fs.scancel([str(job_id)])
    assert _wait(fs, job_id, timeout=20)["state"] == "CANCELLED"
    end = time.time() + 10
    while X.process_running(child) and time.time() < end:
        time.sleep(0.2)
    assert not X.process_running(child)


@windows
def test_cmd_shims(tmp_path):
    folder = fakeslurm_shim.write_shims(str(tmp_path / "bin"), "http://127.0.0.1:1/api/fakeslurm")
    text = (tmp_path / "bin" / "sbatch.cmd").read_bytes()
    assert b"\r\n" in text and b"-I" in text
    result = subprocess.run(["sbatch.cmd", "--wrap", "true"], cwd=folder, capture_output=True, text=True, shell=True)
    assert result.returncode == 1 and "not reachable" in result.stderr
