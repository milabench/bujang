"""`bujang ssh remove`: delete the plugin blocks from the ssh config (undo install)."""

from __future__ import annotations

import sys
from dataclasses import dataclass

from argklass.arguments import argument
from argklass.command import Command

from ... import sshconfig as sc
from . import common


class Remove(Command):
    """Remove the plugin blocks from the ssh config"""

    name: str = "remove"

    @dataclass
    class Arguments:
        plugin: list[str] = argument(action="append", default=[])  # plugin name, repeatable (all of them)
        file: str = "~/.ssh/config"  # ssh config to edit
        no_backup: bool = False  # do not copy the file first
        dry_run: bool = False  # print the diff, write nothing

    @staticmethod
    @common.reports_errors
    def execute(args, out=None) -> int:
        out = out or sys.stdout
        path = sc.resolve_path(args.file)
        plan = sc.plan_remove(sc.read_config(path), args.plugin or None)
        if not plan.messages:
            print(f"{path}: no bujang block to remove", file=out)
            return 0
        return common.write(path, plan, args.no_backup, args.dry_run, out)


COMMANDS = Remove
