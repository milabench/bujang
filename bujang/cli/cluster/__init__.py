"""`bujang cluster`: add, list and remove clusters.

    bujang cluster add mycluster --ssh mycluster --remote-folder '~/scratch/bujang' \\
        --profile short-gpu='--gpus=1 --time=1:00:00'
    bujang cluster add box --ssh box --fake-slurm --setup   # a machine running the fake slurm
    bujang cluster list
    bujang cluster remove box

`add` writes ~/.config/bujang/cluster-<name>.yaml, one file per cluster (edit it freely; `add`
again with --force rewrites it), then tests the connection (--no-test: not).

--fake-slurm: a machine without slurm, running the fake slurm of bujang (`bujang service slurm`):
it looks exactly like a cluster (ssh, sbatch, squeue, ...) and its jobs run on it. --setup installs
that service and its sbatch, squeue, ... on the machine (bujang must be installed there).
"""

from __future__ import annotations

import sys

from argklass.command import ParentCommand


class Cluster(ParentCommand):
    """Add, list and remove clusters (~/.config/bujang/cluster-<name>.yaml)"""

    name: str = "cluster"

    @staticmethod
    def module():
        import bujang.cli.cluster

        return bujang.cli.cluster

    @classmethod
    def execute(cls, args):
        if vars(args).get(cls.command_field()) is None:
            print("usage: bujang cluster {add,list,remove} ...", file=sys.stderr)
            return 1
        return super().execute(args)


COMMANDS = Cluster
