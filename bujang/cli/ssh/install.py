"""`bujang ssh install`: add or update the plugin blocks in the ssh config.

The block of each plugin goes between anchors (replaced in place when it is already there).
The file is backed up first (<file>.bujang-<date>.bak) and the diff printed.
See bujang.sshconfig for the format.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from argklass.arguments import argument
from argklass.command import Command

from ... import sshconfig as sc
from . import common


class Install(Command):
    """Add or update the plugin blocks in the ssh config"""

    name: str = "install"

    @dataclass
    class Arguments:
        plugin: list[str] = argument(action="append", default=[])  # plugin name, repeatable (all of them)
        file: str = "~/.ssh/config"  # ssh config to edit
        set: list[str] = argument(action="append", default=[], metavar="NAME=value")  # placeholder value
        dedupe: bool = False  # remove the Host entries the blocks redefine
        no_backup: bool = False  # do not copy the file first
        dry_run: bool = False  # print the diff, write nothing

    @staticmethod
    @common.reports_errors
    def execute(args, out=None, interactive: bool | None = None) -> int:
        out = out or sys.stdout
        path = sc.resolve_path(args.file)
        plugins = common.plugins(args.plugin)
        if not plugins:
            raise sc.SshConfigError("no installed plugin ships an ssh config")
        if interactive is None:
            interactive = sys.stdin.isatty()

        given = common.values(args.set)
        text = old = sc.read_config(path)
        aliases, messages, warnings = [], [], []
        for plugin in plugins:
            content = common.read_text(plugin.ssh_config)
            merged = common.ask(plugin.name, plugin.name, content, given, text, interactive)
            plan = sc.plan_install(text, plugin.name, plugin.version, content, merged, dedupe=args.dedupe)
            messages += plan.messages
            warnings += plan.warnings
            aliases += plan.aliases
            text = plan.new

        final = sc.Plan(old=old, new=text, messages=messages, warnings=warnings, aliases=aliases)
        rc = common.write(path, final, args.no_backup, args.dry_run, out)
        if rc == 0 and final.changed and not args.dry_run:
            failures = sc.check_aliases(path, aliases)
            for failure in failures:
                print(f"warning: ssh -G {failure}", file=sys.stderr)
            if not failures and aliases:
                print(f"ssh -G parses every alias: {' '.join(aliases)}", file=out)
        return rc


COMMANDS = Install
