"""Every ssh / scp / rsync of the command runner is non-interactive (BatchMode=yes): a background
ssh must never reach the passcode prompt of a cluster with two-factor authentication."""

from __future__ import annotations

import subprocess

from bujang.server import commands as C


def test_batch_args():
    assert C.batch_args(("ssh", "-O", "check", "h")) == ("ssh", "-o", "BatchMode=yes", "-O", "check", "h")
    assert C.batch_args(("scp", "a", "h:b")) == ("scp", "-o", "BatchMode=yes", "a", "h:b")
    assert C.batch_args(("rsync", "-az", "h:a", "b")) == ("rsync", "-e", "ssh -o BatchMode=yes", "-az", "h:a", "b")
    # the command already says how ssh runs
    assert C.batch_args(("ssh", "-o", "BatchMode=no", "h")) == ("ssh", "-o", "BatchMode=no", "h")
    assert C.batch_args(("rsync", "-e", "ssh -p 2", "a", "b")) == ("rsync", "-e", "ssh -p 2", "a", "b")
    assert C.batch_args(("git", "status")) == ("git", "status")


def test_runner_uses_batchmode(monkeypatch):
    seen = []

    def run(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(C.subprocess, "run", run)
    runner = C.CommandRunner()
    runner.remote("mila", "'squeue'")
    runner.local("rsync", "-az", "mila:a/", "b")
    assert seen[0].startswith("ssh -o BatchMode=yes mila ")
    assert seen[1][:3] == ("rsync", "-e", "ssh -o BatchMode=yes")
