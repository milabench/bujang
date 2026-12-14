"""`bujang service`: run `bujang serve` or the fake slurm as a systemd user service.

    bujang service serve --port 8765 --fake-slurm      # ~/.config/systemd/user/bujang.service
    bujang service slurm --port 8001 --add-to-path     # bujang-fakeslurm.service + the shims in PATH
    bujang service serve --print                       # show the unit, change nothing
    bujang service slurm --uninstall                   # stop, disable and remove it (and the PATH line)
    bujang service update                              # upgrade bujang from PyPI, restart the running units
    bujang service rebuild                             # a source checkout: build its UI, restart the units
    bujang service auto-update                         # a daily timer running `bujang service update`
    bujang service status                              # versions and the state of the units

The unit runs the `bujang` of this environment with the PATH and the BUJANG_* variables of this
shell (not the secrets: give them with --env, or keep them in the secret store). It is enabled and
started at once (--no-start: only written). A user service stops when the user logs out, unless
lingering is on: `loginctl enable-linger $USER`.
"""

from __future__ import annotations

import sys

from argklass.command import ParentCommand


class Service(ParentCommand):
    """Install bujang as systemd user services, keep it up to date"""

    name: str = "service"

    @staticmethod
    def module():
        import bujang.cli.service

        return bujang.cli.service

    @classmethod
    def execute(cls, args):
        if vars(args).get(cls.command_field()) is None:
            print("usage: bujang service {serve,slurm,update,rebuild,auto-update,status} ...", file=sys.stderr)
            return 1
        return super().execute(args)


COMMANDS = Service
