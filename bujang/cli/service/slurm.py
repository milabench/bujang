"""`bujang service slurm`: the fake slurm server (`bujang slurm serve`) as a systemd user service
(bujang-fakeslurm.service), and its shims (sbatch, squeue, ...)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from argklass.arguments import add_arguments, argument
from argklass.command import Command, newparser

from . import common

# the startup file a non interactive `ssh host sbatch` reads: bash's ~/.bashrc, zsh's ~/.zshenv (macOS)
DEFAULT_RCFILE = "~/.zshenv" if sys.platform == "darwin" else "~/.bashrc"


class Slurm(Command):
    """The fake slurm server as a user service (systemd / launchd), and its shims (sbatch, squeue, ...)"""

    name: str = "slurm"

    @dataclass
    class Arguments:
        name: str = "bujang-fakeslurm"  # the unit name
        env: list[str] = argument(action="append", default=[])  # more environment, KEY=VALUE, repeatable
        no_start: bool = False  # write the unit, do not enable / start it
        print: bool = False  # print the unit and change nothing
        uninstall: bool = False  # stop, disable and remove the unit
        host: str = "127.0.0.1"  # interface to listen on
        port: int = 8001  # port
        db: str = None  # the jobs database (default: $BUJANG_FAKE_SLURM_DB)
        log_level: str = "info"  # uvicorn log level
        shims: str = None  # where to write sbatch, squeue, ... (default: ~/.cache/bujang/fakeslurm/bin)

    @classmethod
    def arguments(cls, subparsers):
        parser = newparser(subparsers, cls)
        add_arguments(parser, cls.Arguments)
        parser.add_argument(
            "--add-to-path",
            nargs="?",
            const=DEFAULT_RCFILE,
            default=None,
            metavar="RCFILE",
            help=f"put the shims first in PATH, at the top of this shell startup file ({DEFAULT_RCFILE})",
        )
        cls.set_parser_description(parser)

    @staticmethod
    def execute(opts) -> int:
        from ... import fakeslurm_shim
        from ...server.fakeslurm_api import PREFIX

        shims = os.path.abspath(os.path.expanduser(opts.shims or fakeslurm_shim.default_shims_folder()))
        rcfile = Path(os.path.expanduser(opts.add_to_path)) if opts.add_to_path else None

        if opts.uninstall:
            common.uninstall(opts.name)
            rcfile = rcfile or Path(os.path.expanduser(DEFAULT_RCFILE))
            if rcfile.exists():
                text = rcfile.read_text()
                cleaned = common.remove_block(text)
                if cleaned != text:
                    rcfile.write_text(cleaned)
                    print(f"[service] removed the shims from PATH in {rcfile}", file=sys.stderr)
            print(f"[service] the shims stay in {shims}: remove them by hand if you want", file=sys.stderr)
            return 0

        from ..serve import warn_if_not_local

        warn_if_not_local(opts.host, api=False, fake_slurm=True)

        url = f"{common._local_url(opts.host, opts.port)}{PREFIX}"
        command = [*common.bujang_command(), "slurm", "serve", "--host", opts.host, "--port", str(opts.port)]
        command += ["--log-level", opts.log_level, "--shims", shims]
        if opts.db:
            command += ["--db", os.path.abspath(os.path.expanduser(opts.db))]
        env = common.captured_env(opts.env, path_first=shims)
        # the jobs that call sbatch, squeue, ... reach this server
        env.setdefault("BUJANG_FAKE_SLURM_URL", url)

        text = common.render(opts.name, f"bujang fake slurm on {url}", command, env)
        if opts.print:
            print(text)
            return 0

        fakeslurm_shim.write_shims(shims, url)
        print(f"[service] {', '.join(fakeslurm_shim.COMMANDS)} in {shims}, calling {url}", file=sys.stderr)
        returncode = common.install(opts.name, text, start=not opts.no_start)
        if rcfile:
            common.add_to_path(rcfile, shims)
        elif shims not in os.environ.get("PATH", "").split(os.pathsep):
            print(f"[service] use the shims: export PATH={shims}:$PATH  (or --add-to-path)", file=sys.stderr)
        return returncode


COMMANDS = Slurm
