"""`bujang migrate`: bring what an older bujang left to the installed version.

* `bujang migrate code <paths>`: the code and job scripts using bujang (renamed environment variables,
  modules, functions; `bujang.migrate`), code.py
* `bujang migrate db`: the SQLite files of the local cache (state.db, fakeslurm.db;
  `bujang.server.migration`, also applied when bujang opens them), db.py
"""

from __future__ import annotations

import sys

from argklass.command import ParentCommand


class Migrate(ParentCommand):
    """Bring code, job scripts and the local databases to the installed bujang"""

    name: str = "migrate"

    @staticmethod
    def module():
        import bujang.cli.migrate

        return bujang.cli.migrate

    @classmethod
    def execute(cls, args):
        if vars(args).get(cls.command_field()) is None:
            print("usage: bujang migrate {code,db} ...", file=sys.stderr)
            return 1
        return super().execute(args)


COMMANDS = Migrate
