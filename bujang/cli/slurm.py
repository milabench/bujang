"""`bujang slurm`: the fake slurm of the `local` clusters (bujang.fakeslurm), for tests and local runs.

    bujang slurm sbatch --wrap 'echo hi'        # sbatch, squeue, sacct, scontrol, scancel, sinfo
    bujang slurm squeue
    bujang slurm shims ~/bin/fakeslurm          # sbatch, squeue, ... scripts to put first in PATH

The jobs are kept in the SQLite file $BUJANG_FAKE_SLURM_DB (default ~/.local/share/bujang/fakeslurm.db).
A `local` cluster of bujang (`ssh: local`) uses <local cache>/state.db.
"""

from __future__ import annotations

import argparse
import sys

from argklass.command import Command, newparser


class Slurm(Command):
    """A fake slurm running the jobs on this machine: sbatch, squeue, sacct, scontrol, scancel, sinfo"""

    name: str = "slurm"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Slurm)
        parser.add_argument("slurm_command", help="sbatch, squeue, sacct, scontrol, scancel, sinfo, or shims")
        parser.add_argument("slurm_args", nargs=argparse.REMAINDER, help="the arguments of the command")

    @staticmethod
    def execute(args):
        from .. import fakeslurm

        if args.slurm_command == "shims":
            shims = argparse.ArgumentParser(prog="bujang slurm shims")
            shims.add_argument("folder", help="where to write sbatch, squeue, ...")
            shims.add_argument("--state", default=None, help="database (default: $BUJANG_FAKE_SLURM_DB)")
            opts = shims.parse_args(args.slurm_args)
            folder = fakeslurm.write_shims(opts.folder, opts.state)
            print(f"[slurm] {', '.join(fakeslurm.COMMANDS)} in {folder}: export PATH={folder}:$PATH", file=sys.stderr)
            return 0
        return fakeslurm.main([args.slurm_command, *args.slurm_args])


COMMANDS = [Slurm]
