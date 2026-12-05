"""`bujang service serve`: `bujang serve` as a systemd user service (bujang.service)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass

from argklass.arguments import argument
from argklass.command import Command

from . import common


class Serve(Command):
    """`bujang serve` as a user service (systemd on Linux, launchd on macOS)"""

    name: str = "serve"

    @dataclass
    class Arguments:
        name: str = "bujang"  # the unit name
        env: list[str] = argument(action="append", default=[])  # more environment, KEY=VALUE, repeatable
        no_start: bool = False  # write the unit, do not enable / start it
        print: bool = False  # print the unit and change nothing
        uninstall: bool = False  # stop, disable and remove the unit
        host: str = "127.0.0.1"  # interface to listen on
        port: int = 8765  # port
        config: list[str] = argument(action="append", default=[])  # YAML file or config directory, repeatable
        plugins: str = None  # comma separated plugins to load (all)
        log_level: str = "info"  # uvicorn log level
        no_mcp: bool = False  # do not serve the MCP endpoint at /mcp
        fake_slurm: bool = False  # also serve the fake slurm API at /api/fakeslurm

    @staticmethod
    def execute(opts) -> int:
        if opts.uninstall:
            return common.uninstall(opts.name)

        from ..serve import warn_if_not_local

        warn_if_not_local(opts.host, fake_slurm=opts.fake_slurm)

        command = [*common.bujang_command(), "serve", "--host", opts.host, "--port", str(opts.port)]
        command += ["--log-level", opts.log_level]
        for config in opts.config:
            command += ["--config", os.path.abspath(os.path.expanduser(config))]
        if opts.plugins is not None:
            command += ["--plugins", opts.plugins]
        if opts.no_mcp:
            command.append("--no-mcp")
        if opts.fake_slurm:
            command.append("--fake-slurm")

        url = common._local_url(opts.host, opts.port)
        text = common.render(opts.name, f"bujang server on {url}", command, common.captured_env(opts.env))
        if opts.print:
            print(text)
            return 0
        returncode = common.install(opts.name, text, start=not opts.no_start)
        if returncode == 0:
            print(f"[service] bujang on {url}", file=sys.stderr)
        return returncode


COMMANDS = Serve
