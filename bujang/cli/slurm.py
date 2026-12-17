"""`bujang slurm`: the fake slurm of the `local` clusters, for tests and local runs.

    bujang slurm serve --port 8001 --shims ~/bin/fakeslurm   # the fake slurm server alone, and its shims
    bujang slurm sbatch --wrap 'echo hi'        # sbatch, squeue, sacct, scontrol, scancel, sinfo
    bujang slurm squeue
    bujang slurm shims ~/bin/fakeslurm --url http://127.0.0.1:8765/api/fakeslurm

The fake slurm is a server (bujang.server.fakeslurm): `bujang serve` serves it next to the bujang
API, `bujang slurm serve` alone; it keeps its jobs in its own SQLite file (<local cache>/fakeslurm.db
for bujang, $BUJANG_FAKE_SLURM_DB or ~/.local/share/bujang/fakeslurm.db alone) and runs them. The
commands, here and in the shims (sbatch, squeue, ... scripts to put first in PATH), only send their
command line to it: $BUJANG_FAKE_SLURM_URL, or --url (default http://127.0.0.1:8765/api/fakeslurm).
"""

from __future__ import annotations

import argparse
import sys

from argklass.command import Command, newparser


class Slurm(Command):
    """The fake slurm running the jobs on this machine: its server, its commands (sbatch, squeue, ...)"""

    name: str = "slurm"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Slurm)
        parser.add_argument("slurm_command", help="sbatch, squeue, sacct, scontrol, scancel, sinfo, shims or serve")
        parser.add_argument("slurm_args", nargs=argparse.REMAINDER, help="the arguments of the command")

    @staticmethod
    def execute(args):
        from .. import fakeslurm_shim

        if args.slurm_command == "serve":
            return serve(args.slurm_args)
        if args.slurm_command == "shims":
            shims = argparse.ArgumentParser(prog="bujang slurm shims")
            shims.add_argument("folder", help="where to write sbatch, squeue, ...")
            shims.add_argument(
                "--url", default=None, help="the fake slurm API they call when $BUJANG_FAKE_SLURM_URL is not set"
            )
            opts = shims.parse_args(args.slurm_args)
            _print_shims(fakeslurm_shim.write_shims(opts.folder, opts.url))
            return 0
        if args.slurm_command not in fakeslurm_shim.COMMANDS:
            print(f"bujang slurm: unknown command {args.slurm_command}", file=sys.stderr)
            return 2
        return fakeslurm_shim.call(args.slurm_command, args.slurm_args)


def _print_shims(folder):
    from .. import fakeslurm_shim

    commands = ", ".join(fakeslurm_shim.COMMANDS)
    print(f"[slurm] {commands} in {folder}: export PATH={folder}:$PATH", file=sys.stderr)


def serve(argv: list[str]) -> int:
    """`bujang slurm serve`: the fake slurm server alone (what `bujang serve` mounts at /api/fakeslurm)"""
    from .. import fakeslurm_shim
    from ..server.fakeslurm_api import PREFIX

    parser = argparse.ArgumentParser(prog="bujang slurm serve", description=serve.__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="interface to listen on (127.0.0.1)")
    parser.add_argument("--port", type=int, default=8001, help="port (8001)")
    parser.add_argument("--db", default=None, help="the jobs database (default: $BUJANG_FAKE_SLURM_DB)")
    parser.add_argument("--shims", default=None, help="also write sbatch, squeue, ... calling this server here")
    parser.add_argument(
        "--max-running",
        type=int,
        default=None,
        help="jobs running at a time, 0: no limit ($BUJANG_FAKE_SLURM_MAX_RUNNING, 1)",
    )
    parser.add_argument(
        "--idle-command",
        default=None,
        help=(
            "run while there is no job, stopped before one starts, e.g. a vLLM server ($BUJANG_FAKE_SLURM_IDLE_COMMAND)"
        ),
    )
    parser.add_argument(
        "--idle-delay",
        type=float,
        default=None,
        help="seconds without a job before it starts ($BUJANG_FAKE_SLURM_IDLE_DELAY, 60)",
    )
    parser.add_argument(
        "--idle-grace",
        type=float,
        default=None,
        help="seconds between its SIGTERM and SIGKILL ($BUJANG_FAKE_SLURM_IDLE_GRACE, 60)",
    )
    parser.add_argument("--log-level", default="info")
    opts = parser.parse_args(argv)

    import uvicorn

    from ..server.fakeslurm_api import create_app
    from .serve import warn_if_not_local

    warn_if_not_local(opts.host, api=False, fake_slurm=True)

    app = create_app(
        opts.db,
        max_running=opts.max_running,
        idle_command=opts.idle_command,
        idle_delay=opts.idle_delay,
        idle_grace=opts.idle_grace,
    )
    slurm = app.state.fake_slurm.slurm
    limit = slurm.max_running or "no limit"
    print(
        f"[slurm] jobs at a time: {limit}; idle command: {slurm.idle.command if slurm.idle else '-'}", file=sys.stderr
    )
    url = f"http://{'127.0.0.1' if opts.host in ('0.0.0.0', '::') else opts.host}:{opts.port}{PREFIX}"
    print(f"[slurm] fake slurm on {url}  (jobs in {app.state.fake_slurm.database})", file=sys.stderr)
    if opts.shims:
        _print_shims(fakeslurm_shim.write_shims(opts.shims, url))
    else:
        print(f"[slurm] commands: export BUJANG_FAKE_SLURM_URL={url}", file=sys.stderr)
    uvicorn.run(app, host=opts.host, port=opts.port, log_level=opts.log_level)
    return 0


COMMANDS = [Slurm]
