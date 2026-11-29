"""`bujang init`: pick the job folder (where bujang keeps the jobs on this machine).

Writes `local_cache` (and `workdir` when given) to ~/.config/bujang/config.yaml, the user file
every bujang command and server reads, and creates the folder.

    bujang init                                  # asks, the default is the current folder
    bujang init --job-folder ~/research/jobs     # no question
    bujang init --workdir scratch/myproject      # remote folder of the clusters without remote_folder
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

import yaml
from argklass.command import Command

from ..config import default_local_cache
from .settings import resolve_config, user_file


def _ask(question: str, default: str) -> str:
    answer = input(f"{question} [{default}]: ").strip()
    return answer or default


def _contents(path: str) -> list[str]:
    try:
        return [n for n in os.listdir(path) if not n.startswith(".")]
    except OSError:
        return []


def _write_settings(path: str, settings: dict) -> dict:
    """Set `settings` in the YAML file `path`, keeping its other keys; returns the old values"""
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fp:
            data = yaml.safe_load(fp) or {}
        if not isinstance(data, dict):
            raise ValueError(f"{path}: not a YAML mapping")
    old = {key: data.get(key) for key in settings}
    data.update(settings)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        fp.write("# bujang user settings (written by `bujang init`, edit freely)\n")
        yaml.safe_dump(data, fp, sort_keys=False)
    os.replace(tmp, path)
    return old


class Init(Command):
    """Pick the job folder: where bujang keeps the jobs (logs, outputs, metadata) on this machine"""

    name: str = "init"

    @dataclass
    class Arguments:
        job_folder: str = None  # local folder of the jobs (asks when omitted)
        workdir: str = None  # remote folder of the jobs on the clusters that do not set remote_folder
        yes: bool = False  # do not ask: use the defaults for what is not given

    @staticmethod
    def execute(args, out=None, interactive: bool | None = None) -> int:
        out = out or sys.stdout
        if interactive is None:
            interactive = sys.stdin.isatty() and not args.yes

        current = resolve_config()
        path = user_file(current)
        if path is None:
            print("error: the user config dir is turned off (BUJANG_USER_CONFIG_DIR is empty)", file=sys.stderr)
            return 2

        default = current.local_cache if current.local_cache != default_local_cache() else os.getcwd()
        folder = args.job_folder
        if folder is None:
            folder = _ask("Job folder (jobs are synced there from the clusters)", default) if interactive else default
        folder = os.path.abspath(os.path.expanduser(folder))

        if os.path.exists(folder) and not os.path.isdir(folder):
            print(f"error: {folder} exists and is not a folder", file=sys.stderr)
            return 2

        settings = {"local_cache": folder}
        if args.workdir:
            settings["workdir"] = args.workdir

        before = os.path.abspath(os.path.expanduser(current.local_cache))
        if before != folder and _contents(before):
            print(
                f"note: the jobs already in {before} stay there: move them to {folder} to keep them in the UI",
                file=out,
            )

        os.makedirs(folder, exist_ok=True)
        old = _write_settings(path, settings)
        for key, value in settings.items():
            change = f" (was {old[key]})" if old.get(key) not in (None, value) else ""
            print(f"{key}: {value}{change}", file=out)
        print(f"wrote {path}", file=out)

        for key in settings:
            if os.environ.get(f"BUJANG_{key.upper()}"):
                print(f"warning: BUJANG_{key.upper()} is set and wins over {path}", file=sys.stderr)

        print(
            "next: `bujang ssh install` (ssh config), `bujang ssh test`, `bujang secret add NAME`, `bujang serve`",
            file=out,
        )
        return 0


COMMANDS = Init
