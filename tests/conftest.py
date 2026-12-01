"""Fixtures: a Bujang instance on temporary folders whose ssh / rsync / scp commands are faked."""

from __future__ import annotations

import json
import os
import re
import subprocess

import pytest

from bujang import Bujang, BujangConfig

SQUEUE = {
    "jobs": [
        {"job_id": 101, "name": "train", "comment": "jr_job_id=train_aaaa1111;x=1", "job_state": ["RUNNING"]},
        {"job_id": 102, "name": "other", "comment": None, "job_state": ["PENDING"]},
    ]
}
SACCT = {"jobs": [{"job_id": 101, "state": {"current": ["COMPLETED"]}, "comment": {"job": "jr_job_id=train_aaaa1111"}}]}
SCONTROL = {
    "jobs": [
        {"job_id": 101, "job_state": ["COMPLETED"], "batch_host": "cn-a001", "comment": "jr_job_id=train_aaaa1111"}
    ]
}


class FakeRunner:
    """Answers the remote commands from `rules` (regex -> stdout or result dict), runs the local
    file commands (mkdir, cp, cat) for real and pretends rsync / scp / git worked."""

    def __init__(self):
        self.calls = []
        self.uploads = []
        self.rules = [
            (r"squeue -u \$USER -j", json.dumps({"jobs": [SQUEUE["jobs"][0]]})),
            (r"squeue", json.dumps(SQUEUE)),
            (r"sacct", json.dumps(SACCT)),
            (r"scontrol show job", json.dumps(SCONTROL)),
            (r"sinfo", "up\n"),
            (r"scancel", ""),
            (r"prologue\.sh", "Submitted batch job 4242\n"),
            (r"meta/state", "RUNNING\n"),
            (r"tail -n 100", "last lines\n"),
            (r"stat -c", "100\n"),
            (r"'ls ", "job_a\njob_b\n"),
        ]

    def remote(self, host, command, timeout=5):
        self.calls.append(("remote", host, command))
        for pattern, answer in self.rules:
            if re.search(pattern, command):
                if isinstance(answer, dict):
                    return {"timed_out": False, **answer}
                return {"success": True, "stdout": answer, "stderr": "", "returncode": 0, "timed_out": False}
        return {"success": True, "stdout": "", "stderr": "", "returncode": 0, "timed_out": False}

    def local(self, *args, timeout=10):
        self.calls.append(("local",) + args)
        if args[0] in ("mkdir", "cp", "cat"):
            r = subprocess.run(args, capture_output=True, text=True)
            return {
                "success": r.returncode == 0,
                "stdout": r.stdout,
                "stderr": r.stderr,
                "returncode": r.returncode,
                "timed_out": False,
            }
        if args[0] == "scp":
            with open(args[1]) as fp:
                self.uploads.append((args[2], fp.read()))
        if args[0] == "rsync" and ":" in args[-1] and str(args[-2]).endswith("/") and os.path.isdir(args[-2]):
            # a folder pushed to a cluster (the job folder at submission): one upload per file
            src, dest = args[-2], args[-1].rstrip("/")
            for root, _, names in os.walk(src):
                for name in sorted(names):
                    path = os.path.join(root, name)
                    try:
                        with open(path) as fp:
                            text = fp.read()
                    except UnicodeDecodeError:
                        continue
                    self.uploads.append((f"{dest}/{os.path.relpath(path, src)}", text))
        return {"success": True, "stdout": "", "stderr": "", "returncode": 0, "timed_out": False}

    def shell(self, command, cwd=None):
        self.calls.append(("shell", command, cwd))


CLUSTERS = {
    "alpha": {
        "ssh": "alpha-login",
        "remote_folder": "~/scratch/bujang",
        "login": "alpha.example.org",
        "nodes": {
            "nodes": [
                {
                    "name": "gpu-node",
                    "gpu": [{"name": "H100", "ram": 80, "count": 4}],
                    "chunks": [{"name": "one-gpu", "slurm": ["--gpus-per-task=1", "--time 1:00:00"]}],
                }
            ]
        },
    },
    "beta": {"ssh": "beta-login", "remote_folder": "/scratch/bujang", "proxy": True},
}


def make_config(tmp_path, **kwargs) -> BujangConfig:
    scripts = tmp_path / "scripts"
    (scripts / "alpha" / "pipeline").mkdir(parents=True, exist_ok=True)
    (scripts / "alpha" / "run.sh").write_text("#!/bin/bash\n#SBATCH --time=1:00:00\necho run\n")
    (scripts / "alpha" / "pipeline" / "simple.json").write_text(
        json.dumps(
            {
                "type": "pipeline",
                "name": "simple",
                "definition": {"type": "job", "script": "run.sh", "profile": "one-gpu"},
            }
        )
    )
    (tmp_path / "secrets").mkdir(exist_ok=True)
    (tmp_path / "secrets" / ".secrets").write_text("TOKEN=abcdefgh\n")

    values = dict(
        local_cache=str(tmp_path / "cache"),
        clusters=CLUSTERS,
        cluster_scripts=str(scripts),
        slurm_profiles=str(tmp_path / "profiles.yaml"),
        secrets_dir=str(tmp_path / "secrets"),
        plugins=[],
        user_config_dir=None,
        runner=FakeRunner(),
        database_url=f"sqlite:///{tmp_path / 'db.sqlite'}",
        create_tables=True,
        book_keeping_interval=0,
        scheduled_jobs=False,
    )
    values.update(kwargs)
    return BujangConfig(**values)


def make_bujang(tmp_path, **kwargs) -> Bujang:
    bujang = Bujang(make_config(tmp_path, **kwargs))
    bujang.create_tables()
    # no wait between two sacct
    bujang._min_interval = 0
    return bujang


@pytest.fixture
def bujang(tmp_path):
    return make_bujang(tmp_path)


@pytest.fixture
def runner(bujang):
    return bujang.runner
