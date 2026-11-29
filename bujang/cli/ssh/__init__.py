"""`bujang ssh`: the ssh entries of the plugins in ~/.ssh/config, and a connectivity check.

    bujang ssh show    [--plugin mila] [--set NAME=value]
    bujang ssh install [--plugin mila ...] [--set MILA_USER=me ...] [--file ~/.ssh/config]
                       [--dedupe] [--no-backup] [--dry-run]
    bujang ssh remove  [--plugin mila ...] [--file ...] [--no-backup] [--dry-run]
    bujang ssh test    [CLUSTER ...] [--plugin mila] [--timeout 15] [--json] [--file ssh_config]

Each subcommand lives in its own module of this package (show.py, install.py, remove.py,
test.py); the helpers they share are in common.py.
"""

from __future__ import annotations

import sys

from argklass.command import ParentCommand


class Ssh(ParentCommand):
    """The ssh entries of the plugins in ~/.ssh/config (show, install, remove) and a connectivity test."""

    name: str = "ssh"

    @staticmethod
    def module():
        import bujang.cli.ssh

        return bujang.cli.ssh

    @classmethod
    def execute(cls, args):
        if vars(args).get(cls.command_field()) is None:
            print("usage: bujang ssh {show,install,remove,test} ...", file=sys.stderr)
            return 1
        return super().execute(args)


COMMANDS = Ssh
