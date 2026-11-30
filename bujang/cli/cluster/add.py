"""`bujang cluster add`: write ~/.config/bujang/cluster-<name>.yaml, then test the connection."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from argklass.arguments import add_arguments, argument
from argklass.command import Command, newparser

from . import common


class Add(Command):
    """Add a cluster: ~/.config/bujang/cluster-<name>.yaml, then a connection test"""

    name: str = "add"

    @dataclass
    class Arguments:
        ssh: str = None  # host alias in ~/.ssh/config, `local`: this machine (default: the name)
        remote_folder: str = None  # job folders on the cluster (default: the workdir setting)
        proxy: bool = False  # compute nodes reach the internet through the login node
        login_host: str = None  # hostname the compute nodes ssh back to (default: $SLURM_SUBMIT_HOST)
        login: str = None  # public login hostname, shown only
        profile: list[str] = argument(action="append", default=[])  # NAME='--sbatch --args', repeatable
        scripts: list[str] = argument(action="append", default=[])  # folder of its scripts / pipelines, repeatable
        fake_slurm: bool = False  # a machine running the fake slurm of bujang (no slurm)
        setup: bool = False  # with --fake-slurm: install the fake slurm service on the machine
        remote_bujang: str = "bujang"  # with --setup: the bujang command on the machine
        force: bool = False  # replace cluster-<name>.yaml
        no_test: bool = False  # do not test the connection
        print: bool = False  # print the file and change nothing

    @classmethod
    def arguments(cls, subparsers):
        parser = newparser(subparsers, cls)
        parser.add_argument("cluster", help="the cluster name")
        add_arguments(parser, cls.Arguments)
        cls.set_parser_description(parser)

    @staticmethod
    def execute(opts) -> int:
        if opts.setup and not opts.fake_slurm:
            print("bujang cluster add: --setup goes with --fake-slurm", file=sys.stderr)
            return 2
        name = opts.cluster
        spec = common.build_spec(name, opts)
        text = common.render(name, spec, opts.fake_slurm)
        if opts.print:
            print(text, end="")
            return 0

        path = common.cluster_file(name)
        if os.path.exists(path) and not opts.force:
            print(f"bujang cluster: {path} exists (--force to replace it)", file=sys.stderr)
            return 1
        others = {s["name"] for s in common._sources().get(name, []) if s.get("path") != path}
        if others:
            print(f"[cluster] {name} is also defined by {', '.join(sorted(others))}: this file overrides it, per key")

        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(text)
        print(f"[cluster] wrote {path}")

        if opts.setup and common.setup_fake_slurm(spec["ssh"], opts.remote_bujang) != 0:
            return 1
        if not opts.no_test and not common.test_cluster(name, spec, opts.fake_slurm):
            return 1
        print("[cluster] restart `bujang serve` (or the service) to see it")
        return 0


COMMANDS = Add
