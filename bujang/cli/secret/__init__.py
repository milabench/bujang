"""`bujang secret`: the secrets scripts use as {{ secrets.NAME }}.

Each subcommand lives in its own module of this package (add.py).
"""

from __future__ import annotations

import sys

from argklass.command import ParentCommand


class Secret(ParentCommand):
    """Secrets of the job scripts ({{ secrets.NAME }}), kept on this machine"""

    name: str = "secret"

    @staticmethod
    def module():
        import bujang.cli.secret

        return bujang.cli.secret

    @classmethod
    def execute(cls, args):
        if vars(args).get(cls.command_field()) is None:
            print("usage: bujang secret {add} ...", file=sys.stderr)
            return 1
        return super().execute(args)


COMMANDS = Secret
