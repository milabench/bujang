"""`bujang ssh show`: print the rendered ssh config block of each plugin."""

from __future__ import annotations

import sys
from dataclasses import dataclass

from argklass.arguments import argument
from argklass.command import Command

from ... import sshconfig as sc
from . import common


class Show(Command):
    """Print the rendered block of each plugin (what install would write)"""

    name: str = "show"

    @dataclass
    class Arguments:
        plugin: list[str] = argument(action="append", default=[])  # plugin name, repeatable (all of them)
        file: str = "~/.ssh/config"  # ssh config whose remembered values are reused
        set: list[str] = argument(action="append", default=[], metavar="NAME=value")  # placeholder value

    @staticmethod
    @common.reports_errors
    def execute(args, out=None) -> int:
        out = out or sys.stdout
        old = sc.read_config(sc.resolve_path(args.file))
        given = common.values(args.set)
        for plugin in common.plugins(args.plugin):
            text = common.read_text(plugin.ssh_config)
            remembered = next((b.values for b in sc.installed(old) if b.name == plugin.name), {})
            merged = {**remembered, **given}
            missing = [p for p in sc.placeholders(text) if p not in merged]
            if missing:
                print(f"# {plugin.name}: placeholders without a value: {', '.join(missing)}", file=sys.stderr)
                out.write(sc.render(text, merged))
            else:
                out.write(sc.make_block(plugin.name, plugin.version, text, merged))
        return 0


COMMANDS = Show
