"""`bujang cluster remove`: delete the file of a cluster added by `bujang cluster add`."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from argklass.arguments import add_arguments
from argklass.command import Command, newparser

from . import common


class Remove(Command):
    """Remove a cluster added by `bujang cluster add`"""

    name: str = "remove"

    @dataclass
    class Arguments:
        pass

    @classmethod
    def arguments(cls, subparsers):
        parser = newparser(subparsers, cls)
        parser.add_argument("cluster", help="the cluster name")
        add_arguments(parser, cls.Arguments)
        cls.set_parser_description(parser)

    @staticmethod
    def execute(opts) -> int:
        path = common.cluster_file(opts.cluster)
        if not os.path.exists(path):
            where = ", ".join(s.get("path") or s["name"] for s in common._sources().get(opts.cluster, []))
            hint = f": it comes from {where}" if where else ""
            print(f"bujang cluster: no {path}{hint}", file=sys.stderr)
            return 1
        os.unlink(path)
        print(f"[cluster] removed {path}")
        return 0


COMMANDS = Remove
