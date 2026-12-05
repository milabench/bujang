"""`bujang` command line: argklass commands listed in the COMMANDS of the cli modules."""

from __future__ import annotations

import argparse
import sys

from argklass.argformat import HelpAction, HelpActionException
from argklass.command import ParentCommand


def discover_commands() -> dict:
    from .cleanup import COMMANDS as cleanup
    from .cluster import COMMANDS as cluster
    from .dev import COMMANDS as dev
    from .init import COMMANDS as init
    from .migrate import COMMANDS as migrate
    from .organize import COMMANDS as organize
    from .secret import COMMANDS as secret
    from .serve import COMMANDS as serve
    from .service import COMMANDS as service
    from .slurm import COMMANDS as slurm
    from .ssh import COMMANDS as ssh
    from .wait import COMMANDS as wait

    commands = {}
    for group in (init, cluster, serve, service, dev, ssh, secret, cleanup, organize, slurm, wait, migrate):
        for cls in group if isinstance(group, list) else [group]:
            commands[cls.name] = cls()
    return commands


def build_parser(commands):
    parser = argparse.ArgumentParser(add_help=False, description="Slurm job management over SSH")
    parser.add_argument("-h", "--help", action=HelpAction, help="show this help message and exit")

    subparsers = parser.add_subparsers(dest="command")

    ParentCommand.dispatch = dict()
    for command in commands.values():
        command.arguments(subparsers)

    return parser


def main(argv=None):
    """Entry point for the command line interface."""
    commands = discover_commands()

    try:
        parser = build_parser(commands)
        parsed_args = parser.parse_args(argv)
    except HelpActionException:
        return 0

    command = commands.get(parsed_args.command)
    if command is None:
        parser.print_help()
        return 1

    returncode = command.execute(parsed_args)
    return returncode if returncode is not None else 0


def main_force(argv=None):
    sys.exit(main(argv))


if __name__ == "__main__":
    main_force()
