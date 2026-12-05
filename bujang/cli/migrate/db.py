"""`bujang migrate db`: the SQLite files of the local cache brought to the installed bujang.

bujang migrates them itself when it opens them (`bujang.server.migration`); this command says what an
older file needs, and applies it with --write (bujang stopped or not: SQLite locks the file).

    bujang migrate db                 # what state.db and fakeslurm.db need
    bujang migrate db --write         # apply
    bujang migrate db --check         # exit 1 when a file needs a migration

The index tables of state.db (derived from jobs/) are dropped and filled again by the server when it
opens the file: this command leaves that one (`index_version`) to it.
"""

from __future__ import annotations

import os

from argklass.command import Command, newparser


def databases(local_cache: str) -> list[tuple[str, str]]:
    """(name, path) of the files of the local cache that exist"""
    from ...server.service import FAKE_SLURM_FILE
    from ...server.state import FILENAME

    found = [("state", os.path.join(local_cache, FILENAME)), ("fakeslurm", os.path.join(local_cache, FAKE_SLURM_FILE))]
    return [(name, path) for name, path in found if os.path.isfile(path)]


def pending(conn, database: str) -> list[str]:
    """The migrations of `database` the file opened by `conn` needs"""
    from ...server.migration import MIGRATIONS

    return [m.__name__.rsplit(".", 1)[-1] for m in MIGRATIONS if m.DATABASE == database and m.needed(conn)]


def apply(conn, database: str) -> list[str]:
    """The migrations of `database` the file needs, applied (but the index rebuild, left to the server)"""
    from ...server.fakeslurm import FAKESLURM_METADATA
    from ...server.migration import INDEX_REBUILT, MIGRATIONS
    from ...server.state import _KEPT_TABLES, STATE_METADATA

    if database == "state":
        STATE_METADATA.create_all(conn, tables=list(_KEPT_TABLES))
    else:
        FAKESLURM_METADATA.create_all(conn)
    applied = []
    for migration in MIGRATIONS:
        name = migration.__name__.rsplit(".", 1)[-1]
        if migration.DATABASE == database and name != INDEX_REBUILT and migration.needed(conn):
            migration.apply(conn)
            applied.append(name)
    return applied


class Db(Command):
    """The SQLite files of the local cache (state.db, fakeslurm.db) brought to the installed bujang"""

    name: str = "db"

    @staticmethod
    def arguments(subparsers):
        parser = newparser(subparsers, Db)
        parser.add_argument("--config", action="append", default=[], help="YAML file or config directory, repeatable")
        parser.add_argument("--write", action="store_true", help="apply the migrations (default: list them)")
        parser.add_argument("--check", action="store_true", help="exit 1 when a file needs a migration")

    @staticmethod
    def execute(args):
        from ...server.migration import INDEX_REBUILT
        from ...server.settings import resolve_config
        from ...server.state import sqlite_engine

        config = resolve_config(args.config)
        found = databases(config.local_cache_path)
        if not found:
            print(f"no database in {config.local_cache_path}")
            return 0
        left = False
        for database, path in found:
            engine = sqlite_engine(path)
            try:
                with engine.connect() as conn:
                    needed = pending(conn, database)
                if args.write and needed:
                    with engine.begin() as conn:
                        done = apply(conn, database)
                    if done:
                        print(f"{path}: migrated ({', '.join(done)})")
                    needed = [n for n in needed if n not in done]
            finally:
                engine.dispose()
            for name in needed:
                server = " (done by the server when it opens the file)" if name == INDEX_REBUILT else ""
                print(f"{path}: needs {name}{server}")
            if not needed and not args.write:
                print(f"{path}: up to date")
            left = left or bool(needed)
        return 1 if args.check and left else 0


COMMANDS = Db
